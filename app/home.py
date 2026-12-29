"""
Home: what needs the user's attention, how current the inventory is, and where
they were working.

Every section filters by the projects the user may see *in the query* (app/access.py
Access.projects), with the same permission the destination page needs, so counts,
order and limits only ever involve permitted records. Sections the user has no
permission for are left out of the response. Each section is computed on its own:
one failing shows as unavailable and the rest still load. Nothing here reads run
artifacts, calls cloud APIs, Loki or a model.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Dict, List, Optional

from app.access import Access, project_filter
from app.run_types import run_type_key, run_type_name

logger = logging.getLogger("uvicorn.error")

FAILED_STATES = ["failed", "execution failed", "timed out"]
RUNNING_STATES = ["queued", "in progress"]
FINISHED_STATES = FAILED_STATES + ["completed", "benchmark succeeded", "benchmark failed"]
OPEN_TASK_STATES = ["todo", "in_progress", "blocked"]
FAILURE_WINDOW_DAYS = 7
DEFAULT_FRESH_DAYS = 7
OVERDUE_GRACE = timedelta(hours=1)
MAX_ITEMS = 25          # per attention source
COVERAGE_ACCOUNTS = 5000  # accounts summarised at most
TF = "terraform_run"
CLOUD_RUNS = ["query_run", "discovery_run"]

STATE_NAMES = {
    "failed": "Failed", "execution failed": "Execution failed", "timed out": "Timed out",
    "completed": "Completed", "benchmark succeeded": "All checks passed",
    "benchmark failed": "Violations found", "queued": "Queued", "in progress": "Running",
    "planned": "Awaiting approval", "rejected": "Rejected", "cancelled": "Cancelled",
    "approval_timed_out": "Approval timed out",
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value) -> Optional[str]:
    """Times are stored both as ISO strings and as dates; hand the page ISO with a zone."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    text = str(value)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat()
    except ValueError:
        return text


def _union(*project_sets: Optional[List[str]]) -> Optional[List[str]]:
    if any(p is None for p in project_sets):
        return None
    return sorted(set().union(*project_sets))


def _p(project: str) -> str:
    return f"/dashboard/projects/{project}"


def run_url(access: Access, run: dict) -> str:
    """The run's page when the user may open it (run details need workspace execute),
    else the page of what it ran against."""
    project = run.get("project_name") or ""
    rid = run.get("request_id")
    account = run.get("cloud_account") or run.get("account_id")
    if run.get("request_type") == TF and run.get("workspace_name"):
        base = f"{_p(project)}/workspaces/{run['workspace_name']}"
    elif account and run.get("cloud_platform"):
        base = f"{_p(project)}/cloud_accounts/{run['cloud_platform']}/{account}"
    else:
        return _p(project)
    return f"{base}/logs/{rid}" if access.can(project, "project_workspace_execute") else base


def run_summary(access: Access, run: dict) -> dict:
    kind = run_type_key(run.get("request_type") or "", run.get("phases"), run.get("run_type") or "")
    return {
        "request_id": run.get("request_id"),
        "project": run.get("project_name"),
        "target": run.get("workspace_name") or run.get("cloud_account") or "",
        "target_type": "workspace" if run.get("request_type") == TF else "cloud_account",
        "cloud_platform": run.get("cloud_platform"),
        "type": kind,
        "type_name": run_type_name(run.get("request_type") or "", run.get("phases"), run.get("run_type") or ""),
        "state": run.get("state"),
        "state_name": STATE_NAMES.get(run.get("state") or "", run.get("state") or ""),
        "requested_by": run.get("requested_by"),
        "requested_on": _iso(run.get("requested_on")),
        "mine": run.get("requested_by") == access.username,
        "url": run_url(access, run),
    }


RUN_FIELDS = {"_id": 0, "request_id": 1, "request_type": 1, "project_name": 1, "workspace_name": 1,
              "cloud_account": 1, "cloud_platform": 1, "phases": 1, "run_type": 1, "benchmark_id": 1,
              "state": 1, "requested_by": 1, "requested_on": 1, "plan_summary": 1, "trigger_source": 1,
              "is_speculative": 1}


# --------------------------------------------------------------------------- sources

async def reviews(db, access: Access, scope: Optional[str]) -> dict:
    """Plans waiting for an approval this user may give (workspace execute)."""
    where = project_filter(access.projects("project_workspace_execute"), scope)
    if where is None:
        return {"items": [], "total": 0}
    query = {**where, "request_type": TF, "state": "planned", "is_speculative": {"$ne": True}}
    rows = await db["requests"].find(query, RUN_FIELDS).sort("requested_on", 1).limit(MAX_ITEMS).to_list(None)
    total = await db["requests"].count_documents(query)
    items = []
    for run in rows:
        summary = run.get("plan_summary") or {}
        counts = {k: int(summary.get(k) or 0) for k in ("add", "change", "destroy", "replace")}
        item = run_summary(access, run)
        item.update({
            "kind": "review", "changes": counts if any(counts.values()) else None,
            "destroys": counts["destroy"] + counts["replace"] > 0 or item["type"] == "destroy",
            "trigger": run.get("trigger_source") or "manual",
            "url": f"{_p(run['project_name'])}/workspaces/{run.get('workspace_name')}/logs/{run['request_id']}",
        })
        items.append(item)
    return {"items": items, "total": total}


async def alerts(db, access: Access, scope: Optional[str]) -> dict:
    """Open alerts, one row per cloud account (each alert is already one per alarm)."""
    where = project_filter(access.projects(), scope)
    if where is None:
        return {"items": [], "total": 0, "alerts": 0}
    pipeline = [
        {"$match": {**where, "status": "open"}},
        {"$group": {"_id": {"p": "$project_name", "c": "$cloud_platform", "a": "$account_id"},
                    "count": {"$sum": 1}, "oldest": {"$min": "$created_at"}, "latest": {"$max": "$updated_at"}}},
        {"$facet": {
            "top": [{"$sort": {"count": -1, "oldest": 1}}, {"$limit": MAX_ITEMS}],
            "totals": [{"$group": {"_id": None, "groups": {"$sum": 1}, "alerts": {"$sum": "$count"}}}],
        }},
    ]
    result = (await db["alerts"].aggregate(pipeline).to_list(None) or [{}])[0]
    totals = (result.get("totals") or [{}])[0] if result.get("totals") else {}
    items = []
    for row in result.get("top") or []:
        key = row["_id"]
        items.append({
            "kind": "alerts", "project": key["p"], "cloud_platform": key["c"], "target": key["a"],
            "count": row["count"], "since": _iso(row.get("oldest")), "updated": _iso(row.get("latest")),
            "url": f"{_p(key['p'])}/cloud_accounts/{key['c']}/{key['a']}/alerts",
        })
    return {"items": items, "total": totals.get("groups", 0), "alerts": totals.get("alerts", 0)}


async def _latest_finished(db, match: dict, key: dict) -> List[dict]:
    """The latest finished run per target, and how many of the target's runs in the
    window failed; only targets whose latest run failed."""
    since = (_now() - timedelta(days=FAILURE_WINDOW_DAYS)).isoformat()
    pipeline = [
        {"$match": {**match, "requested_on": {"$gte": since}, "state": {"$in": FINISHED_STATES}}},
        {"$sort": {"requested_on": -1}},
        {"$group": {"_id": key, "run": {"$first": "$$ROOT"},
                    "failures": {"$sum": {"$cond": [{"$in": ["$state", FAILED_STATES]}, 1, 0]}}}},
        {"$match": {"run.state": {"$in": FAILED_STATES}}},
        {"$sort": {"run.requested_on": -1}},
        {"$limit": MAX_ITEMS},
    ]
    return await db["requests"].aggregate(pipeline).to_list(None)


async def failures(db, access: Access, scope: Optional[str]) -> dict:
    """Targets whose latest run failed (a later success clears it). Benchmarks that
    found violations finished; they are findings, not failures. Discovery shows
    under coverage."""
    found = []
    tf_where = project_filter(_union(access.projects("project_workspace_get"),
                                     access.projects("project_workspace_execute")), scope)
    if tf_where is not None:
        found += await _latest_finished(
            db, {**tf_where, "request_type": TF, "is_speculative": {"$ne": True}},
            {"p": "$project_name", "w": "$workspace_name"})
    cloud_where = project_filter(access.projects("project_cloud_account_get"), scope)
    if cloud_where is not None:
        found += await _latest_finished(
            db, {**cloud_where, "request_type": "query_run"},
            {"p": "$project_name", "a": "$cloud_account", "t": "$run_type", "b": "$benchmark_id"})
    found.sort(key=lambda r: str(r["run"].get("requested_on") or ""), reverse=True)
    items = []
    for row in found[:MAX_ITEMS]:
        item = run_summary(access, row["run"])
        item.update({"kind": "failure", "failures": row["failures"], "benchmark": row["run"].get("benchmark_id")})
        items.append(item)
    return {"items": items, "total": len(found)}


# Statuses an exclusion ("not needed for this account") never hides
REAL_PROBLEMS = ("failed", "violations", "couldnt_run", "broken")
EXCLUSION_AREAS = ("inventory", "compliance", "alerts")


def excluded_from(account_doc: dict, area: str) -> Optional[dict]:
    """Who marked the account as not needing this area, and when; None if they didn't."""
    found = (account_doc.get("coverage_exclusions") or {}).get(area)
    return found if isinstance(found, dict) else None


def fresh_days() -> int:
    """How old an unscheduled account's inventory may be and still count as current
    (Helm: inventory.freshDays)."""
    try:
        from app.app_config_manager import ConfigManager
        return max(1, int((ConfigManager.get_config("inventory") or {}).get("fresh_days") or DEFAULT_FRESH_DAYS))
    except Exception:
        return DEFAULT_FRESH_DAYS


def schedule_interval(frequency: str) -> Optional[timedelta]:
    """How often a schedule runs: rate(...) or a cron expression."""
    try:
        from app.scheduler import Scheduler
        parsed = Scheduler._parse_frequency(None, frequency or "")
        if parsed["type"] == "rate":
            return timedelta(seconds=parsed["interval_seconds"])
        from croniter import croniter
        it = croniter(parsed["expression"], _now())
        first = it.get_next(datetime)
        return it.get_next(datetime) - first
    except Exception:
        return None


async def coverage(db, access: Access, scope: Optional[str]) -> dict:
    """Summary of inventory_rows: counts, the oldest stale data, the newest discovery,
    and the failed or stale accounts for Needs attention."""
    where = project_filter(access.projects("project_cloud_account_get"), scope)
    if where is None:
        return {"accounts": 0, "counts": {}, "items": []}
    rows = await inventory_rows(db, access, scope)
    counts = {s: sum(1 for r in rows if r["status"] == s)
              for s in ("current", "stale", "failed", "never", "running", "excluded")}
    items = [{"kind": "coverage", "status": r["status"], "project": r["project"], "cloud_platform": r["cloud_platform"],
              "target": r["account"], "last_attempt": r["last_attempt"], "last_good": r["last_good"],
              "every": r["every"], "url": r["url"]} for r in rows if r["status"] in ("failed", "stale")]
    items.sort(key=lambda i: (i["status"] != "failed", i.get("last_good") or ""))
    stale = [r["last_good"] for r in rows if r["status"] == "stale" and r["last_good"]]
    good = [r["last_good"] for r in rows if r["last_good"]]
    return {"accounts": len(rows), "truncated": len(rows) >= COVERAGE_ACCOUNTS, "counts": counts,
            "last_discovery": max(good, default=None), "oldest_stale": min(stale, default=None),
            "fresh_days": fresh_days(), "items": items[:MAX_ITEMS], "total": len(items)}


async def inventory_rows(db, access: Access, scope: Optional[str]) -> List[dict]:
    """How current each cloud account's inventory is, by the age of its last good
    discovery: within its schedule's interval (plus grace) when it has a discovery
    schedule, else within fresh_days. One status per account:
    running, failed (latest discovery failed), never (no good discovery), stale, current."""
    where = project_filter(access.projects("project_cloud_account_get"), scope)
    if where is None:
        return []

    # A few set-based queries, joined here: the accounts, the latest discovery and the
    # latest good one per account (one pass each over the requests index), and the
    # enabled discovery schedules.
    rows = await db["cloud_accounts"].find(where, {"_id": 0, "project_name": 1, "account_id": 1, "cloud_platform": 1,
                                                   "coverage_exclusions": 1})\
        .limit(COVERAGE_ACCOUNTS).to_list(None)

    async def latest(extra: dict) -> dict:
        pipeline = [
            {"$match": {"request_type": "discovery_run", **where, **extra}},
            {"$sort": {"project_name": 1, "cloud_account": 1, "requested_on": -1}},
            {"$group": {"_id": {"p": "$project_name", "a": "$cloud_account"},
                        "state": {"$first": "$state"}, "requested_on": {"$first": "$requested_on"}}},
        ]
        return {(r["_id"]["p"], r["_id"]["a"]): r for r in await db["requests"].aggregate(pipeline).to_list(None)}

    async def schedules() -> dict:
        found: dict = {}
        async for s in db["schedules"].find({"status": "enabled", "payload.run_type": "discovery", **where},
                                            {"_id": 0, "project_name": 1, "payload.cloud_account": 1, "frequency": 1}):
            found.setdefault((s.get("project_name"), (s.get("payload") or {}).get("cloud_account")), []).append(s)
        return found

    last_runs, good_runs, scheduled = await asyncio.gather(latest({}), latest({"state": "completed"}), schedules())
    now = _now()
    window = timedelta(days=fresh_days())
    intervals: Dict[str, Optional[timedelta]] = {}
    out = []
    for row in rows:
        key = (row["project_name"], row["account_id"])
        last, good = last_runs.get(key), good_runs.get(key)
        good_at = _iso((good or {}).get("requested_on"))
        allowed = window
        every = None
        for sched in scheduled.get(key) or []:
            freq = sched.get("frequency") or ""
            if freq not in intervals:
                intervals[freq] = schedule_interval(freq)
            if intervals[freq] and (every is None or intervals[freq] > every):
                every = intervals[freq]
        if every:
            allowed = every + OVERDUE_GRACE
        if last is not None and last.get("state") in RUNNING_STATES:
            status = "running"
        elif last is not None and last.get("state") != "completed":
            status = "failed"
        elif not good_at:
            status = "never"
        elif now - datetime.fromisoformat(good_at) > allowed:
            status = "stale"
        else:
            status = "current"
        excluded = excluded_from(row, "inventory")
        if excluded and status not in REAL_PROBLEMS:
            status = "excluded"   # marked not needed; a real problem (failed) still shows
        project, platform, account = row["project_name"], row.get("cloud_platform"), row["account_id"]
        out.append({"project": project, "account": account, "cloud_platform": platform, "status": status,
                    "excluded": excluded,
                    "last_attempt": _iso((last or {}).get("requested_on")), "last_good": good_at,
                    "every": int(every.total_seconds()) if every else None,
                    "url": f"{_p(project)}/cloud_accounts/{platform}/{account}"})
    return out


async def tasks(db, access: Access, scope: Optional[str]) -> dict:
    """Open tasks assigned to the user. Blocked and overdue ones need attention."""
    where = project_filter(access.projects(), scope)
    if where is None:
        return {"items": [], "attention": [], "total": 0}
    query = {**where, "assignedTo": access.username, "status": {"$in": OPEN_TASK_STATES}}
    fields = {"_id": 0, "id": 1, "title": 1, "status": 1, "priority": 1, "dueDate": 1, "project_name": 1}
    rows = await db["tasks"].find(query, fields).sort("dueDate", 1).limit(100).to_list(None)
    today = _now().date().isoformat()
    items, attention = [], []
    for task in rows:
        due = str(task.get("dueDate") or "")[:10] or None
        item = {"kind": "task", "project": task.get("project_name"), "id": task.get("id"),
                "title": task.get("title") or "Untitled task", "status": task.get("status"),
                "priority": task.get("priority"), "due": due,
                "overdue": bool(due and due < today), "url": f"{_p(task.get('project_name'))}/tasks/{task.get('id')}"}
        (attention if item["status"] == "blocked" or item["overdue"] else items).append(item)
    return {"items": items[:8], "attention": attention[:MAX_ITEMS], "total": len(rows)}


async def recent_runs(db, access: Access, scope: Optional[str], limit: int = 5) -> dict:
    found = []
    tf_where = project_filter(_union(access.projects("project_workspace_get"),
                                     access.projects("project_workspace_execute")), scope)
    if tf_where is not None:
        found += await db["requests"].find({**tf_where, "request_type": TF}, RUN_FIELDS) \
            .sort("requested_on", -1).limit(limit).to_list(None)
    cloud_where = project_filter(access.projects("project_cloud_account_get"), scope)
    if cloud_where is not None:
        found += await db["requests"].find({**cloud_where, "request_type": {"$in": CLOUD_RUNS}}, RUN_FIELDS) \
            .sort("requested_on", -1).limit(limit).to_list(None)
    found.sort(key=lambda r: str(r.get("requested_on") or ""), reverse=True)
    return {"items": [run_summary(access, r) for r in found[:limit]]}


async def projects(db, access: Access, scope: Optional[str], limit: int = 6) -> dict:
    """A few of the user's projects (latest changed first) with their counts."""
    where = project_filter(access.projects())
    if where is None:
        return {"items": [], "total": 0}
    if scope:
        where = {"project_name": scope}
    rows = await db["projects"].find(where, {"_id": 0, "project_name": 1, "description": 1, "updated_at": 1}) \
        .sort("updated_at", -1).limit(limit).to_list(None)
    total = await db["projects"].count_documents(project_filter(access.projects()) or {})
    names = [r["project_name"] for r in rows]

    async def count(collection: str, extra: Optional[dict] = None) -> Dict[str, int]:
        pipeline = [{"$match": {"project_name": {"$in": names}, **(extra or {})}},
                    {"$group": {"_id": "$project_name", "n": {"$sum": 1}}}]
        return {r["_id"]: r["n"] for r in await db[collection].aggregate(pipeline).to_list(None)}

    workspaces, accounts, open_alerts = await asyncio.gather(
        count("workspaces"), count("cloud_accounts"), count("alerts", {"status": "open"}))
    items = [{"project": n, "description": r.get("description") or "", "updated": _iso(r.get("updated_at")),
              "workspaces": workspaces.get(n, 0), "accounts": accounts.get(n, 0),
              "open_alerts": open_alerts.get(n, 0), "url": _p(n)} for n, r in zip(names, rows)]
    return {"items": items, "total": total}


async def checklist(db, access: Access, scope: Optional[str], collapsed: bool) -> Optional[dict]:
    """Getting started, from real state. Steps the user can't do are left out."""
    where = project_filter(access.projects(), scope)
    has_project = where is not None and await db["projects"].count_documents(where, limit=1) > 0

    async def exists(collection: str, extra: dict) -> bool:
        if where is None:
            return False
        return await db[collection].count_documents({**where, **extra}, limit=1) > 0

    accessible = access.projects()
    single = scope or (accessible[0] if accessible and len(accessible) == 1 else None)
    base = _p(single) if single else "/dashboard/projects"

    def step(key: str, title: str, done: bool, perm: str, path: str) -> Optional[dict]:
        if not access.any_projects(perm):
            return None
        return {"key": key, "title": title, "done": done, "url": f"{base}{path}" if single else base}

    has_account, has_discovery, has_benchmark, has_repo, has_workspace, has_plan = await asyncio.gather(
        exists("cloud_accounts", {}),
        exists("requests", {"request_type": "discovery_run", "state": "completed"}),
        exists("requests", {"request_type": "query_run", "run_type": "benchmark",
                            "state": {"$in": ["completed", "benchmark succeeded", "benchmark failed"]}}),
        exists("github_repos", {}), exists("workspaces", {}), exists("requests", {"request_type": TF}))
    tracks = []
    inventory = [s for s in (
        step("account", "Connect a cloud account", has_account, "project_cloud_account_create", "/cloud_accounts/create"),
        step("discovery", "Run discovery", has_discovery, "project_cloud_account_query_run", "/cloud_accounts"),
        step("benchmark", "Run a benchmark", has_benchmark, "project_cloud_account_query_run", "/cloud_accounts"),
    ) if s]
    infra = [s for s in (
        step("repo", "Link a Git repository", has_repo, "project_git_repo_add", "/git_repos/add"),
        step("workspace", "Create a workspace", has_workspace, "project_workspace_create", "/workspaces/create"),
        step("plan", "Plan a workspace", has_plan, "project_workspace_execute", "/workspaces"),
    ) if s]
    if inventory:
        tracks.append({"key": "inventory", "title": "Inventory and compliance", "steps": inventory})
    if infra:
        tracks.append({"key": "infrastructure", "title": "Infrastructure as code", "steps": infra})
    if not has_project:
        # no project yet: creating one is the first step; without that right, the page
        # shows the no-projects state instead
        if scope is None and access.can_org("org_project_create"):
            return {"create_project": {"title": "Create a project", "url": "/dashboard/projects/create"},
                    "tracks": [], "done": 0, "total": 1, "collapsed": collapsed}
        return None
    steps = [s for t in tracks for s in t["steps"]]
    if not steps or all(s["done"] for s in steps):
        return None
    return {"create_project": None, "tracks": tracks, "done": sum(1 for s in steps if s["done"]),
            "total": len(steps), "collapsed": collapsed}


# --------------------------------------------------------------------------- Home

ATTENTION_ORDER = {"review_destroy": 0, "review": 1, "alerts": 2, "compliance": 3, "failure": 4, "coverage": 5,
                   "token": 6, "task": 7}
SOURCE_LABELS = {"reviews": "Plan reviews", "alerts": "Alerts", "compliance": "Compliance", "failures": "Failed runs",
                 "coverage": "Discovery coverage", "tokens": "Your API tokens", "tasks": "Tasks"}


def _reason(item: dict) -> str:
    kind = item["kind"]
    if kind == "review":
        return "Destroys resources" if item.get("destroys") else "Waiting for approval"
    if kind == "alerts":
        return "Open alerts"
    if kind == "failure":
        return "Latest run failed"
    if kind == "coverage":
        return "Discovery failed" if item["status"] == "failed" else "Inventory stale"
    if kind == "task":
        return "Blocked" if item.get("status") == "blocked" else "Overdue"
    if kind == "compliance":
        return "Violations" if item["status"] == "violations" else "Couldn't run"
    if kind == "token":
        return "Expired" if item.get("expired") else "Expires soon"
    return ""


def _order_key(item: dict) -> int:
    """By kind; within a kind, sources already order their items (oldest waiting
    review first, most alerts first, newest failure first, failed discovery first)."""
    kind = item["kind"]
    if kind == "review":
        kind = "review_destroy" if item.get("destroys") else "review"
    return ATTENTION_ORDER[kind]


async def _section(name: str, make: Callable[[], Awaitable], status: Dict[str, str]):
    try:
        result = await make()
        status[name] = "ok"
        return result
    except Exception as e:
        logger.warning("Home section %s failed: %s", name, e, exc_info=True)
        status[name] = "error"
        return None


async def build(db, access: Access, scope: Optional[str], prefs: dict) -> dict:
    from app import home_status  # it builds on this module
    status: Dict[str, str] = {}
    wanted = {
        "reviews": access.any_projects("project_workspace_execute"),
        "alerts": access.any_projects(),
        "failures": access.any_projects("project_workspace_get") or access.any_projects("project_workspace_execute")
        or access.any_projects("project_cloud_account_get"),
        "coverage": access.any_projects("project_cloud_account_get"),
        "tasks": access.any_projects(),
        "runs": access.any_projects("project_workspace_get") or access.any_projects("project_workspace_execute")
        or access.any_projects("project_cloud_account_get"),
        "projects": access.any_projects(),
        "compliance": access.any_projects("project_cloud_account_get"),
    }
    makers = {
        "reviews": lambda: reviews(db, access, scope),
        "alerts": lambda: alerts(db, access, scope),
        "failures": lambda: failures(db, access, scope),
        "coverage": lambda: coverage(db, access, scope),
        "tasks": lambda: tasks(db, access, scope),
        "runs": lambda: recent_runs(db, access, scope),
        "projects": lambda: projects(db, access, scope),
        # expanded unless the user collapsed it (the old "hidden" setting is ignored)
        "checklist": lambda: checklist(db, access, scope, bool(prefs.get("checklist_collapsed"))),
        "compliance": lambda: home_status.compliance_rows(db, access, scope),
        "tokens": lambda: home_status.expiring_tokens(db, access.username),
        "platform": lambda: home_status.platform_health(db),
    }
    always = {"checklist", "tokens"} | ({"platform"} if access.org_admin else set())
    names = [n for n in makers if n in always or wanted.get(n)]
    results = dict(zip(names, await asyncio.gather(*(_section(n, makers[n], status) for n in names))))

    attention, unavailable = [], []
    for source in ("reviews", "alerts", "compliance", "failures", "coverage", "tokens", "tasks"):
        if source not in results:
            continue
        data = results[source]
        if data is None:
            unavailable.append(SOURCE_LABELS[source])
            continue
        if source == "compliance":
            attention += home_status.compliance_attention(data)
        elif source == "tokens":
            attention += data
        else:
            attention += data.get("attention" if source == "tasks" else "items") or []
    for item in attention:
        item["reason"] = _reason(item)
    attention.sort(key=_order_key)

    sections: dict = {"attention": {"items": attention, "unavailable": unavailable,
                                    "sources": [SOURCE_LABELS[s] for s in SOURCE_LABELS if s in results]}}
    if "reviews" in results and results["reviews"] is not None:
        sections["attention"]["reviews_total"] = results["reviews"]["total"]
    if "coverage" in results:
        cov = results["coverage"]
        sections["coverage"] = {"status": status["coverage"], **({k: cov[k] for k in (
            "accounts", "counts", "truncated", "last_discovery", "oldest_stale", "fresh_days")}
                                                                if cov else {})}
    for name in ("runs", "projects"):
        if name in results:
            sections[name] = {"status": status[name], **(results[name] or {})}
    if "tasks" in results:
        sections["tasks"] = {"status": status["tasks"],
                             **({"items": results["tasks"]["items"], "total": results["tasks"]["total"]}
                                if results["tasks"] else {})}
    if results.get("checklist"):
        sections["checklist"] = results["checklist"]
    if "platform" in results:
        sections["platform"] = {"status": status["platform"], "items": results["platform"] or []}
    sections["tiles"] = await home_status.tiles(db, access, scope, {
        "coverage": results.get("coverage"), "alerts": results.get("alerts"), "reviews": results.get("reviews"),
        "compliance": results.get("compliance")})
    return {"generated_at": _now().isoformat(), "sections": sections}
