"""
Recently opened projects, workspaces, cloud accounts and runs, per user.

RecentPages (ASGI middleware) notes a dashboard page the user opened successfully.
Only references are stored (project, workspace name, account id, run id), never
page content. Reading them back checks each one again against the user's current
permissions and drops what is gone, so a revoked project never shows up here.
Stored with the user's Home preferences in the user_home collection.
"""

import asyncio
import logging
import re
from datetime import datetime, timezone
from typing import List, Optional

logger = logging.getLogger("uvicorn.error")

KEEP = 20
COLLECTION = "user_home"

_PATTERNS = [
    ("run", re.compile(r"^/dashboard/projects/([^/]+)/workspaces/([^/]+)/logs/([^/]+)$")),
    ("run", re.compile(r"^/dashboard/projects/([^/]+)/cloud_accounts/([^/]+)/([^/]+)/logs/([^/]+)$")),
    ("workspace", re.compile(r"^/dashboard/projects/([^/]+)/workspaces/([^/]+)$")),
    ("account", re.compile(r"^/dashboard/projects/([^/]+)/cloud_accounts/([^/]+)/([^/]+)$")),
    ("project", re.compile(r"^/dashboard/projects/([^/]+)$")),
]
_RESERVED = {"create", "edit"}


def reference(path: str) -> Optional[dict]:
    """The thing a dashboard page shows, from its path."""
    path = path.rstrip("/")
    for kind, pattern in _PATTERNS:
        m = pattern.match(path)
        if not m:
            continue
        parts = m.groups()
        if any(p in _RESERVED for p in parts):
            return None
        if kind == "project":
            return {"kind": kind, "project": parts[0]}
        if kind == "workspace":
            return {"kind": kind, "project": parts[0], "workspace": parts[1]}
        if kind == "account":
            return {"kind": kind, "project": parts[0], "cloud_platform": parts[1], "account": parts[2]}
        if len(parts) == 3:
            return {"kind": kind, "project": parts[0], "workspace": parts[1], "run": parts[2]}
        return {"kind": kind, "project": parts[0], "cloud_platform": parts[1], "account": parts[2], "run": parts[3]}
    return None


def _key(ref: dict) -> str:
    return "|".join(str(ref.get(k) or "") for k in ("kind", "project", "workspace", "cloud_platform", "account", "run"))


async def note(db, username: str, ref: dict) -> None:
    item = {**ref, "key": _key(ref), "at": datetime.now(timezone.utc).isoformat()}
    coll = db[COLLECTION]
    await coll.update_one({"username": username}, {"$pull": {"recent": {"key": item["key"]}}}, upsert=True)
    await coll.update_one({"username": username},
                          {"$push": {"recent": {"$each": [item], "$position": 0, "$slice": KEEP}}})


class RecentPages:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or scope.get("method") != "GET":
            return await self.app(scope, receive, send)
        ref = reference(scope.get("path") or "")
        if ref is None:
            return await self.app(scope, receive, send)
        status = {}

        async def watch(message):
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status")
            await send(message)

        await self.app(scope, receive, watch)
        username = (scope.get("state") or {}).get("audit_user")  # set when the user signed in
        if status.get("code") == 200 and username:
            from app.deps import db_manager
            asyncio.ensure_future(_note_quietly(db_manager.db, username, ref))


async def _note_quietly(db, username, ref):
    try:
        await note(db, username, ref)
    except Exception as e:
        logger.debug("Could not note a recent page for %s: %s", username, e)


# --------------------------------------------------------------------------- reading

def _visible(access, ref: dict) -> bool:
    project = ref.get("project")
    if ref["kind"] == "run":
        return access.can(project, "project_workspace_execute")  # run pages read the run with it
    if ref["kind"] == "account":
        return access.can(project, "project_cloud_account_get")
    return access.can(project)


async def read(db, access, scope: Optional[str] = None, limit: int = 6) -> List[dict]:
    doc = await db[COLLECTION].find_one({"username": access.username}, {"_id": 0, "recent": 1}) or {}
    refs = [r for r in doc.get("recent") or [] if (not scope or r.get("project") == scope) and _visible(access, r)]
    if not refs:
        return []
    # drop what no longer exists
    projects = {p["project_name"] for p in await db["projects"].find(
        {"project_name": {"$in": sorted({r["project"] for r in refs})}}, {"project_name": 1}).to_list(None)}
    workspaces = {(w["project_name"], w["name"]) for w in await db["workspaces"].find(
        {"$or": [{"project_name": r["project"], "name": r["workspace"]} for r in refs if r.get("workspace")]
         or [{"_id": None}]}, {"project_name": 1, "name": 1}).to_list(None)}
    accounts = {(a["project_name"], a["account_id"]) for a in await db["cloud_accounts"].find(
        {"$or": [{"project_name": r["project"], "account_id": r["account"]} for r in refs if r.get("account")]
         or [{"_id": None}]}, {"project_name": 1, "account_id": 1}).to_list(None)}
    run_ids = [r["run"] for r in refs if r.get("run")]
    runs = {r["request_id"]: r for r in await db["requests"].find(
        {"request_id": {"$in": run_ids}}, {"_id": 0, "request_id": 1, "project_name": 1, "state": 1,
                                           "request_type": 1, "phases": 1, "run_type": 1}).to_list(None)} if run_ids else {}
    out = []
    for ref in refs:
        p = ref["project"]
        if p not in projects:
            continue
        if ref.get("workspace") and ref["kind"] in ("workspace", "run") and (p, ref["workspace"]) not in workspaces:
            continue
        if ref.get("account") and (p, ref["account"]) not in accounts:
            continue
        if ref["kind"] == "run":
            run = runs.get(ref["run"])
            if not run or run.get("project_name") != p:
                continue
            ref = {**ref, "state": run.get("state"), "request_type": run.get("request_type"),
                   "phases": run.get("phases"), "run_type": run.get("run_type")}
        out.append(_present(ref))
        if len(out) >= limit:
            break
    return out


def _present(ref: dict) -> dict:
    from app.run_types import run_type_name
    p = ref["project"]
    base = f"/dashboard/projects/{p}"
    kind = ref["kind"]
    if kind == "project":
        return {"kind": kind, "title": p, "subtitle": "Project", "url": base, "at": ref.get("at")}
    if kind == "workspace":
        return {"kind": kind, "title": ref["workspace"], "subtitle": f"Workspace · {p}",
                "url": f"{base}/workspaces/{ref['workspace']}", "at": ref.get("at")}
    if kind == "account":
        return {"kind": kind, "title": ref["account"], "subtitle": f"{ref['cloud_platform'].upper()} account · {p}",
                "url": f"{base}/cloud_accounts/{ref['cloud_platform']}/{ref['account']}", "at": ref.get("at"),
                "cloud_platform": ref["cloud_platform"]}
    target = ref.get("workspace") or ref.get("account")
    url = (f"{base}/workspaces/{ref['workspace']}/logs/{ref['run']}" if ref.get("workspace")
           else f"{base}/cloud_accounts/{ref['cloud_platform']}/{ref['account']}/logs/{ref['run']}")
    from app.home import STATE_NAMES
    name = run_type_name(ref.get("request_type") or "", ref.get("phases"), ref.get("run_type") or "")
    return {"kind": "run", "title": f"{name} run {ref['run'][:8]}", "subtitle": f"{STATE_NAMES.get(ref.get('state') or '', ref.get('state') or '')} · {target} · {p}",
            "url": url, "at": ref.get("at"), "state": ref.get("state")}
