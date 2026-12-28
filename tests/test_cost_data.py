"""A missing cost is not a $0 cost: AI tools say there is no cost data, and why,
instead of reporting $0, and cost trends leave out discoveries without cost data.
The dashboard's own numbers are unchanged."""
import copy
import json

import pytest

from app.tools import run_tool
from tests.test_data_tools import DISCOVERY, data_ctx

NO_SOURCE = "cost data is not available for this cloud"          # what the runner writes for GCP
QUERY_FAILED = "Cost data could not be retrieved: AccessDenied"   # e.g. AWS without billing permission


def ctx_with(summary_changes=None, history=None):
    c = data_ctx()
    disc = copy.deepcopy(DISCOVERY)
    disc["summary"].update(summary_changes or {})

    class Dashboard:
        async def get_latest_discovery_data(self, project_name, cloud_platform, account_id, request_tracker):
            return True, 200, disc

        async def get_discovery_history(self, **kw):
            return history if history is not None else [
                {"discovered_at": "d2", "total_cost": 12.5, "total_resources": 3, "status": "success"},
                {"discovered_at": "d1", "total_cost": 10.0, "total_resources": 3, "status": "success"}]
    c.services["discovery_dashboard"] = Dashboard()
    return c


@pytest.mark.parametrize("reason", [NO_SOURCE, QUERY_FAILED])
@pytest.mark.parametrize("tool", ["get_costs", "get_inventory_summary"])
async def test_no_cost_data_is_null_with_the_reason_not_zero(tool, reason):
    r = await run_tool(ctx_with({"total_cost": 0.0, "by_service_cost": {}, "cost_status": reason}), tool, {})
    assert r["total_cost"] is None and r["cost_unavailable_reason"] == reason
    if tool == "get_costs":
        assert r["by_service"] is None


@pytest.mark.parametrize("tool", ["get_costs", "get_inventory_summary"])
async def test_a_genuine_zero_stays_zero(tool):
    r = await run_tool(ctx_with({"total_cost": 0.0, "by_service_cost": {}, "cost_status": None}), tool, {})
    assert r["total_cost"] == 0.0 and "cost_unavailable_reason" not in r


async def test_discoveries_without_cost_data_are_left_out_of_the_trend():
    history = [
        {"discovered_at": "d4", "total_cost": 12.0, "total_resources": 3, "status": "success", "cost_available": True},
        {"discovered_at": "d3", "total_cost": 0.0, "total_resources": 3, "status": "success", "cost_available": False},
        {"discovered_at": "d2", "total_cost": 11.0, "total_resources": 3, "status": "success", "cost_available": True},
        {"discovered_at": "d1", "total_cost": 10.0, "total_resources": 2, "status": "success", "cost_available": True},
    ]
    r = await run_tool(ctx_with(history=history), "get_costs", {})
    assert [t["discovered_at"] for t in r["trend"]] == ["d4", "d2", "d1"] and r["trend_excluded"] == 1
    # no "cost dropped to $0" anomaly from the discovery that simply had no cost data
    assert not any("d3" in json.dumps(a) for a in r["insights"]["anomalies"]["cost_anomalies"])


async def test_gcp_history_has_no_cost_trend_but_keeps_resource_insights():
    history = [{"discovered_at": f"d{i}", "total_cost": 0.0, "total_resources": 3 + i, "status": "success",
                "cost_available": False} for i in range(4)]
    r = await run_tool(ctx_with({"cost_status": NO_SOURCE}, history), "get_costs", {})
    assert r["trend"] == [] and r["insights"]["trends"]["cost"] is None
    assert r["insights"]["trends"]["resources"] is not None


async def test_the_dashboard_marks_which_discoveries_had_cost_data(tmp_path):
    from app.discovery_dashboard import DiscoveryDashboard
    d = DiscoveryDashboard.__new__(DiscoveryDashboard)
    d.artifacts_base, d.artifacts_prefix = str(tmp_path), "runs"
    for rid, costs in {"gcp": {"rows": [], "note": NO_SOURCE}, "failed": {"rows": [], "error": "AccessDenied"},
                       "zero": {"rows": []}, "paid": {"rows": [{"total_cost": "4.5"}]}}.items():
        folder = tmp_path / "runs" / rid
        folder.mkdir(parents=True)
        (folder / "discovery_1.json").write_text(json.dumps({"resources": {"rows": []}, "costs": costs}))
    got = {rid: await d._get_discovery_summary(rid) for rid in ("gcp", "failed", "zero", "paid")}
    assert {k: v["cost_available"] for k, v in got.items()} == {"gcp": False, "failed": False, "zero": True, "paid": True}
    assert got["paid"]["total_cost"] == 4.5 and got["zero"]["total_cost"] == 0  # numbers unchanged
