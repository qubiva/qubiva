"""
Home and global search API.

GET  /api/v1/home               what needs attention, coverage, recent work (app/home.py)
GET  /api/v1/home/scopes        projects to narrow Home to, matching q
PUT  /api/v1/home/prefs         the user's Home scope, and hiding Getting started
GET  /api/v1/search             global search (app/search.py)
GET  /api/v1/search/pick        step two of a `>` command: what it is for
"""

import asyncio
import logging
import re
from typing import List, Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app import home as home_data
from app import recent
from app.access import Access
from app.auditing import not_audited
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions
from app.deps import db_manager
from app.search import Searcher

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

PREFS = recent.COLLECTION


async def _prefs(username: str) -> dict:
    return await db_manager.db[PREFS].find_one({"username": username}, {"_id": 0, "recent": 0}) or {}


def _scope(access: Access, requested: Optional[str], saved: Optional[str]) -> Optional[str]:
    """The project Home is narrowed to: the one asked for, else the saved one, else the
    user's only project. Never one the user can no longer see."""
    for candidate in (requested, saved):
        if candidate and access.can(candidate):
            return candidate
    only = access.projects()
    return only[0] if only and len(only) == 1 else None


@router.get("/api/v1/home")
async def get_home(user: dict = Depends(authenticate_http_user),
                   scope: Optional[str] = Query(None, max_length=200),
                   all: bool = Query(False, description="ignore the saved scope")):
    access = await Access.load(user)
    prefs = await _prefs(access.username)
    effective = _scope(access, scope, None if all else prefs.get("scope"))
    accessible = access.projects()
    data = await home_data.build(db_manager.db, access, effective, prefs)
    try:
        data["sections"]["recent"] = {"status": "ok", "items": await recent.read(db_manager.db, access, effective)}
    except Exception as e:
        logger.warning("Home recent items failed: %s", e)
        data["sections"]["recent"] = {"status": "error"}
    data["scope"] = {
        "project": effective,
        "only_project": bool(accessible and len(accessible) == 1),
        "has_projects": accessible is None or bool(accessible),
    }
    data["user"] = access.username
    return data


@router.get("/api/v1/home/scopes")
async def home_scopes(user: dict = Depends(authenticate_http_user), q: str = Query("", max_length=200),
                      limit: int = Query(10, ge=1, le=25)):
    """At most `limit` projects the user may see: matching q, or when q is empty the ones
    they opened recently and then the latest changed. `more` says how many others there
    are, so the page can say to type. The full list is never sent."""
    access = await Access.load(user)
    allowed = access.projects()
    visible = {} if allowed is None else {"project_name": {"$in": allowed}}
    projects = db_manager.db["projects"]
    term = q.strip()
    if term:
        where = {"$and": [visible, {"project_name": {"$regex": re.escape(term), "$options": "i"}}]}
        rows = await projects.find(where, {"_id": 0, "project_name": 1}).sort("project_name", 1)             .limit(limit + 1).to_list(None)
        names = [r["project_name"] for r in rows]
        return {"projects": names[:limit], "more": max(0, len(names) - limit), "more_exact": False}
    names = []
    for r in await recent.read(db_manager.db, access, limit=25):
        name = r["url"].split("/")[3] if r["url"].startswith("/dashboard/projects/") else None
        if name and name not in names:
            names.append(name)
    names = names[:limit]
    if len(names) < limit:
        rows = await projects.find({"$and": [visible, {"project_name": {"$nin": names}}]}, {"_id": 0, "project_name": 1})             .sort("updated_at", -1).limit(limit - len(names)).to_list(None)
        names += [r["project_name"] for r in rows]
    total = len(allowed) if allowed is not None else await projects.count_documents({})
    return {"projects": names, "more": max(0, total - len(names)), "more_exact": True}


class HomePrefs(BaseModel):
    scope: Optional[str] = None       # "" clears it (All accessible)
    checklist_collapsed: Optional[bool] = None


@router.put("/api/v1/home/prefs")
@not_audited("the user's own Home view settings (scope, hiding Getting started)")
async def put_home_prefs(body: HomePrefs, user: dict = Depends(authenticate_http_user)):
    access = await Access.load(user)
    update = {}
    if body.scope is not None:
        if body.scope and not access.can(body.scope):
            return {"status": "ignored"}
        update["scope"] = body.scope or None
    if body.checklist_collapsed is not None:
        update["checklist_collapsed"] = body.checklist_collapsed
    if update:
        await db_manager.db[PREFS].update_one({"username": access.username}, {"$set": update}, upsert=True)
    return {"status": "success"}


@router.get("/api/v1/search")
async def search(request: Request, user: dict = Depends(authenticate_http_user),
                 q: str = Query("", max_length=200), ctx: Optional[str] = Query(None, max_length=200),
                 limit: int = Query(8, ge=1, le=50)):
    """Search what the user may open. `ctx` is the project of the page they are on."""
    access = await Access.load(user)
    try:
        refs = await recent.read(db_manager.db, access, limit=10)
    except Exception:
        refs = []
    searcher = Searcher(db_manager.db, access, request.app, ctx, refs)
    if not q.strip():
        return {"mode": "recent", "results": [
            {"type": r["kind"], "title": r["title"], "subtitle": r["subtitle"], "url": r["url"],
             "icon": _RECENT_ICONS.get(r["kind"], "fas fa-history")} for r in refs[:6]],
            "commands": searcher.commands("")[:4]}
    return await searcher.search(q, limit)


_RECENT_ICONS = {"project": "fas fa-project-diagram", "workspace": "fas fa-cube", "account": "fas fa-cloud",
                 "run": "fas fa-play-circle"}


@router.get("/api/v1/search/pick")
async def search_pick(request: Request, user: dict = Depends(authenticate_http_user),
                      command: str = Query(..., max_length=50), q: str = Query("", max_length=200)):
    access = await Access.load(user)
    return await Searcher(db_manager.db, access, request.app).pick(command, q)


@router.get("/api/v1/home/list")
async def home_list(user: dict = Depends(authenticate_http_user),
                    tile: str = Query(..., max_length=30), state: str = Query(..., max_length=30),
                    q: str = Query("", max_length=200), benchmark: Optional[str] = Query(None, max_length=200),
                    scope: Optional[str] = Query(None, max_length=200),
                    limit: int = Query(25, ge=1, le=100)):
    """The accounts or workspaces behind a number on a Home tile, among those the user
    may see (the same permissions as the tile)."""
    from app import home_status
    access = await Access.load(user)
    effective = scope if scope and access.can(scope) else None
    return await home_status.list_rows(db_manager.db, access, effective, tile, state, q, benchmark, limit)


# --------------------------------------------------------------------------- project page

def _role_name(role: str) -> str:
    """project_cloud_account_viewer -> Cloud account viewer; org_admin -> Org admin."""
    words = role.replace("project_", "", 1) if role.startswith("project_") and role != "project_admin" else role
    words = words.replace("project_admin", "project admin").replace("_", " ").strip()
    return words[:1].upper() + words[1:]


CREDENTIAL_CLOUDS = {"external_certificate_authority": "AWS", "key_pair": "AWS", "azure_service_principal": "Azure",
                     "gcp_service_account": "GCP"}


@router.get("/api/v1/projects/{project_name}/overview")
@permissions(["project_get"])
async def project_overview(project_name: str, user: dict = Depends(authenticate_http_user),
                           user_permissions: List[str] = Depends(lambda: [])):
    """The project page: the project, your roles, what you may do, and its cloud accounts,
    workspaces, repositories and credentials, each with its status. What the user may not
    see is left out (a section missing means no permission)."""
    from app import home as home_data, home_status
    access = await Access.load(user)
    db = db_manager.db
    p = project_name
    project = await db["projects"].find_one({"project_name": p}, {"_id": 0, "description": 1, "members": 1}) or {}

    # org roles first (they apply to every project), then this project's; admins, then editors, first in each
    def ranked(rs):
        return sorted(rs, key=lambda r: (0 if r.endswith("_admin") else 1 if r.endswith("_editor") else 2, r))

    roles = ranked(access.org_roles) + ranked(access.member_roles.get(p, []))
    can = {k: access.can(p, perm) for k, perm in {
        "edit_project": "project_edit", "add_account": "project_cloud_account_create",
        "edit_account": "project_cloud_account_edit", "create_workspace": "project_workspace_create",
        "link_repo": "project_git_repo_add", "add_credential": "project_credential_create"}.items()}
    out: dict = {"project": p, "description": project.get("description") or "",
                 "members": len(project.get("members") or []),
                 "roles": [_role_name(r) for r in dict.fromkeys(roles)], "can": can}

    # cloud accounts: everyone in the project sees the list; statuses need account read
    accounts = await db["cloud_accounts"].find({"project_name": p}, {
        "_id": 0, "account_id": 1, "cloud_platform": 1, "coverage_exclusions": 1}).sort("account_id", 1).to_list(500)
    if access.can(p, "project_cloud_account_get"):
        inv, cmp, mon = await asyncio.gather(home_data.inventory_rows(db, access, p), home_status.compliance_rows(db, access, p),
                                             home_status.monitoring_rows(db, access, p))
        by = lambda rows: {r["account"]: r for r in rows}  # noqa: E731
        inv, cmp, mon = by(inv), by(cmp), by(mon)
        open_alerts = {r["_id"]: r["n"] for r in await db["alerts"].aggregate([
            {"$match": {"project_name": p, "status": "open"}}, {"$group": {"_id": "$account_id", "n": {"$sum": 1}}}]).to_list(None)}
        schedules = {}
        async for s in db["schedules"].find({"project_name": p, "status": "enabled"}, {"_id": 0, "payload.cloud_account": 1}):
            a = (s.get("payload") or {}).get("cloud_account")
            schedules[a] = schedules.get(a, 0) + 1
        out["accounts"] = [{
            "account": a["account_id"], "cloud_platform": a.get("cloud_platform"),
            "url": f"/dashboard/projects/{p}/cloud_accounts/{a.get('cloud_platform')}/{a['account_id']}",
            "inventory": {k: (inv.get(a["account_id"]) or {}).get(k) for k in ("status", "last_good")},
            "compliance": {k: (cmp.get(a["account_id"]) or {}).get(k) for k in ("status", "newest", "violations")},
            "alerts": {"status": (mon.get(a["account_id"]) or {}).get("status"), "open": open_alerts.get(a["account_id"], 0)},
            "schedules": schedules.get(a["account_id"], 0),
            "exclusions": a.get("coverage_exclusions") or {},
        } for a in accounts]
    else:
        out["accounts"] = [{"account": a["account_id"], "cloud_platform": a.get("cloud_platform"),
                            "url": f"/dashboard/projects/{p}/cloud_accounts/{a.get('cloud_platform')}/{a['account_id']}"}
                           for a in accounts]
    out["accounts_detailed"] = access.can(p, "project_cloud_account_get")

    # workspaces: the list for everyone; the last run for who may see runs
    workspaces = await db["workspaces"].find({"project_name": p}, {
        "_id": 0, "name": 1, "github_repo_name": 1, "cloud_account": 1, "cloud_platform": 1, "terraform_version": 1}) \
        .sort("name", 1).to_list(500)
    runs = {}
    if access.can(p, "project_workspace_get") or access.can(p, "project_workspace_execute"):
        runs = {r["workspace"]: r for r in await home_status.workspace_rows(db, access, p)}
        planned = {r["workspace_name"]: r["request_id"] async for r in db["requests"].find(
            {"project_name": p, "request_type": "terraform_run", "state": "planned", "is_speculative": {"$ne": True}},
            {"_id": 0, "workspace_name": 1, "request_id": 1})}
    else:
        planned = {}
    out["workspaces"] = [{
        "workspace": w["name"], "url": f"/dashboard/projects/{p}/workspaces/{w['name']}",
        "repository": w.get("github_repo_name") or "",
        "account": w.get("cloud_account") if isinstance(w.get("cloud_account"), str) else "",
        "version": w.get("terraform_version") or "",
        "last_run": ({"status": runs[w["name"]]["status"], "at": runs[w["name"]]["last_run"],
                      "waiting": w["name"] in planned} if w["name"] in runs else None),
    } for w in workspaces]
    out["runs_visible"] = bool(runs) or access.can(p, "project_workspace_get") or access.can(p, "project_workspace_execute")
    from app.search import engine_label
    out["engine"] = engine_label()

    # repositories: names for everyone in the project; which workspaces use them
    used = {}
    for w in workspaces:
        if w.get("github_repo_name"):
            used[w["github_repo_name"]] = used.get(w["github_repo_name"], 0) + 1
    repos = await db["github_repos"].find({"project_name": p}, {"_id": 0, "repo_name": 1, "branch": 1}) \
        .sort("repo_name", 1).to_list(500)
    out["repositories"] = [{"repository": r.get("repo_name"), "branch": r.get("branch") or "",
                            "used_by": used.get(r.get("repo_name"), 0)} for r in repos if r.get("repo_name")]

    # credentials: only for who may see them (names and clouds, never values)
    if access.can(p, "project_credential_get"):
        counts: dict = {}
        async for c in db["credentials"].find({"project_name": p}, {"_id": 0, "credential_type": 1, "auth_secrets.type": 1}):
            kind = (c.get("auth_secrets") or {}).get("type") or c.get("credential_type") or ""
            cloud = CREDENTIAL_CLOUDS.get(kind, (c.get("credential_type") or "Other").upper())
            counts[cloud] = counts.get(cloud, 0) + 1
        out["credentials"] = {"total": sum(counts.values()), "by_cloud": counts}
    return out
