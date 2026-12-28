"""Stored-data and run tools: right data, right permissions, links and freshness."""
import pytest

from app.tools import REGISTRY, run_tool
from tests.test_tool_registry import ctx

DISCOVERY = {
    "request_id": "disc-1",
    "discovered_at": "2026-12-27T05:00:00",
    "summary": {
        "total_resources": 3, "total_cost": 12.5, "currency": "USD",
        "by_type": {"aws_s3_bucket": 2, "aws_ec2_instance": 1}, "by_region": {"us-east-1": 3},
        "by_service_cost": {"S3": 2.5, "EC2": 10.0}, "tagging": {"tagged": 1, "untagged": 2},
        "skipped_resource_types": [], "cost_status": None,  # set only when there is no cost data
    },
    "resources": [
        {"resource_type": "aws_s3_bucket", "resource_id": "logs-bucket", "resource_name": "logs-bucket", "region": "us-east-1", "tags": {}},
        {"resource_type": "aws_s3_bucket", "resource_id": "data-bucket", "resource_name": "data-bucket", "region": "us-east-1", "tags": {"env": "prod"}},
        {"resource_type": "aws_ec2_instance", "resource_id": "i-1", "resource_name": "web", "region": "us-east-1", "tags": {}},
    ],
}


class FakeDashboard:
    async def get_latest_discovery_data(self, project_name, cloud_platform, account_id, request_tracker):
        return (True, 200, DISCOVERY) if (project_name, account_id) == ("alpha", "111") else (False, 404, "No discovery data found")

    async def get_discovery_history(self, **kw):
        return [{"discovered_at": "d2", "total_cost": 12.5, "total_resources": 3, "status": "success"},
                {"discovered_at": "d1", "total_cost": 10.0, "total_resources": 3, "status": "success"}]


class FakeTracker:
    def __init__(self, runs):
        self.runs = {r["request_id"]: r for r in runs}

    async def get_request_details(self, rid):
        return (True, self.runs[rid]) if rid in self.runs else (False, "not found")

    async def list_requests(self, project_name, request_type=None, page=1, page_size=15, custom_filter=None):
        return True, {"runs": [r for r in self.runs.values() if r["project_name"] == project_name], "total": 0}


RUNS = [
    {"request_id": "tf-1", "project_name": "alpha", "request_type": "terraform_run", "workspace_name": "prod",
     "state": "planned", "phases": ["validate", "plan", "apply"], "plan_output": "Plan: 1 to add",
     "plan_summary": {"add": 1, "change": 0, "destroy": 0, "replace": 0}},
    {"request_id": "q-1", "project_name": "alpha", "request_type": "query_run", "run_type": "benchmark",
     "cloud_account": "111", "cloud_platform": "aws", "state": "running"},
    {"request_id": "tf-b", "project_name": "beta", "request_type": "terraform_run", "workspace_name": "x", "state": "completed"},
]


def data_ctx(user="engineer", runs=RUNS):
    c = ctx(user=user)
    c.services["discovery_dashboard"] = FakeDashboard()
    c.request_tracker = FakeTracker(runs)
    return c


async def test_inventory_summary_says_when_and_links_to_the_account():
    r = await run_tool(data_ctx(), "get_inventory_summary", {})  # single-account project: account inferred
    assert r["total_resources"] == 3 and r["discovered_at"] == "2026-12-27T05:00:00"
    assert r["url"] == "/dashboard/projects/alpha/cloud_accounts/aws/111" and "latest discovery" in r["note"]


async def test_full_links_when_a_base_url_is_set():
    c = data_ctx()
    c.base_url = "https://qubiva.example.com/"
    assert (await run_tool(c, "get_inventory_summary", {}))["url"] == "https://qubiva.example.com/dashboard/projects/alpha/cloud_accounts/aws/111"


async def test_account_must_belong_to_the_project():
    r = await run_tool(data_ctx(), "get_inventory_summary", {"account_id": "222"})
    assert "not in project 'alpha'" in r["error"] and r["accounts"] == ["111"]


@pytest.mark.parametrize("filters, expected", [
    ({"resource_type": "aws_s3_bucket"}, {"logs-bucket", "data-bucket"}),
    ({"untagged_only": True}, {"logs-bucket", "i-1"}),
    ({"tag_key": "env", "tag_value": "prod"}, {"data-bucket"}),
    ({"search": "LOGS"}, {"logs-bucket"}),
])
async def test_find_resources_filters(filters, expected):
    r = await run_tool(data_ctx(), "find_resources", filters)
    assert {x["resource_id"] for x in r["resources"]} == expected and r["total_matches"] == len(expected)


async def test_find_resources_pages():
    r = await run_tool(data_ctx(), "find_resources", {"limit": 2})
    assert r["returned"] == 2 and r["more"] is True


async def test_costs_include_services_and_trend():
    r = await run_tool(data_ctx(), "get_costs", {})
    assert r["by_service"]["EC2"] == 10.0 and [t["total_cost"] for t in r["trend"]] == [12.5, 10.0]


async def test_stored_data_needs_cloud_account_view_permission():
    # 'analyst' in alpha has only the analyst role: no cloud account view permission
    r = await run_tool(data_ctx(user="analyst"), "get_inventory_summary", {})
    assert "do not have permission" in r["error"]


async def test_run_status_links_and_follows_the_run_type_permission():
    r = await run_tool(data_ctx(), "get_run_status", {"run_id": "q-1"})
    assert r["state"] == "running" and r["done"] is False and "next" in r
    assert r["url"] == "/dashboard/projects/alpha/cloud_accounts/aws/111/logs/q-1"
    assert (await run_tool(data_ctx(), "get_run_status", {"run_id": "tf-1"}))["awaiting_approval"] is True
    # another project's run is invisible, even by ID
    assert (await run_tool(data_ctx(), "get_run_status", {"run_id": "tf-b"}))["error"] == "Run not found in this project"
    # analyst-only member can't see Terraform runs (the REST endpoint needs workspace execute)
    assert "permission" in (await run_tool(data_ctx(user="analyst"), "get_run_status", {"run_id": "tf-1"}))["error"]


async def test_get_plan_returns_counts_and_output():
    r = await run_tool(data_ctx(), "get_plan", {"run_id": "tf-1"})
    assert r["summary"]["add"] == 1 and r["run_type"] == "plan and apply" and r["awaiting_approval"] is True
    assert r["url"] == "/dashboard/projects/alpha/workspaces/prod/logs/tf-1"
    assert "not a Terraform run" in (await run_tool(data_ctx(), "get_plan", {"run_id": "q-1"}))["error"]


async def test_start_tools_are_marked_as_writes_and_need_run_permissions():
    assert REGISTRY["start_benchmark"].writes and REGISTRY["start_plan"].writes
    assert REGISTRY["start_benchmark"].permission == ["project_cloud_account_query_run"]
    assert REGISTRY["start_plan"].permission == ["project_workspace_execute"]
    assert not any(REGISTRY[n].writes for n in REGISTRY if not n.startswith("start_"))
    r = await run_tool(data_ctx(user="analyst"), "start_benchmark", {"category": "compliance", "benchmark_id": "cis_v300"})
    assert "do not have permission" in r["error"]


async def test_start_benchmark_rejects_unknown_benchmarks_before_starting(monkeypatch):
    import app.tools.action_tools as actions
    monkeypatch.setattr(actions, "_benchmarks_for", lambda platform: {"compliance": {"benchmarks": [{"id": "cis_v300", "display": "CIS"}]}})
    called = []
    monkeypatch.setattr(actions, "_start", lambda *a, **k: called.append(1))
    assert "Unknown category" in (await run_tool(data_ctx(), "start_benchmark", {"category": "nope", "benchmark_id": "x"}))["error"]
    assert "Unknown benchmark" in (await run_tool(data_ctx(), "start_benchmark", {"category": "compliance", "benchmark_id": "x"}))["error"]
    assert called == []


# --- plans from run logs, and benchmark outcomes ----------------------------

from app.tools.platform_tools import plan_counts, plan_from_log  # noqa: E402

PLAN_LOG = """Initializing...
\x1b[0m\x1b[1mOpenTofu used the selected providers to generate the following execution
plan. Resource actions are indicated with the following symbols:
  + create
\x1b[1m  # google_storage_bucket.logs\x1b[0m will be created
Plan: 1 to add, 0 to change, 2 to destroy.
Saved the plan to: tfplan
"""


def test_plan_section_and_counts_come_from_the_log():
    text = plan_from_log(PLAN_LOG)
    assert text.startswith("OpenTofu used the selected providers") and text.endswith("2 to destroy.")
    assert "\x1b" not in text and "Initializing" not in text and "Saved the plan" not in text
    assert plan_counts(text) == {"add": 1, "change": 0, "destroy": 2}
    no_changes = plan_from_log("x\nNo changes. Your infrastructure matches the configuration.\n")
    assert plan_counts(no_changes) == {"add": 0, "change": 0, "destroy": 0}
    assert plan_from_log("nothing here") == "" and plan_counts("") is None


class FakeLogs:
    async def get_full_logs(self, rid):
        return PLAN_LOG


async def test_plan_only_runs_read_their_plan_from_the_log():
    runs = [{"request_id": "tf-2", "project_name": "alpha", "request_type": "terraform_run",
             "workspace_name": "prod", "state": "completed", "phases": ["validate", "plan"]}]
    c = data_ctx(runs=runs)
    c.log_streamer = FakeLogs()
    r = await run_tool(c, "get_plan", {"run_id": "tf-2"})
    assert r["run_type"] == "plan only" and r["plan_source"] == "run log"
    assert r["summary"] == {"add": 1, "change": 0, "destroy": 2}


async def test_benchmark_with_violations_is_reported_as_finished_not_broken(monkeypatch):
    runs = [{"request_id": "b-1", "project_name": "alpha", "request_type": "query_run", "run_type": "benchmark",
             "benchmark_id": "cis_v300", "cloud_account": "111", "cloud_platform": "aws",
             "state": "benchmark failed", "requested_on": "2026-12-27T07:40:00"}]
    import app.tools.data_tools as data_tools
    monkeypatch.setattr(data_tools, "load_benchmark_results", lambda rid: {
        "benchmark_title": "CIS v3", "summary": {"alarm": 2, "ok": 5, "compliance_score": 71.4},
        "failed_controls": [{"control_id": "1.1", "title": "MFA", "status": "alarm", "total_failed": 2,
                             "affected_resources": [{"resource": "u1", "reason": "no MFA"}]}]})
    r = await run_tool(data_ctx(runs=runs), "get_compliance_results", {})
    bench = r["benchmarks"][0]
    assert bench["outcome"] == "finished: violations found" and bench["summary"]["compliance_score"] == 71.4
    assert bench["failing_controls"][0]["examples"] == [{"resource": "u1", "reason": "no MFA"}]
    status = await run_tool(data_ctx(runs=runs), "get_run_status", {"run_id": "b-1"})
    assert status["done"] is True and status["outcome"] == "finished: violations found"
