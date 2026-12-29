"""Home and global search, against a real MongoDB (as in CI): permissions are applied in
the queries, so nothing outside the user's projects is shown, counted or hinted at."""
import json
import os
import pathlib
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from app import home, recent
from app.access import Access, project_filter
from app.rbac import RBAC
from app.search import Searcher, parse, tier

ROLES = json.loads((pathlib.Path(__file__).resolve().parents[1] / "app_config.default.json")
                   .read_text(encoding="utf-8"))["roles_and_permissions"]


def _rbac():
    r = RBAC(None)
    r._get_permissions = lambda: ROLES
    return r


def ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


@pytest_asyncio.fixture
async def db():
    client = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
    except Exception:
        pytest.skip("MongoDB not available")
    database = client["qubiva_home_test"]
    await client.drop_database("qubiva_home_test")
    from app.indexes import ensure_indexes
    await ensure_indexes(database)
    await database.projects.insert_many([
        {"project_name": "pay", "description": "Payments", "updated_at": ago(hours=1), "members": [
            {"username": "dm", "roles": ["project_workspace_deployment_manager"]},
            {"username": "viewer", "roles": ["project_viewer"]},
            {"username": "cloud", "roles": ["project_cloud_account_viewer"]}]},
        {"project_name": "secret", "description": "Hidden", "updated_at": ago(hours=2), "members": [
            {"username": "other", "roles": ["project_admin"]}]},
    ])
    await database.workspaces.insert_many([
        {"project_name": "pay", "name": "network-prod"}, {"project_name": "secret", "name": "network-prod"},
        {"project_name": "secret", "name": "network-secret"}])
    await database.cloud_accounts.insert_many([
        {"project_name": "pay", "account_id": "111", "cloud_platform": "aws"},
        {"project_name": "pay", "account_id": "222", "cloud_platform": "aws"},
        {"project_name": "pay", "account_id": "333", "cloud_platform": "gcp"},
        {"project_name": "pay", "account_id": "444", "cloud_platform": "azure"},
        {"project_name": "pay", "account_id": "555", "cloud_platform": "aws"},
        {"project_name": "secret", "account_id": "999", "cloud_platform": "aws"}])
    runs = [
        # plans waiting: one in pay (destroys), one in secret, one speculative PR plan
        dict(request_id="aaaaaaaa-0000-0000-0000-000000000001", project_name="pay", workspace_name="network-prod",
             request_type="terraform_run", state="planned", requested_on=ago(hours=3), requested_by="alice",
             plan_summary={"add": 1, "change": 0, "destroy": 2}),
        dict(request_id="bbbbbbbb-0000-0000-0000-000000000002", project_name="secret", workspace_name="network-prod",
             request_type="terraform_run", state="planned", requested_on=ago(hours=1)),
        dict(request_id="cccccccc-0000-0000-0000-000000000003", project_name="pay", workspace_name="network-prod",
             request_type="terraform_run", state="planned", is_speculative=True, requested_on=ago(hours=1)),
        # a failure fixed by a later success, and one still failing
        dict(request_id="d1", project_name="pay", workspace_name="edge", request_type="terraform_run",
             state="failed", requested_on=ago(hours=5)),
        dict(request_id="d2", project_name="pay", workspace_name="edge", request_type="terraform_run",
             state="completed", requested_on=ago(hours=4)),
        dict(request_id="e1", project_name="pay", workspace_name="dns", request_type="terraform_run",
             state="execution failed", requested_on=ago(hours=6)),
        dict(request_id="e2", project_name="pay", workspace_name="dns", request_type="terraform_run",
             state="failed", requested_on=ago(hours=2)),
        # a benchmark that found violations finished; one that couldn't sign in failed
        dict(request_id="f1", project_name="pay", cloud_account="111", cloud_platform="aws", request_type="query_run",
             run_type="benchmark", benchmark_id="cis", state="benchmark failed", requested_on=ago(hours=2)),
        dict(request_id="f2", project_name="pay", cloud_account="222", cloud_platform="aws", request_type="query_run",
             run_type="benchmark", benchmark_id="cis", state="failed", requested_on=ago(hours=2)),
        # discovery: 111 current, 222 failed after a good one, 333 daily but 3 days old (stale),
        # 444 never, 555 no schedule and older than the 7-day window (stale)
        dict(request_id="g1", project_name="pay", cloud_account="111", cloud_platform="aws", request_type="discovery_run",
             state="completed", requested_on=ago(hours=1)),
        dict(request_id="g2", project_name="pay", cloud_account="222", cloud_platform="aws", request_type="discovery_run",
             state="completed", requested_on=ago(days=2)),
        dict(request_id="g3", project_name="pay", cloud_account="222", cloud_platform="aws", request_type="discovery_run",
             state="execution failed", requested_on=ago(hours=1)),
        dict(request_id="g4", project_name="pay", cloud_account="333", cloud_platform="gcp", request_type="discovery_run",
             state="completed", requested_on=ago(days=3)),
        dict(request_id="g5", project_name="pay", cloud_account="555", cloud_platform="aws", request_type="discovery_run",
             state="completed", requested_on=ago(days=10)),
        dict(request_id="g9", project_name="secret", cloud_account="999", cloud_platform="aws", request_type="discovery_run",
             state="execution failed", requested_on=ago(hours=1)),
    ]
    await database.requests.insert_many(runs)
    await database.schedules.insert_one({"project_name": "pay", "status": "enabled", "next_execution": ago(hours=5),
                                         "frequency": "rate(1 day)",
                                         "payload": {"run_type": "discovery", "cloud_account": "333"}})
    await database.alerts.insert_many(
        [{"project_name": "pay", "cloud_platform": "aws", "account_id": "111", "status": "open",
          "cloud_alert_id": f"a{i}", "created_at": ago(days=i)} for i in range(3)]
        + [{"project_name": "pay", "cloud_platform": "aws", "account_id": "111", "status": "resolved", "cloud_alert_id": "r"},
           {"project_name": "secret", "cloud_platform": "aws", "account_id": "999", "status": "open", "cloud_alert_id": "s"}])
    await database.tasks.insert_many([
        {"project_name": "pay", "id": "t1", "title": "Rotate keys", "status": "blocked", "assignedTo": "viewer"},
        {"project_name": "pay", "id": "t2", "title": "Tag buckets", "status": "todo", "assignedTo": "viewer",
         "dueDate": "2000-01-01"},
        {"project_name": "pay", "id": "t3", "title": "Write docs", "status": "todo", "assignedTo": "viewer"},
        {"project_name": "secret", "id": "t9", "title": "Rotate secret keys", "status": "blocked", "assignedTo": "viewer"}])
    yield database
    await client.drop_database("qubiva_home_test")
    client.close()


def access(username, org_roles=(), db_members=None):
    members = {"dm": {"pay": ["project_workspace_deployment_manager"]},
               "viewer": {"pay": ["project_viewer"]},
               "cloud": {"pay": ["project_cloud_account_viewer"]},
               "other": {"secret": ["project_admin"]}}
    return Access(_rbac(), username, list(org_roles), members.get(username, {}) if db_members is None else db_members)


# --------------------------------------------------------------------------- access

def test_access_mirrors_the_route_decorator():
    admin = access("root", ["org_admin"])
    assert admin.projects("anything") is None and admin.can("secret", "project_edit")
    dm = access("dm")
    assert dm.projects("project_workspace_execute") == ["pay"]
    assert dm.projects("project_workspace_get") == []     # execute alone: no run lists
    assert dm.can("pay") and not dm.can("secret")
    org_viewer = access("ov", ["org_viewer"])
    assert org_viewer.projects("project_cloud_account_get") is None  # org roles apply to every project
    assert org_viewer.projects("project_workspace_execute") == []
    assert org_viewer.can("secret")                                  # project_get comes with an org role
    nobody = access("nobody")
    assert nobody.projects() == [] and not nobody.can("pay")


def test_project_filter():
    assert project_filter(None) == {}
    assert project_filter([]) is None
    assert project_filter(["a"]) == {"project_name": {"$in": ["a"]}}
    assert project_filter(["a"], "b") is None          # a scope outside what is permitted
    assert project_filter(None, "b") == {"project_name": "b"}


# --------------------------------------------------------------------------- Home

async def test_reviews_only_for_who_may_approve(db):
    got = await home.reviews(db, access("dm"), None)
    assert [i["request_id"][:8] for i in got["items"]] == ["aaaaaaaa"] and got["total"] == 1
    item = got["items"][0]
    assert item["destroys"] and item["changes"]["destroy"] == 2
    assert item["url"].endswith("/workspaces/network-prod/logs/" + item["request_id"])  # the review screen
    assert (await home.reviews(db, access("viewer"), None))["total"] == 0
    admin = await home.reviews(db, access("root", ["org_admin"]), None)
    assert admin["total"] == 2                          # never the speculative PR plan


async def test_failures_cleared_by_a_later_success_and_violations_are_not_failures(db):
    got = await home.failures(db, access("root", ["org_admin"]), "pay")
    targets = sorted((i["target"], i["state"]) for i in got["items"])
    assert targets == [("222", "failed"), ("dns", "failed")]
    dns = next(i for i in got["items"] if i["target"] == "dns")
    assert dns["failures"] == 2
    # workspace failures need workspace read or execute; account ones account read
    assert [i["target"] for i in (await home.failures(db, access("cloud"), None))["items"]] == ["222"]
    dm = (await home.failures(db, access("dm"), None))["items"]
    assert [i["target"] for i in dm] == ["dns"] and dm[0]["url"].endswith("/logs/e2")


async def test_coverage_states(db):
    got = await home.coverage(db, access("cloud"), None)
    assert got["accounts"] == 5                         # never the hidden project's account
    assert got["counts"] == {"current": 1, "stale": 2, "failed": 1, "never": 1, "running": 0}
    failed = next(i for i in got["items"] if i["status"] == "failed")
    assert failed["target"] == "222" and failed["last_good"]
    stale = {i["target"]: i for i in got["items"] if i["status"] == "stale"}
    assert stale["333"]["every"] == 86400               # judged by its daily schedule
    assert stale["555"]["every"] is None                # no schedule: judged by the 7-day window
    # the oldest stale data is reported, never hidden behind the freshest account
    assert got["oldest_stale"] == stale["555"]["last_good"] and got["last_discovery"] > got["oldest_stale"]
    assert (await home.coverage(db, access("viewer"), None))["accounts"] == 0  # no account read


async def test_alerts_grouped_per_account(db):
    got = await home.alerts(db, access("viewer"), None)
    assert got["total"] == 1 and got["alerts"] == 3 and got["items"][0]["count"] == 3


async def test_tasks_blocked_and_overdue_need_attention(db):
    got = await home.tasks(db, access("viewer"), None)
    assert sorted(t["id"] for t in got["attention"]) == ["t1", "t2"]
    assert [t["id"] for t in got["items"]] == ["t3"]


async def test_home_leaves_out_what_the_user_cannot_use(db):
    data = await home.build(db, access("dm"), None, {})
    sections = data["sections"]
    assert "coverage" not in sections                   # no account read
    kinds = [i["kind"] for i in sections["attention"]["items"]]
    assert kinds[0] == "review"                         # a destroying plan first
    assert "Discovery coverage" not in sections["attention"]["sources"]
    viewer = (await home.build(db, access("viewer"), None, {}))["sections"]
    assert "runs" not in viewer and all(i["kind"] in ("alerts", "task") for i in viewer["attention"]["items"])


async def test_a_failing_section_does_not_stop_the_others(db):
    async def broken(*a, **k):
        raise RuntimeError("down")
    with patch("app.home.alerts", broken):
        data = await home.build(db, access("viewer"), None, {})
    assert data["sections"]["attention"]["unavailable"] == ["Alerts"]
    assert any(i["kind"] == "task" for i in data["sections"]["attention"]["items"])


async def test_checklist_from_real_state(db):
    admin = access("root", ["org_admin"])
    got = await home.checklist(db, admin, "pay", hidden=False)
    steps = {s["key"]: s["done"] for t in got["tracks"] for s in t["steps"]}
    assert steps["account"] and steps["discovery"] and steps["workspace"] and not steps["repo"]
    assert await home.checklist(db, admin, "pay", hidden=True) is None
    # a viewer can do none of it: no checklist
    assert await home.checklist(db, access("viewer"), None, hidden=False) is None
    # no projects at all: creating one is the first step, for who may
    await db.projects.delete_many({})
    got = await home.checklist(db, admin, None, hidden=False)
    assert got["create_project"]["url"] == "/dashboard/projects/create"
    assert await home.checklist(db, access("nobody"), None, hidden=False) is None


# --------------------------------------------------------------------------- search

def test_parse_and_tiers():
    assert parse("project:pay type:ws prod") == {"mode": "search", "text": "prod", "project": "pay",
                                                 "type": "workspace", "run": None}
    assert parse(">  plan")["mode"] == "commands" and parse("> plan")["text"] == "plan"
    assert parse('project:"my proj" x')["project"] == "my proj"
    assert [tier("network-prod", t) for t in ("network-prod", "net", "prod", "work", "zzz")] == [0, 1, 2, 3, None]


async def test_search_never_shows_or_hints_at_hidden_records(db):
    s = Searcher(db, access("viewer"))
    got = await s.search("network")
    assert [(r["type"], r["project"]) for r in got["results"]] == [("workspace", "pay")]
    # the hidden project's same-named workspace changes nothing
    await db.workspaces.delete_many({"project_name": "secret"})
    assert (await Searcher(db, access("viewer")).search("network"))["results"] == got["results"]
    assert (await s.search("project:secret network"))["results"] == []
    assert (await s.search("Rotate"))["results"][0]["project"] == "pay"
    assert len((await s.search("Rotate"))["results"]) == 1


async def test_search_ranks_exact_then_prefix(db):
    await db.workspaces.insert_many([{"project_name": "pay", "name": "prod"}, {"project_name": "pay", "name": "prod-edge"}])
    got = await Searcher(db, access("root", ["org_admin"])).search("project:pay prod")
    assert [r["title"] for r in got["results"] if r["type"] == "workspace"][:3] == ["prod", "prod-edge", "network-prod"]


async def test_run_by_id(db):
    dm = Searcher(db, access("dm"))
    got = await dm.search("run:aaaaaaaa")
    assert len(got["results"]) == 1 and got["results"][0]["url"].endswith("/logs/aaaaaaaa-0000-0000-0000-000000000001")
    assert (await dm.search("run:bbbbbbbb"))["results"] == []        # another project's run
    assert (await Searcher(db, access("viewer")).search("aaaaaaaa"))["results"] == []  # no run access


async def test_commands_need_their_permission_and_only_open_forms(db):
    dm = Searcher(db, access("dm"))
    keys = [c["key"] for c in dm.commands("")]
    assert "run" in keys and "create-workspace" not in keys and "ask" not in keys
    picked = await dm.pick("run", "network")
    assert [r["url"] for r in picked["results"]] == ["/dashboard/projects/pay/workspaces/network-prod"]
    assert (await Searcher(db, access("viewer")).pick("run", ""))["results"] == []


async def test_the_words_people_use(db):
    from app.app import app
    dm = Searcher(db, access("dm"), app)
    # "plan" (no ">") offers what you can do, after what matched, in the app's own words
    got = (await dm.search("plan"))["results"]
    assert got[-1]["type"] == "command" and got[-1]["title"] == "Start a run on a workspace"
    assert [r["title"] for r in await_commands(dm, "plan workspace")] == ["Start a run on a workspace"]
    admin = Searcher(db, access("root", ["org_admin"]), app, current_project="pay")
    titles = [r["title"] for r in (await admin.search("terraform"))["results"]]
    assert "Workspaces" in titles and "Start a run on a workspace" in titles
    # Google Cloud calls an account a project: "gcp project" leads to cloud accounts, never a Qubiva project
    got = (await admin.search("gcp project"))["results"]
    assert got and not any(r["type"] == "project" for r in got)
    assert {"Cloud Accounts", "Add Cloud Account"} <= {r["title"] for r in got}
    assert "Cloud Accounts" in {r["title"] for r in (await admin.search("subscription"))["results"]}


def await_commands(searcher, text):
    return searcher.commands(text, best=2)


async def test_project_pages_follow_the_project_you_were_in(db):
    from app.app import app
    recent_refs = [{"kind": "project", "url": "/dashboard/projects/pay"}]
    s = Searcher(db, access("root", ["org_admin"]), app, None, recent_refs)
    got = [r for r in (await s.search("workspaces"))["results"] if r["title"] == "Workspaces"]
    assert got and got[0]["url"] == "/dashboard/projects/pay/workspaces"
    # a user with one project gets that project's pages anywhere
    viewer = Searcher(db, access("viewer"), app)
    assert any(r["url"] == "/dashboard/projects/pay/tasks" for r in (await viewer.search("tasks"))["results"])


async def test_pages_follow_their_declared_permissions(db):
    from app.app import app
    viewer = Searcher(db, access("viewer"), app, current_project="pay")
    titles = {r["title"] for r in viewer.pages("", None)}
    assert {"Home", "Your Projects", "Workspaces", "Tasks"} <= titles
    assert not titles & {"Manage Users", "Audit Log", "AI Governance", "Edit Project", "Create Workspace",
                         "Cloud Credentials", "Service Tokens"}
    admin_titles = {r["title"] for r in Searcher(db, access("root", ["org_admin"]), app, "pay").pages("", None)}
    assert {"Manage Users", "Audit Log", "AI Governance", "Edit Project"} <= admin_titles
    # a project admin somewhere may open the Audit Log
    pa = Searcher(db, access("other"), app)
    assert "Audit Log" in {r["title"] for r in pa.pages("audit", None)}


# --------------------------------------------------------------------------- recently opened

def test_page_references():
    assert recent.reference("/dashboard/projects/pay") == {"kind": "project", "project": "pay"}
    assert recent.reference("/dashboard/projects/pay/workspaces/w1")["workspace"] == "w1"
    assert recent.reference("/dashboard/projects/pay/workspaces/create") is None
    assert recent.reference("/dashboard/projects/pay/cloud_accounts/aws/111")["account"] == "111"
    assert recent.reference("/dashboard/projects/pay/workspaces/w1/logs/r1")["run"] == "r1"
    assert recent.reference("/dashboard/projects/pay/edit") is None
    assert recent.reference("/dashboard/audit-log") is None


async def test_recent_items_are_checked_again_when_read(db):
    for path in ("/dashboard/projects/pay", "/dashboard/projects/pay/workspaces/network-prod",
                 "/dashboard/projects/pay/cloud_accounts/aws/111", "/dashboard/projects/secret",
                 "/dashboard/projects/pay/workspaces/gone"):
        await recent.note(db, "viewer", recent.reference(path))
    got = await recent.read(db, access("viewer"))
    # newest first; another project's page, a deleted workspace and (for a viewer) an account are left out
    assert [r["kind"] for r in got] == ["workspace", "project"]
    await recent.note(db, "viewer", recent.reference("/dashboard/projects/pay"))
    assert [r["kind"] for r in await recent.read(db, access("viewer"))] == ["project", "workspace"]  # no duplicates
    assert await recent.read(db, access("viewer", db_members={})) == []   # removed from the project


async def test_scope_picker_never_sends_the_full_list(db):
    from types import SimpleNamespace
    from app.routes import home as routes
    await db.projects.insert_many([{"project_name": f"p{i:02d}", "updated_at": ago(minutes=i), "members": []}
                                   for i in range(30)])
    await recent.note(db, "root", {"kind": "project", "project": "secret"})
    admin = access("root", ["org_admin"])

    async def load(_user):
        return admin
    with patch.object(routes, "db_manager", SimpleNamespace(db=db)), patch.object(routes.Access, "load", load):
        got = await routes.home_scopes(user={}, q="", limit=10)
        assert len(got["projects"]) == 10 and got["projects"][0] == "secret"    # recently opened first
        assert got["projects"][1] == "p00"                                     # then latest changed
        assert got["more"] == 32 - 10 and got["more_exact"]
        typed = await routes.home_scopes(user={}, q="p1", limit=5)
        assert len(typed["projects"]) == 5 and typed["more"] == 1 and not typed["more_exact"]
    # a member only ever sees their own projects
    with patch.object(routes, "db_manager", SimpleNamespace(db=db)),             patch.object(routes.Access, "load", lambda _u: _async(access("viewer"))):
        got = await routes.home_scopes(user={}, q="", limit=10)
        assert got == {"projects": ["pay"], "more": 0, "more_exact": True}


async def _async(value):
    return value
