"""
Server side of the list pages (projects first; accounts, workspaces, repositories and
credentials follow the same shape): search, quick-filter chips with counts, sorting and
paging, over only what the user may see.

Every list answers with the same envelope:
    {"items": [...], "total": N, "page": 1, "size": 50, "chips": {key: count}, "sort": key,
     "unavailable": [labels of figures that could not be worked out]}

"Needs attention" counts use the Dashboard's own rules (app/home.py), counted per project
without the Dashboard's per-source display limit, so a project's number here matches what
its project page lists.
"""

import asyncio
import logging
import re
from collections import Counter
from typing import Dict, List, Optional, Tuple

from app import home
from app.access import Access, project_filter

logger = logging.getLogger("uvicorn.error")

PAGE_SIZES = (25, 50, 100)
DEFAULT_SIZE = 50


def role_label(role: str) -> str:
    """project_cloud_account_viewer -> Cloud account viewer; org_admin -> Org admin."""
    words = role.replace("project_", "", 1) if role.startswith("project_") and role != "project_admin" else role
    words = words.replace("project_admin", "project admin").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def ranked_roles(roles: List[str]) -> List[str]:
    """Admins, then editors, then the rest."""
    return sorted(roles, key=lambda r: (0 if r.endswith("_admin") else 1 if r.endswith("_editor") else 2, r))


def user_roles(access: Access, project: str) -> List[str]:
    """The user's roles on a project, as labels, highest first: org roles (they apply to
    every project), then the project's own."""
    roles = ranked_roles(access.org_roles) + ranked_roles(access.member_roles.get(project, []))
    return [role_label(r) for r in dict.fromkeys(roles)]


def search_filter(q: str, fields: Tuple[str, ...]) -> Optional[dict]:
    """Case-insensitive match of q anywhere in any of `fields` (q is literal text, not a pattern)."""
    q = (q or "").strip()
    if not q:
        return None
    pattern = {"$regex": re.escape(q), "$options": "i"}
    return {"$or": [{f: pattern} for f in fields]}


PREVIEW = 10   # rows a project page section shows before "View all"


def preview(rows: List[dict], name: str) -> Tuple[List[dict], int]:
    """The first PREVIEW rows in the list page's default order (most to look at first,
    then by name) and the real total, for a project page section."""
    ordered = sorted(rows, key=lambda r: str(r.get(name) or "").lower())
    ordered.sort(key=lambda r: r.get("attention", 0), reverse=True)
    return ordered[:PREVIEW], len(rows)


# --------------------------------------------------------------------------- attention

async def attention_counts(db, access: Access) -> Tuple[Dict[str, int], List[str]]:
    """Per project, how many things need attention, by the Dashboard's rules: plans waiting
    for review, accounts with open alerts, benchmarks with violations or that couldn't run,
    targets whose latest run failed, accounts whose discovery failed or is stale, and the
    user's own blocked or overdue tasks. Returns (counts, labels of sources that failed)."""
    counts: Counter = Counter()
    unavailable: List[str] = []

    async def reviews():
        where = project_filter(access.projects("project_workspace_execute"))
        if where is None:
            return Counter()
        match = {**where, "request_type": home.TF, "state": "planned", "is_speculative": {"$ne": True}}
        rows = await db["requests"].aggregate([{"$match": match},
                                               {"$group": {"_id": "$project_name", "n": {"$sum": 1}}}]).to_list(None)
        return Counter({r["_id"]: r["n"] for r in rows})

    async def alerts():
        where = project_filter(access.projects())
        if where is None:
            return Counter()
        rows = await db["alerts"].aggregate([
            {"$match": {**where, "status": "open"}},
            {"$group": {"_id": {"p": "$project_name", "c": "$cloud_platform", "a": "$account_id"}}},
            {"$group": {"_id": "$_id.p", "n": {"$sum": 1}}},   # one item per account, as on the Dashboard
        ]).to_list(None)
        return Counter({r["_id"]: r["n"] for r in rows})

    async def failures():
        found: Counter = Counter()
        tf_where = project_filter(home._union(access.projects("project_workspace_get"),
                                              access.projects("project_workspace_execute")))
        if tf_where is not None:
            for row in await home._latest_finished(
                    db, {**tf_where, "request_type": home.TF, "is_speculative": {"$ne": True}},
                    {"p": "$project_name", "w": "$workspace_name"}, limit=None):
                found[row["_id"]["p"]] += 1
        cloud_where = project_filter(access.projects("project_cloud_account_get"))
        if cloud_where is not None:
            for row in await home._latest_finished(
                    db, {**cloud_where, "request_type": "query_run"},
                    {"p": "$project_name", "a": "$cloud_account", "t": "$run_type", "b": "$benchmark_id"}, limit=None):
                found[row["_id"]["p"]] += 1
        return found

    async def coverage():
        found: Counter = Counter()
        for r in await home.inventory_rows(db, access, None):
            if r["status"] in ("failed", "stale"):
                found[r["project"]] += 1
        return found

    async def compliance():
        from app import home_status
        by_project: Dict[str, list] = {}
        for r in await home_status.compliance_rows(db, access, None):
            by_project.setdefault(r["project"], []).append(r)
        # grouped as on the Dashboard: one item per benchmark with violations, one per
        # benchmark that couldn't run
        return Counter({p: len(home_status.compliance_attention(rows)) for p, rows in by_project.items()})

    async def tasks():
        where = project_filter(access.projects())
        if where is None:
            return Counter()
        today = home._now().date().isoformat()
        found: Counter = Counter()
        async for t in db["tasks"].find({**where, "assignedTo": access.username, "status": {"$in": home.OPEN_TASK_STATES}},
                                        {"_id": 0, "project_name": 1, "status": 1, "dueDate": 1}):
            due = str(t.get("dueDate") or "")[:10]
            if t.get("status") == "blocked" or (due and due < today):
                found[t.get("project_name")] += 1
        return found

    sources = {"Plan reviews": reviews, "Alerts": alerts, "Failed runs": failures, "Discovery coverage": coverage,
               "Compliance": compliance, "Tasks": tasks}

    async def guarded(label, make):
        try:
            return await make()
        except Exception as e:
            logger.warning("List attention source %s failed: %s", label, e, exc_info=True)
            unavailable.append(label)
            return Counter()

    for found in await asyncio.gather(*(guarded(label, make) for label, make in sources.items())):
        counts.update(found)
    return dict(counts), unavailable


# --------------------------------------------------------------------------- projects

PROJECT_SORTS = ("attention", "name", "accounts", "workspaces")
PROJECT_CHIPS = ("all", "attention", "member")


async def _counts(db, collection: str, names: List[str]) -> Dict[str, int]:
    rows = await db[collection].aggregate([{"$match": {"project_name": {"$in": names}}},
                                           {"$group": {"_id": "$project_name", "n": {"$sum": 1}}}]).to_list(None)
    return {r["_id"]: r["n"] for r in rows}


async def projects_page(db, access: Access, q: str = "", chip: str = "all", sort: str = "attention",
                        page: int = 1, size: int = DEFAULT_SIZE) -> dict:
    """One page of the user's projects (every project for organisation-wide users)."""
    chip = chip if chip in PROJECT_CHIPS else "all"
    sort = sort if sort in PROJECT_SORTS else "attention"
    size = size if size in PAGE_SIZES else DEFAULT_SIZE
    page = max(1, page)
    org_wide = access.projects() is None
    empty = {"items": [], "total": 0, "page": 1, "size": size, "sort": sort, "chip": chip,
             "chips": {"all": 0, "attention": 0, **({"member": 0} if org_wide else {})}, "unavailable": [],
             "can_create": access.can_org("org_project_create")}

    where = project_filter(access.projects())
    if where is None:
        return empty
    match = dict(where)
    found = search_filter(q, ("project_name", "description"))
    if found:
        match.update(found)
    rows = await db["projects"].find(match, {"_id": 0, "project_name": 1, "description": 1, "updated_at": 1}) \
        .to_list(None)
    if not rows:
        return {**empty, "q": q}
    names = [r["project_name"] for r in rows]

    (attention, unavailable), accounts, workspaces = await asyncio.gather(
        attention_counts(db, access), _counts(db, "cloud_accounts", names), _counts(db, "workspaces", names))

    chips = {"all": len(rows), "attention": sum(1 for n in names if attention.get(n)),
             **({"member": sum(1 for n in names if n in access.member_roles)} if org_wide else {})}
    if chip == "attention":
        rows = [r for r in rows if attention.get(r["project_name"])]
    elif chip == "member" and org_wide:
        rows = [r for r in rows if r["project_name"] in access.member_roles]

    name_key = lambda r: r["project_name"].lower()  # noqa: E731
    if sort == "name":
        rows.sort(key=name_key)
    elif sort in ("accounts", "workspaces"):
        counts = accounts if sort == "accounts" else workspaces
        rows.sort(key=name_key)
        rows.sort(key=lambda r: counts.get(r["project_name"], 0), reverse=True)
    else:  # most to look at first, then by name
        rows.sort(key=name_key)
        rows.sort(key=lambda r: attention.get(r["project_name"], 0), reverse=True)

    total = len(rows)
    pages = max(1, -(-total // size))
    page = min(page, pages)
    shown = rows[(page - 1) * size: page * size]

    can_delete = access.can_org("org_project_delete")
    items = []
    for r in shown:
        p = r["project_name"]
        sees_accounts = access.can(p, "project_cloud_account_get")
        sees_workspaces = access.can(p, "project_workspace_get") or access.can(p, "project_workspace_execute")
        items.append({
            "project": p,
            "description": r.get("description") or "",
            "url": home._p(p),
            "attention": attention.get(p, 0),
            # left out (not 0) where the user can't see that part of the project
            "accounts": accounts.get(p, 0) if sees_accounts else None,
            "workspaces": workspaces.get(p, 0) if sees_workspaces else None,
            "roles": user_roles(access, p),
            "member": p in access.member_roles,
            "can": {"edit": access.can(p, "project_edit"), "delete": can_delete},
        })
    return {"items": items, "total": total, "page": page, "size": size, "pages": pages, "sort": sort, "chip": chip,
            "q": q, "chips": chips, "unavailable": unavailable,
            # for the empty list: someone who is in no project and can't create one needs to be added
            "can_create": access.can_org("org_project_create")}


# --------------------------------------------------------------------------- cloud accounts

ACCOUNT_SORTS = ("attention", "name", "cloud")
ACCOUNT_CLOUDS = ("aws", "azure", "gcp")
ACCOUNT_CHIPS = ("all", "attention") + ACCOUNT_CLOUDS


def account_needs_attention(row: dict) -> int:
    """How bad an account row is, by the Dashboard's rules (0 = nothing to look at):
    2 for a failure (discovery failed, violations, a benchmark that couldn't run, broken
    alert forwarding), 1 for something out of date or open alerts."""
    inv = (row.get("inventory") or {}).get("status")
    cmp = (row.get("compliance") or {}).get("status")
    alerts = row.get("alerts") or {}
    if inv == "failed" or cmp in ("violations", "couldnt_run") or alerts.get("status") == "broken":
        return 2
    if inv == "stale" or alerts.get("open"):
        return 1
    return 0


async def account_rows(db, access: Access, project: str) -> List[dict]:
    """Every cloud account in a project, with its inventory, compliance, alerts and
    schedules status for users who may see cloud accounts (just the account otherwise).
    Shared by the project page and the cloud accounts list, so both say the same."""
    from app import home_status
    p = project
    accounts = await db["cloud_accounts"].find({"project_name": p}, {
        "_id": 0, "account_id": 1, "cloud_platform": 1, "coverage_exclusions": 1}).sort("account_id", 1).to_list(None)

    def url(a):
        return f"{home._p(p)}/cloud_accounts/{a.get('cloud_platform')}/{a['account_id']}"

    if not access.can(p, "project_cloud_account_get"):
        return [{"account": a["account_id"], "cloud_platform": a.get("cloud_platform"), "url": url(a)} for a in accounts]
    inv, cmp, mon = await asyncio.gather(home.inventory_rows(db, access, p), home_status.compliance_rows(db, access, p),
                                         home_status.monitoring_rows(db, access, p))

    def by(rows):
        return {r["account"]: r for r in rows}
    inv, cmp, mon = by(inv), by(cmp), by(mon)
    open_alerts = {r["_id"]: r["n"] for r in await db["alerts"].aggregate([
        {"$match": {"project_name": p, "status": "open"}}, {"$group": {"_id": "$account_id", "n": {"$sum": 1}}}]).to_list(None)}
    schedules: Dict[str, int] = {}
    async for s in db["schedules"].find({"project_name": p, "status": "enabled"}, {"_id": 0, "payload.cloud_account": 1}):
        a = (s.get("payload") or {}).get("cloud_account")
        schedules[a] = schedules.get(a, 0) + 1
    out = []
    for a in accounts:
        row = {
            "account": a["account_id"], "cloud_platform": a.get("cloud_platform"), "url": url(a),
            "inventory": {k: (inv.get(a["account_id"]) or {}).get(k) for k in ("status", "last_good")},
            "compliance": {k: (cmp.get(a["account_id"]) or {}).get(k) for k in ("status", "newest", "violations")},
            "alerts": {"status": (mon.get(a["account_id"]) or {}).get("status"), "open": open_alerts.get(a["account_id"], 0)},
            "schedules": schedules.get(a["account_id"], 0),
            "exclusions": a.get("coverage_exclusions") or {},
        }
        row["attention"] = account_needs_attention(row)
        out.append(row)
    return out


async def accounts_page(db, access: Access, project: str, q: str = "", chip: str = "all", sort: str = "attention",
                        page: int = 1, size: int = DEFAULT_SIZE) -> dict:
    """One page of a project's cloud accounts. The caller has checked project_get."""
    chip = chip if chip in ACCOUNT_CHIPS else "all"
    sort = sort if sort in ACCOUNT_SORTS else "attention"
    size = size if size in PAGE_SIZES else DEFAULT_SIZE
    page = max(1, page)
    detailed = access.can(project, "project_cloud_account_get")
    rows = await account_rows(db, access, project)
    needle = (q or "").strip().lower()
    if needle:
        rows = [r for r in rows if needle in r["account"].lower() or needle in (r.get("cloud_platform") or "").lower()]

    clouds = Counter((r.get("cloud_platform") or "").lower() for r in rows)
    chips = {"all": len(rows), **({"attention": sum(1 for r in rows if r.get("attention"))} if detailed else {}),
             **{c: clouds.get(c, 0) for c in ACCOUNT_CLOUDS}}
    if chip == "attention" and detailed:
        rows = [r for r in rows if r.get("attention")]
    elif chip in ACCOUNT_CLOUDS:
        rows = [r for r in rows if (r.get("cloud_platform") or "").lower() == chip]

    name_key = lambda r: r["account"].lower()  # noqa: E731
    rows.sort(key=name_key)
    if sort == "cloud":
        rows.sort(key=lambda r: (r.get("cloud_platform") or "").lower())
    elif sort == "attention" and detailed:
        rows.sort(key=lambda r: r.get("attention", 0), reverse=True)

    total = len(rows)
    pages = max(1, -(-total // size))
    page = min(page, pages)
    can = {"add": access.can(project, "project_cloud_account_create"), "edit": access.can(project, "project_cloud_account_edit"),
           "delete": access.can(project, "project_cloud_account_delete")}
    return {"items": rows[(page - 1) * size: page * size], "total": total, "page": page, "size": size, "pages": pages,
            "sort": sort, "chip": chip, "q": q, "chips": chips, "unavailable": [], "detailed": detailed, "can": can}


# --------------------------------------------------------------------------- workspaces

WORKSPACE_SORTS = ("attention", "name", "activity")
WORKSPACE_CHIPS = ("all", "attention")


def sees_runs(access: Access, project: str) -> bool:
    return access.can(project, "project_workspace_get") or access.can(project, "project_workspace_execute")


async def workspace_rows(db, access: Access, project: str) -> List[dict]:
    """Every workspace in a project: its repository, cloud account and engine version, and,
    for users who may see its runs, its latest run and whether a plan waits for review.
    Shared by the project page and the workspaces list, so both say the same."""
    from app import home_status
    p = project
    workspaces = await db["workspaces"].find({"project_name": p}, {
        "_id": 0, "name": 1, "description": 1, "github_repo_name": 1, "cloud_account": 1, "cloud_platform": 1,
        "terraform_version": 1}).sort("name", 1).to_list(None)
    runs, planned = {}, set()
    if sees_runs(access, p):
        runs = {r["workspace"]: r for r in await home_status.workspace_rows(db, access, p)}
        planned = {r["workspace_name"] async for r in db["requests"].find(
            {"project_name": p, "request_type": home.TF, "state": "planned", "is_speculative": {"$ne": True}},
            {"_id": 0, "workspace_name": 1})}
    out = []
    for w in workspaces:
        last = ({"status": runs[w["name"]]["status"], "at": runs[w["name"]]["last_run"], "waiting": w["name"] in planned}
                if w["name"] in runs else None)
        out.append({
            "workspace": w["name"], "description": w.get("description") or "",
            "url": f"{home._p(p)}/workspaces/{w['name']}",
            "repository": w.get("github_repo_name") or "",
            "account": w.get("cloud_account") if isinstance(w.get("cloud_account"), str) else "",
            "version": w.get("terraform_version") or "",
            "last_run": last,
            # 2: latest run failed; 1: a plan waits for review
            "attention": (2 if last and last["status"] == "failing" else 1 if last and last["waiting"] else 0),
        })
    return out


async def workspaces_page(db, access: Access, project: str, q: str = "", chip: str = "all", sort: str = "attention",
                          page: int = 1, size: int = DEFAULT_SIZE) -> dict:
    """One page of a project's workspaces. The caller has checked project_get."""
    from app.search import engine_label
    chip = chip if chip in WORKSPACE_CHIPS else "all"
    sort = sort if sort in WORKSPACE_SORTS else "attention"
    size = size if size in PAGE_SIZES else DEFAULT_SIZE
    page = max(1, page)
    runs = sees_runs(access, project)
    rows = await workspace_rows(db, access, project)
    needle = (q or "").strip().lower()
    if needle:
        rows = [r for r in rows if any(needle in (r.get(k) or "").lower()
                                       for k in ("workspace", "description", "repository", "account"))]
    chips = {"all": len(rows), **({"attention": sum(1 for r in rows if r["attention"])} if runs else {})}
    if chip == "attention" and runs:
        rows = [r for r in rows if r["attention"]]
    rows.sort(key=lambda r: r["workspace"].lower())
    if sort == "activity" and runs:
        rows.sort(key=lambda r: str((r.get("last_run") or {}).get("at") or ""), reverse=True)
    elif sort == "attention" and runs:
        rows.sort(key=lambda r: r["attention"], reverse=True)
    total = len(rows)
    pages = max(1, -(-total // size))
    page = min(page, pages)
    can = {"add": access.can(project, "project_workspace_create"), "edit": access.can(project, "project_workspace_edit"),
           "delete": access.can(project, "project_workspace_delete")}
    return {"items": rows[(page - 1) * size: page * size], "total": total, "page": page, "size": size, "pages": pages,
            "sort": sort, "chip": chip, "q": q, "chips": chips, "unavailable": [], "runs_visible": runs,
            "engine": engine_label(), "can": can}


# --------------------------------------------------------------------------- repositories

REPO_SORTS = ("used", "name")
REPO_CHIPS = ("all", "unused")


def repo_name_from_url(url: str) -> str:
    """The stored name of a repository a run names by URL: https://github.com/acme/infra.git
    -> acme~infra (the same rule a custom query or benchmark run uses, app/routes/discovery.py)."""
    try:
        parts = (url or "").rstrip("/").rsplit("/", 2)
        return f"{parts[-2]}~{parts[-1]}".replace(".git", "") if len(parts) >= 2 else ""
    except Exception:
        return ""


def _safe_url(url: str) -> str:
    """A repository URL without any credentials written into it (https://user:token@host/...)."""
    from urllib.parse import urlsplit, urlunsplit
    try:
        parts = urlsplit(url or "")
        if parts.username or parts.password:
            parts = parts._replace(netloc=parts.hostname + (f":{parts.port}" if parts.port else ""))
        return urlunsplit(parts)
    except Exception:
        return ""


async def repo_rows(db, project: str) -> List[dict]:
    """Every repository linked to a project, with what uses it: workspaces (all their plans
    and applies, manual, scheduled or on a push) and schedules of cloud account custom
    queries and benchmarks, which name the repository by URL. Never the token.
    Shared by the project page and the repositories list."""
    used: Counter = Counter()
    async for w in db["workspaces"].find({"project_name": project}, {"_id": 0, "github_repo_name": 1}):
        if w.get("github_repo_name"):
            used[w["github_repo_name"]] += 1
    scheduled: Counter = Counter()
    async for sch in db["schedules"].find({"project_name": project, "payload.git_repo": {"$nin": [None, ""]}},
                                          {"_id": 0, "payload.git_repo": 1}):
        name = repo_name_from_url((sch.get("payload") or {}).get("git_repo"))
        if name:
            scheduled[name] += 1
    rows = await db["github_repos"].find({"project_name": project}, {"_id": 0, "repo_name": 1, "repo_url": 1, "branch": 1})         .sort("repo_name", 1).to_list(None)
    return [{"repository": r["repo_name"], "url": _safe_url(r.get("repo_url")), "branch": r.get("branch") or "",
             "used_by": used.get(r["repo_name"], 0), "schedules": scheduled.get(r["repo_name"], 0),
             "workspaces_url": f"{home._p(project)}/workspaces?q={r['repo_name']}"}
            for r in rows if r.get("repo_name")]


def repos_in_order(rows: List[dict], sort: str = "used") -> List[dict]:
    """No "last used" is recorded for a repository: the most used first, then by name."""
    rows = sorted(rows, key=lambda r: r["repository"].lower())
    if sort == "used":
        rows.sort(key=lambda r: r["used_by"] + r.get("schedules", 0), reverse=True)
    return rows


async def repos_page(db, access: Access, project: str, q: str = "", chip: str = "all", sort: str = "used",
                     page: int = 1, size: int = DEFAULT_SIZE) -> dict:
    """One page of a project's repositories. The caller has checked project_get."""
    chip = chip if chip in REPO_CHIPS else "all"
    sort = sort if sort in REPO_SORTS else "used"
    size = size if size in PAGE_SIZES else DEFAULT_SIZE
    page = max(1, page)
    rows = await repo_rows(db, project)
    needle = (q or "").strip().lower()
    if needle:
        rows = [r for r in rows if any(needle in (r.get(k) or "").lower() for k in ("repository", "url", "branch"))]
    # unused: nothing refers to it, neither a workspace nor a schedule
    chips = {"all": len(rows), "unused": sum(1 for r in rows if not r["used_by"] and not r["schedules"])}
    if chip == "unused":
        rows = [r for r in rows if not r["used_by"] and not r["schedules"]]
    rows = repos_in_order(rows, sort)
    total = len(rows)
    pages = max(1, -(-total // size))
    page = min(page, pages)
    can = {"add": access.can(project, "project_git_repo_add"), "edit": access.can(project, "project_git_repo_edit"),
           "delete": access.can(project, "project_git_repo_delete")}
    return {"items": rows[(page - 1) * size: page * size], "total": total, "page": page, "size": size, "pages": pages,
            "sort": sort, "chip": chip, "q": q, "chips": chips, "unavailable": [], "can": can}


# --------------------------------------------------------------------------- credentials

CREDENTIAL_KINDS = {  # auth_secrets.type (or credential_type) -> (cloud, what it is)
    "external_certificate_authority": ("AWS", "External certificate authority"),
    "key_pair": ("AWS", "Access key pair"),
    "azure_service_principal": ("Azure", "Service principal"),
    "gcp_service_account": ("GCP", "Service account"),
}
CREDENTIAL_SORTS = ("name", "used")
CREDENTIAL_CHIPS = ("all", "unused", "aws", "azure", "gcp")


async def credential_rows(db, project: str) -> List[dict]:
    """Every credential in a project: its name, cloud and kind, and the cloud accounts that
    use it. Only those fields are read, never a secret value. The caller has checked
    project_credential_get. Shared by the project page and the credentials list."""
    users: Dict[str, List[str]] = {}
    async for a in db["cloud_accounts"].find({"project_name": project, "credential_reference": {"$nin": [None, ""]}},
                                             {"_id": 0, "account_id": 1, "credential_reference": 1}):
        users.setdefault(a["credential_reference"], []).append(a["account_id"])
    out = []
    async for c in db["credentials"].find({"project_name": project},
                                          {"_id": 0, "credential_name": 1, "credential_type": 1, "auth_secrets.type": 1}):
        if not c.get("credential_name"):
            continue
        kind = (c.get("auth_secrets") or {}).get("type") or c.get("credential_type") or ""
        cloud, label = CREDENTIAL_KINDS.get(kind, ((c.get("credential_type") or "Other").upper(), kind or "Unknown"))
        out.append({"credential": c["credential_name"], "cloud": cloud, "kind": label,
                    "used_by": sorted(users.get(c["credential_name"], []))})
    out.sort(key=lambda r: r["credential"].lower())
    return out


async def credentials_page(db, access: Access, project: str, q: str = "", chip: str = "all", sort: str = "name",
                           page: int = 1, size: int = DEFAULT_SIZE) -> dict:
    """One page of a project's credentials. The caller has checked project_credential_get."""
    chip = chip if chip in CREDENTIAL_CHIPS else "all"
    sort = sort if sort in CREDENTIAL_SORTS else "name"
    size = size if size in PAGE_SIZES else DEFAULT_SIZE
    page = max(1, page)
    rows = await credential_rows(db, project)
    needle = (q or "").strip().lower()
    if needle:
        rows = [r for r in rows if needle in r["credential"].lower() or needle in r["cloud"].lower()
                or needle in r["kind"].lower() or any(needle in a.lower() for a in r["used_by"])]
    clouds = Counter(r["cloud"].lower() for r in rows)
    chips = {"all": len(rows), "unused": sum(1 for r in rows if not r["used_by"]),
             **{c: clouds.get(c, 0) for c in ("aws", "azure", "gcp")}}
    if chip == "unused":
        rows = [r for r in rows if not r["used_by"]]
    elif chip in ("aws", "azure", "gcp"):
        rows = [r for r in rows if r["cloud"].lower() == chip]
    if sort == "used":
        rows.sort(key=lambda r: len(r["used_by"]), reverse=True)
    total = len(rows)
    pages = max(1, -(-total // size))
    page = min(page, pages)
    can = {"add": access.can(project, "project_credential_create"), "edit": access.can(project, "project_credential_edit"),
           "delete": access.can(project, "project_credential_delete")}
    return {"items": rows[(page - 1) * size: page * size], "total": total, "page": page, "size": size, "pages": pages,
            "sort": sort, "chip": chip, "q": q, "chips": chips, "unavailable": [], "can": can}
