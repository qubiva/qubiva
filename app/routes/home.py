"""
Home and global search API.

GET  /api/v1/home               what needs attention, coverage, recent work (app/home.py)
GET  /api/v1/home/scopes        projects to narrow Home to, matching q
PUT  /api/v1/home/prefs         the user's Home scope, and hiding Getting started
GET  /api/v1/search             global search (app/search.py)
GET  /api/v1/search/pick        step two of a `>` command: what it is for
"""

import logging
import re
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel

from app import home as home_data
from app import recent
from app.access import Access
from app.auditing import not_audited
from app.auth_helpers import authenticate_http_user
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
