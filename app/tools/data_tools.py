"""Stored-data tools: answers from the latest discovery and benchmark runs.

Instant (no query pod, no live cloud calls) and always say when the data is
from, with a link to the matching Qubiva page. Live SQL is for questions that
need the current state.
"""

from typing import Optional, Tuple

from app.benchmark_results import load_benchmark_results
from app.tools.cloud_tools import extract_accounts
from app.tools.registry import ToolContext, tool

ACCOUNT_ARGS = {
    "project_name": {"type": "string", "description": "Project that holds the cloud account."},
    "account_id": {
        "type": "string",
        "description": "Cloud account ID (AWS account, GCP project, Azure subscription). "
                       "Optional when the project has only one account.",
    },
}

STALE_NOTE = "From the latest discovery run; use live SQL for the current state."

# How a finished benchmark run ended. "benchmark failed" is the normal result
# when violations are found (the compliance engine exits with code 2).
BENCHMARK_OUTCOMES = {
    "benchmark succeeded": "finished: all checks passed",
    "benchmark failed": "finished: violations found",
    "completed": "finished",
}


async def resolve_account(ctx: ToolContext, project: str, account_id: Optional[str]) -> Tuple[Optional[dict], Optional[dict]]:
    """The project's account (id + platform), or an error listing the choices."""
    accounts = extract_accounts(await ctx.project_manager.get_cloud_accounts_by_project_name(project))
    if not accounts:
        return None, {"error": f"Project '{project}' has no cloud accounts."}
    if account_id:
        for a in accounts:
            if a.get("account_id") == account_id:
                return {"account_id": account_id, "platform": (a.get("cloud_platform") or "").lower()}, None
        return None, {"error": f"Account '{account_id}' is not in project '{project}'.",
                      "accounts": [a.get("account_id") for a in accounts]}
    if len(accounts) == 1:
        a = accounts[0]
        return {"account_id": a.get("account_id"), "platform": (a.get("cloud_platform") or "").lower()}, None
    return None, {"error": "This project has several cloud accounts; pass account_id.",
                  "accounts": [a.get("account_id") for a in accounts]}


def account_path(project: str, acct: dict) -> str:
    return f"/dashboard/projects/{project}/cloud_accounts/{acct['platform']}/{acct['account_id']}"


async def latest_discovery(ctx: ToolContext, project: str, acct: dict):
    ok, status, data = await ctx.service("discovery_dashboard").get_latest_discovery_data(
        project_name=project, cloud_platform=acct["platform"], account_id=acct["account_id"],
        request_tracker=ctx.request_tracker,
    )
    if not ok:
        hint = "Run a discovery on this account first." if status == 404 else ""
        return None, {"error": f"No discovery data: {data}. {hint}".strip(), "url": ctx.link(account_path(project, acct))}
    return data, None


@tool(
    "get_inventory_summary",
    "Summary of a cloud account's resources from the latest discovery: totals by "
    "resource type and region, tag coverage, total monthly cost, and resource types "
    "that could not be read. Instant; says when the discovery ran.",
    {"type": "object", "properties": dict(ACCOUNT_ARGS)},
    permission=["project_cloud_account_get"],
    takes_project=True,
)
async def _get_inventory_summary(ctx: ToolContext, args: dict):
    project = args["project_name"]
    acct, err = await resolve_account(ctx, project, args.get("account_id"))
    if err:
        return err
    data, err = await latest_discovery(ctx, project, acct)
    if err:
        return err
    summary = data.get("summary", {})
    return {
        "account_id": acct["account_id"],
        "cloud_platform": acct["platform"],
        "discovered_at": data.get("discovered_at"),
        "discovery_run_id": data.get("request_id"),
        "total_resources": summary.get("total_resources", 0),
        "by_type": summary.get("by_type", {}),
        "by_region": summary.get("by_region", {}),
        "tagging": summary.get("tagging", {}),
        **_cost_fields(summary),
        "skipped_resource_types": summary.get("skipped_resource_types", []),
        "note": STALE_NOTE,
        "url": ctx.link(account_path(project, acct)),
    }


@tool(
    "find_resources",
    "Find resources in a cloud account's latest discovery by type, region, tag or "
    "name. Returns resource type, ID, name, region and tags. Instant; for live "
    "details of a resource use SQL.",
    {
        "type": "object",
        "properties": {
            **ACCOUNT_ARGS,
            "resource_type": {"type": "string", "description": "Exact type, e.g. 'aws_s3_bucket' (see get_inventory_summary)."},
            "region": {"type": "string", "description": "Exact region, e.g. 'us-east-1'."},
            "tag_key": {"type": "string", "description": "Only resources with this tag key."},
            "tag_value": {"type": "string", "description": "With tag_key: only this tag value."},
            "untagged_only": {"type": "boolean", "description": "Only resources with no tags."},
            "search": {"type": "string", "description": "Text to look for in the resource name or ID."},
            "limit": {"type": "integer", "description": "Max results (default 50, max 200)."},
            "offset": {"type": "integer", "description": "Skip this many results (paging)."},
        },
    },
    permission=["project_cloud_account_get"],
    takes_project=True,
)
async def _find_resources(ctx: ToolContext, args: dict):
    project = args["project_name"]
    acct, err = await resolve_account(ctx, project, args.get("account_id"))
    if err:
        return err
    data, err = await latest_discovery(ctx, project, acct)
    if err:
        return err

    found = data.get("resources", [])
    if args.get("resource_type"):
        found = [r for r in found if r.get("resource_type") == args["resource_type"]]
    if args.get("region"):
        found = [r for r in found if r.get("region") == args["region"]]
    if args.get("untagged_only"):
        found = [r for r in found if not r.get("tags")]
    if args.get("tag_key"):
        key, value = args["tag_key"], args.get("tag_value")
        found = [r for r in found if key in (r.get("tags") or {})
                 and (value is None or str((r.get("tags") or {}).get(key)) == str(value))]
    if args.get("search"):
        needle = str(args["search"]).lower()
        found = [r for r in found if needle in str(r.get("resource_name", "")).lower()
                 or needle in str(r.get("resource_id", "")).lower()]

    limit = max(1, min(int(args.get("limit") or 50), 200))
    offset = max(0, int(args.get("offset") or 0))
    page = found[offset:offset + limit]
    return {
        "account_id": acct["account_id"],
        "discovered_at": data.get("discovered_at"),
        "total_matches": len(found),
        "returned": len(page),
        "offset": offset,
        "more": offset + len(page) < len(found),
        "resources": page,
        "note": STALE_NOTE,
        "url": ctx.link(account_path(project, acct)),
    }


def _cost_fields(summary: dict) -> dict:
    """total_cost is null, with the reason, when the discovery has no cost data (no cost
    source for the cloud, e.g. GCP, or the cost query failed); a genuine zero stays 0."""
    reason = summary.get("cost_status")
    return {
        "total_cost": None if reason else summary.get("total_cost", 0),
        "currency": summary.get("currency", "USD"),
        "cost_status": reason,
        **({"cost_unavailable_reason": reason} if reason else {}),
    }


def _insights(done: list, with_cost: list):
    """Trends and anomalies. Cost ones use only discoveries with cost data; resource ones use all."""
    if len(done) < 2:
        return None
    from app.discovery_analyzer import DiscoveryAnalyzer
    everything = DiscoveryAnalyzer(done).get_insights()
    costed = DiscoveryAnalyzer(with_cost).get_insights() if len(with_cost) >= 2 else {}
    trends = dict(everything.get("trends") or {})
    trends["cost"] = (costed.get("trends") or {}).get("cost")
    anomalies = dict(everything.get("anomalies") or {})
    anomalies["cost_anomalies"] = (costed.get("anomalies") or {}).get("cost_anomalies", [])
    out = {"trends": trends, "anomalies": anomalies}
    if len(with_cost) == len(done):
        out["recommendations"] = everything.get("recommendations")
    return out


@tool(
    "get_costs",
    "Cloud costs for an account from the latest discovery: total, cost by service, "
    "and the trend over recent discoveries (with detected anomalies). Instant.",
    {"type": "object", "properties": dict(ACCOUNT_ARGS)},
    permission=["project_cloud_account_get"],
    takes_project=True,
)
async def _get_costs(ctx: ToolContext, args: dict):
    project = args["project_name"]
    acct, err = await resolve_account(ctx, project, args.get("account_id"))
    if err:
        return err
    data, err = await latest_discovery(ctx, project, acct)
    if err:
        return err
    summary = data.get("summary", {})
    history = await ctx.service("discovery_dashboard").get_discovery_history(
        project_name=project, cloud_platform=acct["platform"], account_id=acct["account_id"],
        request_tracker=ctx.request_tracker, limit=10,
    )
    done = [h for h in history if h.get("status") == "success"]
    with_cost = [h for h in done if h.get("cost_available", True)]
    # only discoveries that had cost data: a missing cost is not a $0 cost
    trend = [{"discovered_at": h.get("discovered_at"), "total_cost": h.get("total_cost")} for h in with_cost]
    fields = _cost_fields(summary)
    return {
        "account_id": acct["account_id"],
        "discovered_at": data.get("discovered_at"),
        **fields,
        "by_service": None if fields["total_cost"] is None else summary.get("by_service_cost", {}),
        "trend": trend,
        "trend_excluded": len(done) - len(with_cost) or None,
        "insights": _insights(done, with_cost),
        "note": STALE_NOTE,
        "url": ctx.link(account_path(project, acct)),
    }


@tool(
    "get_compliance_results",
    "Latest compliance benchmark results for a cloud account (CIS, NIST, PCI DSS and "
    "others that have been run): score, passed/failed counts and the failing controls "
    "with example resources. Instant; says when each benchmark ran. To run one, use "
    "start_benchmark.",
    {
        "type": "object",
        "properties": {
            **ACCOUNT_ARGS,
            "benchmark_id": {"type": "string", "description": "Only this benchmark, e.g. 'cis_v300'. Default: the latest run of each."},
            "max_controls": {"type": "integer", "description": "Failing controls to list per benchmark (default 15, max 50)."},
        },
    },
    permission=["project_cloud_account_get"],
    takes_project=True,
)
async def _get_compliance_results(ctx: ToolContext, args: dict):
    project = args["project_name"]
    acct, err = await resolve_account(ctx, project, args.get("account_id"))
    if err:
        return err
    ok, result = await ctx.request_tracker.list_requests(
        project_name=project, request_type="query_run", page=1, page_size=50,
        # Finished benchmark runs: "benchmark succeeded" (all passed), "benchmark
        # failed" (normal: violations found), or "completed" on older versions.
        custom_filter={"cloud_account": acct["account_id"], "run_type": "benchmark",
                       "state": {"$in": list(BENCHMARK_OUTCOMES)}},
    )
    runs = result.get("runs", []) if ok else []
    wanted = args.get("benchmark_id")
    latest = {}
    for run in runs:  # newest first
        bench = run.get("benchmark_id") or "custom"
        if (wanted is None or bench == wanted) and bench not in latest:
            latest[bench] = run
    if not latest:
        return {"error": f"No completed benchmark runs{' for ' + wanted if wanted else ''} on this account. "
                         "Start one with start_benchmark.",
                "url": ctx.link(account_path(project, acct))}

    max_controls = max(1, min(int(args.get("max_controls") or 15), 50))
    benchmarks = []
    for bench, run in latest.items():
        rid = run.get("request_id")
        entry = {"benchmark_id": bench, "category": run.get("mod_type"), "ran_at": run.get("requested_on"),
                 "outcome": BENCHMARK_OUTCOMES.get(run.get("state"), run.get("state")),
                 "run_id": rid, "url": ctx.link(f"{account_path(project, acct)}/logs/{rid}")}
        try:
            data = load_benchmark_results(rid)
        except Exception as e:
            data, entry["error"] = None, f"Could not read results: {e}"
        if data is None:
            entry.setdefault("error", "Results file not found (it may have expired).")
        elif data.get("credential_error"):
            entry["error"] = "Every control errored; this usually means invalid or missing cloud credentials."
        else:
            failing = sorted((c for c in data.get("failed_controls", []) if c.get("status") == "alarm"),
                             key=lambda c: c.get("total_failed", 0), reverse=True)
            entry.update({
                "title": data.get("benchmark_title"),
                "summary": data.get("summary"),
                "failing_controls": [
                    {"control_id": c.get("control_id"), "title": c.get("title"), "service": c.get("service"),
                     "severity": c.get("severity"), "failed_resources": c.get("total_failed"),
                     "examples": [{"resource": r.get("resource"), "reason": r.get("reason")}
                                  for r in (c.get("affected_resources") or [])[:3]]}
                    for c in failing[:max_controls]
                ],
                "failing_controls_total": len(failing),
            })
        benchmarks.append(entry)
    return {"account_id": acct["account_id"], "benchmarks": benchmarks}


@tool(
    "list_open_alerts",
    "Open cloud alerts (from the cloud provider's alerting) for a project, optionally "
    "for one account: what fired, severity, when, and on which resource.",
    {
        "type": "object",
        "properties": {
            "project_name": ACCOUNT_ARGS["project_name"],
            "account_id": {"type": "string", "description": "Only this cloud account (optional)."},
            "limit": {"type": "integer", "description": "Max alerts (default 25, max 100)."},
        },
    },
    permission=["project_get"],  # GET .../alerts (project members)
    takes_project=True,
)
async def _list_open_alerts(ctx: ToolContext, args: dict):
    project = args["project_name"]
    if args.get("account_id"):
        acct, err = await resolve_account(ctx, project, args["account_id"])
        if err:
            return err
    limit = max(1, min(int(args.get("limit") or 25), 100))
    manager = ctx.service("alerts_manager")
    result = await manager.list_alerts(
        status="open", project_name=project, account_id=args.get("account_id"), page=1, page_size=limit,
    )
    alerts = []
    for a in result.get("alerts", []):
        platform, payload = a.get("cloud_platform") or "", a.get("alert") or {}
        try:  # the same summary and severity the alert emails use
            summary = manager._extract_alert_summary(platform, payload)
            severity = manager._extract_severity(platform, payload)
        except Exception:
            summary, severity = None, None
        alerts.append({
            "alert_id": a.get("cloud_alert_id"),
            "summary": summary,
            "severity": severity,
            "cloud_platform": platform,
            "account_id": a.get("account_id"),
            "opened_at": a.get("created_at"),
            "updated_at": a.get("updated_at"),
            "url": ctx.link(f"/dashboard/projects/{project}/cloud_accounts/{platform}/{a.get('account_id')}/alerts"),
        })
    return {"project_name": project, "open_alerts": alerts,
            "total_open": (result.get("pagination") or {}).get("total_items", len(alerts))}
