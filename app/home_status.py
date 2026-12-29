"""
Home status: the tiles (inventory, compliance, alerts, changes), the lists behind
their numbers, the user's own expiring API tokens, and platform health for org admins.

Every count is per cloud account or workspace, worked out from what Qubiva already
stores (run records, account settings, org settings). Nothing here opens run artifacts
or calls a cloud, Loki or a model. Permissions are applied in each query with the
permission of the page the number leads to (app/access.py); a line the user may not
see is left out, never shown as zero.
"""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from app.access import Access, project_filter
from app.home import (COVERAGE_ACCOUNTS, FAILED_STATES, OVERDUE_GRACE, REAL_PROBLEMS, RUNNING_STATES, TF, _iso, _now,
                      _p, _union, excluded_from, fresh_days, inventory_rows, schedule_interval)

logger = logging.getLogger("uvicorn.error")

PASSED, VIOLATIONS, FINISHED = "benchmark succeeded", "benchmark failed", "completed"
RESULT_STATES = [PASSED, VIOLATIONS, FINISHED]
TOKEN_WARN_DAYS = 14
STUCK_QUEUED = timedelta(minutes=15)
LIST_LIMIT = 25

Key = Tuple[str, str]  # (project, account)


def retention_days() -> int:
    try:
        from app.deps import get_request_tracker
        return int(get_request_tracker().retention_days)
    except Exception:
        return 90


# --------------------------------------------------------------------------- compliance

async def compliance_rows(db, access: Access, scope: Optional[str]) -> List[dict]:
    """One row per cloud account: its compliance from the latest run of each benchmark.

    status, worst first: violations (a benchmark's latest result found violations),
    couldnt_run (a benchmark's latest attempt failed, e.g. sign-in), unknown (a run
    finished without saying whether checks passed), stale (all passing, but the newest
    result is behind its schedule, or older than fresh_days without one), passing,
    never (no benchmark within the run retention)."""
    where = project_filter(access.projects("project_cloud_account_get"), scope)
    if where is None:
        return []
    accounts = await db["cloud_accounts"].find(where, {"_id": 0, "project_name": 1, "account_id": 1, "cloud_platform": 1,
                                                       "coverage_exclusions": 1}) \
        .limit(COVERAGE_ACCOUNTS).to_list(None)

    async def latest(extra: dict) -> Dict[Tuple[str, str, str], dict]:
        pipeline = [
            {"$match": {"request_type": "query_run", "run_type": "benchmark", **where, **extra}},
            {"$sort": {"project_name": 1, "cloud_account": 1, "requested_on": -1}},
            {"$group": {"_id": {"p": "$project_name", "a": "$cloud_account", "b": "$benchmark_id"},
                        "state": {"$first": "$state"}, "requested_on": {"$first": "$requested_on"},
                        "request_id": {"$first": "$request_id"}}},
        ]
        rows = await db["requests"].aggregate(pipeline).to_list(None)
        return {(r["_id"]["p"], r["_id"]["a"], r["_id"].get("b") or ""): r for r in rows}

    async def schedules() -> Dict[Key, List[str]]:
        found: Dict[Key, List[str]] = {}
        async for s in db["schedules"].find({"status": "enabled", "payload.run_type": "benchmark", **where},
                                            {"_id": 0, "project_name": 1, "payload.cloud_account": 1, "frequency": 1}):
            found.setdefault((s.get("project_name"), (s.get("payload") or {}).get("cloud_account")), []) \
                .append(s.get("frequency") or "")
        return found

    attempts, results, scheduled = await asyncio.gather(
        latest({"state": {"$nin": RUNNING_STATES}}), latest({"state": {"$in": RESULT_STATES}}), schedules())
    by_account: Dict[Key, dict] = {}
    for (p, a, b), r in attempts.items():
        by_account.setdefault((p, a), {"attempts": {}, "results": {}})["attempts"][b] = r
    for (p, a, b), r in results.items():
        by_account.setdefault((p, a), {"attempts": {}, "results": {}})["results"][b] = r

    now, window = _now(), timedelta(days=fresh_days())
    intervals: Dict[str, Optional[timedelta]] = {}
    out = []
    for acc in accounts:
        key = (acc["project_name"], acc["account_id"])
        info = by_account.get(key) or {"attempts": {}, "results": {}}
        res, att = info["results"], info["attempts"]
        violations = sorted(b for b, r in res.items() if r["state"] == VIOLATIONS)
        broken = sorted(b for b, r in att.items() if r["state"] in FAILED_STATES)
        unknown = sorted(b for b, r in res.items() if r["state"] == FINISHED)
        newest = max((_iso(r["requested_on"]) for r in res.values()), default=None)
        every = None
        for freq in scheduled.get(key) or []:
            if freq not in intervals:
                intervals[freq] = schedule_interval(freq)
            if intervals[freq] and (every is None or intervals[freq] > every):
                every = intervals[freq]
        allowed = (every + OVERDUE_GRACE) if every else window
        if violations:
            status = "violations"
        elif broken:
            status = "couldnt_run"
        elif unknown:
            status = "unknown"
        elif not att:
            status = "never"
        elif newest and now - datetime.fromisoformat(newest) > allowed:
            status = "stale"
        elif newest:
            status = "passing"
        else:
            status = "couldnt_run"  # attempted, never produced a result
        excluded = excluded_from(acc, "compliance")
        if excluded and status not in REAL_PROBLEMS:
            status = "excluded"   # excluded from the check; violations and failed runs still show
        out.append({"project": key[0], "account": key[1], "cloud_platform": acc.get("cloud_platform"),
                    "status": status, "excluded": excluded, "benchmarks": sorted(set(att) | set(res)), "violations": violations,
                    "broken": broken, "newest": newest,
                    "url": f"{_p(key[0])}/cloud_accounts/{acc.get('cloud_platform')}/{key[1]}"})
    return out


def compliance_attention(rows: List[dict]) -> List[dict]:
    """Findings for Needs attention, grouped so 200 accounts never make 200 rows: one
    row per benchmark with violations, and one per account whose benchmark couldn't run."""
    items = []
    by_benchmark: Dict[str, List[dict]] = {}
    for r in rows:
        for b in r["violations"]:
            by_benchmark.setdefault(b or "Benchmark", []).append(r)
    for bench, accs in sorted(by_benchmark.items(), key=lambda kv: -len(kv[1])):
        one = accs[0] if len(accs) == 1 else None
        items.append({"kind": "compliance", "status": "violations", "benchmark": bench, "accounts": len(accs),
                      "target": one["account"] if one else "", "project": one["project"] if one else "",
                      "cloud_platform": one["cloud_platform"] if one else None,
                      "since": max((a["newest"] or "" for a in accs), default=""),
                      "url": one["url"] if one else None,
                      "list": None if one else {"tile": "compliance", "state": "violations", "benchmark": bench}})
    failed: Dict[str, List[dict]] = {}
    for r in rows:
        if r["status"] == "couldnt_run":
            for b in r["broken"] or ["Benchmark"]:
                failed.setdefault(b or "Benchmark", []).append(r)
    for bench, accs in sorted(failed.items(), key=lambda kv: -len(kv[1])):
        one = accs[0] if len(accs) == 1 else None
        items.append({"kind": "compliance", "status": "couldnt_run", "benchmark": bench, "accounts": len(accs),
                      "target": one["account"] if one else "", "project": one["project"] if one else "",
                      "cloud_platform": one["cloud_platform"] if one else None, "url": one["url"] if one else None,
                      "list": None if one else {"tile": "compliance", "state": "couldnt_run", "benchmark": bench}})
    return items


# --------------------------------------------------------------------------- alerts

async def monitoring_rows(db, access: Access, scope: Optional[str]) -> List[dict]:
    """Per account, whether alerting is set up (needs account read, like its settings page)."""
    where = project_filter(access.projects("project_cloud_account_get"), scope)
    if where is None:
        return []
    rows = await db["cloud_accounts"].find(where, {"_id": 0, "project_name": 1, "account_id": 1, "cloud_platform": 1,
                                                   "alert_configuration.configured": 1,
                                                   "alert_configuration.status": 1, "coverage_exclusions": 1}) \
        .limit(COVERAGE_ACCOUNTS).to_list(None)
    out = []
    for r in rows:
        cfg = r.get("alert_configuration") or {}
        status = "broken" if cfg.get("status") == "invalid" else ("monitored" if cfg.get("configured") else "unmonitored")
        excluded = excluded_from(r, "alerts")
        if excluded and status not in REAL_PROBLEMS:
            status = "excluded"   # excluded from the check; broken forwarding still shows
        out.append({"project": r["project_name"], "account": r["account_id"], "cloud_platform": r.get("cloud_platform"),
                    "status": status, "excluded": excluded,
                    "url": f"{_p(r['project_name'])}/cloud_accounts/{r.get('cloud_platform')}/{r['account_id']}/alerts"})
    return out


# --------------------------------------------------------------------------- changes (IaC)

async def workspace_rows(db, access: Access, scope: Optional[str]) -> List[dict]:
    """Per workspace the user may see the runs of: its latest finished run, and whether
    it ran at all within the run retention."""
    where = project_filter(_union(access.projects("project_workspace_get"),
                                  access.projects("project_workspace_execute")), scope)
    if where is None:
        return []
    workspaces = await db["workspaces"].find(where, {"_id": 0, "project_name": 1, "name": 1}) \
        .limit(COVERAGE_ACCOUNTS).to_list(None)
    pipeline = [
        {"$match": {**where, "request_type": TF, "is_speculative": {"$ne": True}}},
        {"$sort": {"project_name": 1, "workspace_name": 1, "requested_on": -1}},
        {"$group": {"_id": {"p": "$project_name", "w": "$workspace_name"}, "state": {"$first": "$state"},
                    "requested_on": {"$first": "$requested_on"}}},
    ]
    last = {(r["_id"]["p"], r["_id"]["w"]): r for r in await db["requests"].aggregate(pipeline).to_list(None)}
    out = []
    for w in workspaces:
        run = last.get((w["project_name"], w["name"]))
        status = "never" if not run else ("failing" if run["state"] in FAILED_STATES else "ok")
        out.append({"project": w["project_name"], "workspace": w["name"], "status": status,
                    "last_run": _iso((run or {}).get("requested_on")),
                    "url": f"{_p(w['project_name'])}/workspaces/{w['name']}"})
    return out


async def destroy_reviews(db, access: Access, scope: Optional[str]) -> int:
    where = project_filter(access.projects("project_workspace_execute"), scope)
    if where is None:
        return 0
    return await db["requests"].count_documents({
        **where, "request_type": TF, "state": "planned", "is_speculative": {"$ne": True},
        "$or": [{"plan_summary.destroy": {"$gt": 0}}, {"plan_summary.replace": {"$gt": 0}}, {"phases": "destroy"}]})


# --------------------------------------------------------------------------- tiles

def _count(rows: List[dict], status: str) -> int:
    return sum(1 for r in rows if r["status"] == status)


async def tiles(db, access: Access, scope: Optional[str], sections: dict) -> dict:
    """The four tiles. A tile, or a line in it, the user may not see is left out."""
    out: dict = {}
    can_accounts = access.any_projects("project_cloud_account_get")
    can_runs = access.any_projects("project_workspace_get") or access.any_projects("project_workspace_execute")
    can_review = access.any_projects("project_workspace_execute")
    keep = retention_days()

    async def guarded(name, make):
        try:
            out[name] = {"status": "ok", **(await make())}
        except Exception as e:
            logger.warning("Home tile %s failed: %s", name, e, exc_info=True)
            out[name] = {"status": "error"}

    async def inventory():
        cov = sections.get("coverage")
        if cov is None:
            raise RuntimeError("inventory unavailable")
        return {"accounts": cov["accounts"], **cov["counts"], "fresh_days": fresh_days(), "retention_days": keep}

    async def compliance():
        rows = sections.get("compliance")
        if rows is None:
            raise RuntimeError("compliance unavailable")
        return {"accounts": len(rows), **{s: _count(rows, s) for s in
                                          ("passing", "violations", "couldnt_run", "unknown", "stale", "never", "excluded")},
                "fresh_days": fresh_days(), "retention_days": keep}

    async def alerts():
        data = {}
        a = sections.get("alerts")
        if a is None:
            raise RuntimeError("alerts unavailable")
        data.update({"open": a.get("alerts", 0), "accounts_with_open": a.get("total", 0)})
        if can_accounts:
            rows = await monitoring_rows(db, access, scope)
            data.update({"accounts": len(rows), "unmonitored": _count(rows, "unmonitored"),
                         "broken": _count(rows, "broken"), "excluded": _count(rows, "excluded")})
        return data

    async def changes():
        data = {}
        if can_review:
            rv = sections.get("reviews") or {}
            data.update({"to_review": rv.get("total", 0), "destroys": await destroy_reviews(db, access, scope)})
        if can_runs:
            rows = await workspace_rows(db, access, scope)
            data.update({"workspaces": len(rows), "failing": _count(rows, "failing"), "never": _count(rows, "never"),
                         "retention_days": keep})
        return data

    jobs = []
    if can_accounts:
        jobs += [guarded("inventory", inventory), guarded("compliance", compliance)]
    if access.any_projects():
        jobs.append(guarded("alerts", alerts))
    if can_review or can_runs:
        jobs.append(guarded("changes", changes))
    await asyncio.gather(*jobs)
    return out


# --------------------------------------------------------------------------- lists behind numbers

# What each list is, in one place: its title, what it means and what to do, and the
# button on each row. The tiles and the lists both read from here.
LIST_INFO = {
    ("inventory", "stale"): ("Inventory out of date",
                             "The last good discovery of these accounts is behind their schedule, or older than {fresh} days "
                             "when they have no schedule.", "Open"),
    ("inventory", "failed"): ("Discovery failed", "The latest discovery of these accounts failed.", "Open"),
    ("inventory", "never"): ("Never discovered",
                             "No discovery has run for these accounts in the last {keep} days, so Qubiva knows nothing "
                             "about their resources.", "Set up"),
    ("inventory", "current"): ("Inventory up to date", "", "Open"),
    ("inventory", "running"): ("Discovery running", "", "Open"),
    ("compliance", "violations"): ("Accounts with violations",
                                   "The latest result of a benchmark these accounts run found violations.", "Open"),
    ("compliance", "couldnt_run"): ("Benchmark couldn\u2019t run",
                                    "The latest benchmark attempt failed (for example, signing in to the cloud), so "
                                    "there is no current result.", "Open"),
    ("compliance", "unknown"): ("Benchmark result unknown",
                                "The benchmark finished without saying whether all checks passed.", "Open"),
    ("compliance", "stale"): ("Compliance out of date",
                              "All checks passed, but the latest result is behind its schedule, or older than {fresh} days "
                              "when there is no schedule.", "Open"),
    ("compliance", "never"): ("Never benchmarked",
                              "No benchmark has run for these accounts in the last {keep} days, so their compliance is "
                              "unknown.", "Set up"),
    ("compliance", "passing"): ("Passing", "", "Open"),
    ("alerts", "unmonitored"): ("Not sending alerts to Qubiva",
                                "Qubiva receives no cloud alerts from these accounts, because alert forwarding was never "
                                "set up. Set it up on each account\u2019s Alerts page.", "Set up"),
    ("alerts", "broken"): ("Alert forwarding broken",
                           "Alert forwarding was set up for these accounts, but it is marked invalid. Check it on the "
                           "account\u2019s Alerts page.", "Fix"),
    ("alerts", "monitored"): ("Sending alerts to Qubiva", "", "Open"),
    ("inventory", "excluded"): ("Excluded from the discovery check",
                                "Qubiva doesn\u2019t flag these accounts as never discovered or out of date. Discovery "
                                "itself keeps working, and a failed discovery still shows.", "Open"),
    ("compliance", "excluded"): ("Excluded from the benchmark check",
                                 "Qubiva doesn\u2019t flag these accounts as never benchmarked or out of date. Benchmarks "
                                 "keep working, and violations or benchmarks that couldn\u2019t run still show.", "Open"),
    ("alerts", "excluded"): ("Excluded from the alert forwarding check",
                             "Qubiva doesn\u2019t flag these accounts as not sending alerts. Alerts that do arrive still "
                             "show, and so does broken forwarding.", "Open"),
    ("changes", "failing"): ("Workspaces failing", "The latest run of these workspaces failed.", "Open"),
    ("changes", "never"): ("Workspaces not run",
                           "These workspaces have had no run in the last {keep} days.", "Open"),
    ("changes", "ok"): ("Workspaces", "", "Open"),
}

LISTS = {
    "inventory": ("project_cloud_account_get", ("current", "stale", "failed", "never", "running", "excluded")),
    "compliance": ("project_cloud_account_get",
                   ("passing", "violations", "couldnt_run", "unknown", "stale", "never", "excluded")),
    "alerts": ("project_cloud_account_get", ("monitored", "unmonitored", "broken", "excluded")),
    "changes": (None, ("ok", "failing", "never")),
}


# the lists where an account can be excluded from a check, or included again
EXCLUDABLE = {"inventory": ("never", "stale", "excluded"), "compliance": ("never", "stale", "unknown", "excluded"),
              "alerts": ("unmonitored", "excluded")}


async def list_rows(db, access: Access, scope: Optional[str], tile: str, state: str, q: str = "",
                    benchmark: Optional[str] = None, limit: int = LIST_LIMIT) -> dict:
    """The accounts or workspaces behind one number on a tile, filtered by q."""
    if tile not in LISTS or state not in LISTS[tile][1]:
        return {"items": [], "total": 0}
    title, about, action = LIST_INFO.get((tile, state), (state, "", "Open"))
    info = {"title": title, "about": about.format(fresh=fresh_days(), keep=retention_days()), "action": action}
    if tile == "inventory":
        rows = await inventory_rows(db, access, scope)
    elif tile == "compliance":
        rows = await compliance_rows(db, access, scope)
        if benchmark:
            rows = [r for r in rows if benchmark in r["violations"] or benchmark in r["broken"]]
    elif tile == "alerts":
        rows = await monitoring_rows(db, access, scope)
    else:
        rows = await workspace_rows(db, access, scope)
    rows = [r for r in rows if r["status"] == state]
    term = (q or "").strip().lower()
    if term:
        rows = [r for r in rows if term in (r.get("account") or r.get("workspace") or "").lower()
                or term in r["project"].lower()]
    if state == "stale":  # the longest without good data first
        rows.sort(key=lambda r: r.get("last_good") or r.get("newest") or "")
    else:
        rows.sort(key=lambda r: (r["project"], r.get("account") or r.get("workspace") or ""))
    items = []
    for r in rows[:limit]:
        name = r.get("account") or r.get("workspace")
        kind = "workspace" if r.get("workspace") else "account"
        sub = [r["project"]]
        if kind == "account":
            sub.insert(0, (r.get("cloud_platform") or "").upper())
        if r.get("violations"):
            sub.append("violations: " + ", ".join(r["violations"]))
        if r.get("broken"):
            sub.append("couldn't run: " + ", ".join(r["broken"]))
        ex = r.get("excluded")
        if ex:
            sub.append(f"excluded by {ex.get('by') or 'someone'}")
        item = {"kind": kind, "title": name, "subtitle": " · ".join(s for s in sub if s), "url": r["url"]}
        if kind == "account" and tile in EXCLUDABLE and state in EXCLUDABLE[tile] \
                and access.can(r["project"], "project_cloud_account_edit"):
            item["exclusion"] = {"area": tile, "project": r["project"], "cloud_platform": r.get("cloud_platform"),
                                 "account": name, "excluded": bool(ex)}
        items.append(item)
    return {"items": items, "total": len(rows), **info}


# --------------------------------------------------------------------------- your tokens

async def expiring_tokens(db, username: str) -> List[dict]:
    """The user's own API tokens that expire within TOKEN_WARN_DAYS, or expired this week."""
    user = await db["users"].find_one({"username": username}, {"_id": 0, "api_tokens": 1}) or {}
    now = _now()
    items = []
    for t in user.get("api_tokens") or []:
        try:
            created = datetime.fromisoformat(str(t.get("created_at")).replace("Z", "+00:00"))
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            expires = created + timedelta(hours=float(t.get("expiry_hours") or 0))
        except (TypeError, ValueError):
            continue
        left = expires - now
        if timedelta(days=-7) <= left <= timedelta(days=TOKEN_WARN_DAYS):
            items.append({"kind": "token", "title": t.get("token_name") or "API token", "expires": expires.isoformat(),
                          "expired": left.total_seconds() < 0, "url": "/dashboard/api-tokens"})
    items.sort(key=lambda i: i["expires"])
    return items


# --------------------------------------------------------------------------- platform health (org admins)

def _cert_expiry(pem: str) -> Optional[datetime]:
    try:
        from cryptography import x509
        text = (pem or "").strip()
        if not text:
            return None
        if "BEGIN CERTIFICATE" not in text:
            body = "".join(text.split())
            text = "-----BEGIN CERTIFICATE-----\n" + "\n".join(body[i:i + 64] for i in range(0, len(body), 64)) + \
                "\n-----END CERTIFICATE-----\n"
        cert = x509.load_pem_x509_certificate(text.encode())
        end = getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after.replace(tzinfo=timezone.utc)
        return end
    except Exception:
        return None


def _item(key, title, state, detail, url=None, hint=None):
    return {"key": key, "title": title, "state": state, "detail": detail, "url": url, "hint": hint}


async def platform_health(db) -> List[dict]:
    """Org admins only. From Qubiva's own settings and this server's state; it never
    contacts GitHub, the identity provider or a model to check. Each item is worked out
    on its own: one that fails shows as unknown, the rest still show."""
    out: List[dict] = []
    for key, title, url, check in PLATFORM_CHECKS:
        try:
            out += await check(db)
        except Exception as e:
            logger.warning("Platform health %s failed: %s", key, e)
            out.append(_item(key, title, "unknown", "Unknown", url))
    return out


async def _github(db):
    items = []

    gh = await db["org_settings"].find_one({"setting_type": "github_app"}, {"_id": 0, "app_id": 1}) or None
    installs = await db["github_installations"].count_documents({}) if gh else 0
    items.append(_item("github", "GitHub App", "ok" if gh else "off",
                       (f"Set up · installed on {installs} organisation{'s' if installs != 1 else ''}" if gh else "Not set up"),
                       "/dashboard/manage-github-app"))

    return items


async def _sso(db):
    items = []
    sso = await db["org_settings"].find_one({"setting_type": "sso"}, {"_id": 0, "enabled": 1, "saml_idp_cert": 1}) or {}
    if sso and sso.get("enabled"):
        end = _cert_expiry(sso.get("saml_idp_cert") or "")
        if end:
            days = (end - _now()).days
            state = "error" if days < 0 else ("warn" if days <= 30 else "ok")
            detail = (f"On · certificate expired {-days} days ago" if days < 0 else
                      f"On · certificate expires {end.date().isoformat()}" + (f" (in {days} days)" if days <= 30 else ""))
        else:
            state, detail = "ok", "On"
    else:
        state, detail = "off", "Off"
    items.append(_item("sso", "Single Sign-On", state, detail, "/dashboard/manage-sso"))

    return items


async def _mcp(db):
    from app import deps
    items = []
    if not deps.mcp_deployment_enabled():
        mcp = ("off", "Off in this deployment (Helm: mcp.enabled)")
    elif not deps.mcp_enabled():
        mcp = ("off", "Off")
    else:
        used = getattr(deps, "_last_mcp_use", 0.0)
        mcp = ("ok", "On" + (f" · last used {_ago(used)}" if used else " · not used since this server started"))
    items.append(_item("mcp", "MCP server", mcp[0], mcp[1], "/dashboard/mcp-server"))

    return items


async def _analyst(db):
    from app import deps
    items = []
    if not deps.analyst_enabled():
        items.append(_item("analyst", "Cloud Analyst", "off", "Off", "/dashboard/app-settings#cloud_analyst.enabled"))
    elif deps.analyst_missing():
        items.append(_item("analyst", "Cloud Analyst", "warn", "On, but needs " + ", ".join(deps.analyst_missing()),
                           "/dashboard/app-settings#cloud_analyst.llm.provider",
                           hint="Nobody sees the Cloud Analyst until it is set up."))
    else:
        items.append(_item("analyst", "Cloud Analyst", "ok", "Ready", "/dashboard/app-settings#cloud_analyst.enabled"))

    return items


async def _policy(db):
    from app import deps
    items = []
    try:
        found, repo = await deps.project_manager.get_org_policy_repo()
    except Exception:
        found, repo = False, None
    if not found or (repo is not None and not isinstance(repo, dict)):
        items.append(_item("policy", "Org Policy", "unknown", "Unknown", "/dashboard/manage-org-policy"))
    elif repo:
        name = str(repo.get("repo_url") or "").rstrip("/").split("/")[-1]
        items.append(_item("policy", "Org Policy", "ok", "Policy repository linked" + (f" · {name}" if name else ""),
                           "/dashboard/manage-org-policy"))
    else:
        items.append(_item("policy", "Org Policy", "off", "No policy repository linked", "/dashboard/manage-org-policy"))

    return items


async def _email(db):
    from app import deps
    items = []
    items.append(_item("email", "Email", "ok" if deps.email_service.enabled else "warn",
                       "Set up" if deps.email_service.enabled else
                       "Not set up: new users need a password typed in, and nobody gets notifications"))

    return items


async def _audit(db):
    from app import deps
    items = []
    try:
        delayed = await deps.audit_logger.pending_count()
    except Exception:
        delayed = None
    items.append(_item("audit", "Audit log delivery",
                       "unknown" if delayed is None else ("warn" if delayed else "ok"),
                       "Unknown" if delayed is None else (f"{delayed} events waiting to be written" if delayed else
                                                          "No delayed events"), "/dashboard/audit-log"))

    return items


async def _queue(db):
    items = []
    cutoff = (_now() - STUCK_QUEUED).isoformat()
    stuck = await db["requests"].count_documents({"state": "queued", "requested_on": {"$lt": cutoff}})
    items.append(_item("queue", "Run queue", "warn" if stuck else "ok",
                       f"{stuck} run{'s' if stuck != 1 else ''} queued for over 15 minutes" if stuck else "Nothing stuck",
                       SETTINGS_URL))

    return items


async def _pools(db):
    return warm_pools()


PLATFORM_CHECKS = (
    ("github", "GitHub App", "/dashboard/manage-github-app", _github),
    ("sso", "Single Sign-On", "/dashboard/manage-sso", _sso),
    ("mcp", "MCP server", "/dashboard/mcp-server", _mcp),
    ("analyst", "Cloud Analyst", "/dashboard/ai-governance", _analyst),
    ("policy", "Org Policy", "/dashboard/manage-org-policy", _policy),
    ("email", "Email", None, _email),
    ("audit", "Audit log delivery", "/dashboard/audit-log", _audit),
    ("queue", "Run queue", None, _queue),
    ("pools", "Warm runners", None, _pools),
)


def _ago(ts: float) -> str:
    s = max(0, int(_now().timestamp() - ts))
    return "just now" if s < 60 else (f"{s // 60} min ago" if s < 3600 else
                                      (f"{s // 3600} h ago" if s < 86400 else f"{s // 86400} d ago"))


WARM_HINT = "Runs wait for a new runner to start. Keeping 1–2 warm makes them start at once."
SETTINGS_URL = "/dashboard/app-settings"


def warm_pools() -> List[dict]:
    """Pre-warmed runners, as this server sees them."""
    from app import deps
    out = []
    for key, title, mgr, helm in (("pool_iac", "Warm IaC runners", deps.iac_pool_manager, "runnerPools.iac"),
                                  ("pool_discovery", "Warm discovery runners", deps.discovery_pool_manager,
                                   "runnerPools.discovery")):
        try:
            st = mgr.get_pool_status()
            target, ready = st.get("target_size", 0), (st.get("pool_pods") or {}).get("ready", 0)
        except Exception:
            out.append(_item(key, title, "unknown", "Unknown"))
            continue
        if not target:
            off = not (mgr._get_pool_config() or {}).get("enabled", False)
            out.append(_item(key, title, "warn", "Off" if off else "None kept warm", SETTINGS_URL, hint=WARM_HINT))
        else:
            state = "ok" if ready >= target else ("warn" if ready == 0 else "ok")
            out.append(_item(key, title, state, f"{ready} of {target} ready", SETTINGS_URL))
    try:
        sm = deps.session_manager
        target = sm._get_pool_size() if deps.query_pool_wanted() else 0
        ready = sum(1 for s in sm._pool.values() if getattr(s, "status", "") == "ready")
        if not deps.is_analyst_ready() and not deps.mcp_enabled():
            out.append(_item("pool_query", "Warm query sessions", "off", "Not needed (no Cloud Analyst or MCP)"))
        elif not target:
            out.append(_item("pool_query", "Warm query sessions", "warn", "None kept warm", SETTINGS_URL,
                             hint="The first Cloud Analyst or MCP question waits for a session to start."))
        else:
            out.append(_item("pool_query", "Warm query sessions", "ok" if ready else "warn", f"{ready} of {target} ready",
                             SETTINGS_URL))
    except Exception:
        pass
    return out
