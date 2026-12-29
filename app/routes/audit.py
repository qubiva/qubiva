"""
Audit Log page and API.

Org admins see every event. Anyone else sees the events of the projects where
they hold project_audit_view (project admins have it through project_*), and
no org-level events (sign-ins, users, SSO, AI settings).
"""

import csv
import io
import json
import logging
from typing import List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from app.audit_events import Category, Outcome, Severity
from app.audit_logger import CATEGORY_LABELS, SEVERITIES, build_selector, retention_days, time_range
from app.auth_helpers import authenticate_http_user
from app.pages import NavGroup, page
from app.decorators import permissions
from app.deps import audit_logger, db_manager, rbac, templates

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

PERMISSION = "project_audit_view"
PAGE_LIMIT = 100
EXPORT_LIMIT = 50000


async def visible_scope(user: dict) -> Tuple[Optional[List[str]], bool]:
    """(projects the user may see, None = every project; whether org-level events are visible).

    Org admins: everything. An org role that grants the permission on every project
    (e.g. org_editor): every project, no org-level events. Otherwise: the projects the
    user is a member of with the permission. Never a list of every project name."""
    org_roles = user.get("org_roles") or []
    if "org_admin" in org_roles:
        return None, True
    if org_roles and _allowed([], org_roles):
        return None, False
    username = user.get("username")
    projects = await db_manager.find_documents_with_projection(
        "projects", {"members.username": username}, {"project_name": 1, "members": 1, "_id": 0})
    visible = []
    for project in projects or []:
        roles = next((m.get("roles") or [] for m in project.get("members") or []
                      if m.get("username") == username), None)
        if roles is not None and _allowed(roles, org_roles):
            visible.append(project["project_name"])
    return sorted(visible), False


def _allowed(project_roles: List[str], org_roles: List[str]) -> bool:
    try:
        allowed, _ = rbac.check_permissions([PERMISSION], project_roles, org_roles)
        return bool(allowed)
    except Exception:
        return False


async def _selector(user: dict, category: str, project: str, user_filter: str, q: str,
                    severity: str = "") -> Optional[str]:
    projects, include_org = await visible_scope(user)
    if category and category not in CATEGORY_LABELS:
        raise HTTPException(status_code=400, detail=f"Unknown category: {category}")
    if severity and severity not in SEVERITIES:
        raise HTTPException(status_code=400, detail=f"Unknown severity: {severity}")
    return build_selector(projects=projects, include_org=include_org, category=category,
                          project=project, user=user_filter.strip(), text=q.strip(), severity=severity)


def _range(range_key: str, start: str, end: str) -> Tuple[int, int]:
    try:
        return time_range(range_key, start, end)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/v1/audit/scope")
async def audit_scope(user: dict = Depends(authenticate_http_user)):
    """What this user can see on the Audit Log page, and the filter choices."""
    projects, include_org = await visible_scope(user)
    return {
        "org_admin": include_org,
        "has_access": include_org or projects is None or bool(projects),
        "all_projects": projects is None,
        # the vocabulary, so the page renders whatever Qubiva declares (app/audit_events)
        "categories": [{"key": c.key, "label": c.label, "icon": c.icon, "colour": c.colour} for c in Category],
        "severities": [{"key": s.value, "label": s.label, "short": s.short, "colour": s.colour}
                       for s in (Severity.ERROR, Severity.WARNING, Severity.INFO)],
        "outcomes": [o.value for o in Outcome],
        "retention_days": retention_days(),
        "delayed_events": await audit_logger.pending_count() if include_org else 0,
    }


@router.get("/api/v1/audit/projects")
async def audit_projects(user: dict = Depends(authenticate_http_user), q: str = Query(""),
                         limit: int = Query(20, ge=1, le=50)):
    """Projects for the page's project search: the ones this user may see, matching q."""
    term = q.strip()
    if not term:
        return {"projects": []}
    projects, _ = await visible_scope(user)
    if projects is None:  # every project: look them up, never list them all
        import re as _re
        rows = await db_manager.find_documents_with_projection(
            "projects", {"project_name": {"$regex": _re.escape(term), "$options": "i"}},
            {"project_name": 1, "_id": 0})
        names = sorted(r["project_name"] for r in rows or [])
    else:
        names = [n for n in projects if term.lower() in n.lower()]
    return {"projects": names[:limit]}


@router.get("/api/v1/audit/events")
async def audit_events(
    user: dict = Depends(authenticate_http_user),
    range: str = Query("7d"),
    start: str = Query(""),
    end: str = Query(""),
    category: str = Query(""),
    severity: str = Query(""),
    project: str = Query(""),
    user_filter: str = Query("", alias="user"),
    q: str = Query(""),
    before: Optional[int] = Query(None, description="Load more: the next_before of the previous page"),
    after: Optional[int] = Query(None, description="Auto-refresh: only events newer than this timestamp"),
    limit: int = Query(PAGE_LIMIT, ge=1, le=500),
):
    """Audit events, newest first. Times are Loki timestamps in nanoseconds."""
    start_ns, end_ns = _range(range, start, end)
    if before is not None:
        end_ns = min(end_ns, before)
    if after is not None:
        start_ns = max(start_ns, after + 1)
    query = await _selector(user, category, project, user_filter, q, severity)
    if query is None:
        return {"events": [], "next_before": None}
    try:
        events, next_before = await audit_logger.search(query, start_ns, end_ns, limit)
    except Exception as e:
        logger.warning("Audit search failed: %r", e)
        raise HTTPException(status_code=503, detail="The audit log store (Loki) is not answering. Try again shortly.")
    return {"events": events, "next_before": str(next_before) if next_before else None}


@router.get("/api/v1/audit/export")
async def audit_export(
    user: dict = Depends(authenticate_http_user),
    range: str = Query("7d"),
    start: str = Query(""),
    end: str = Query(""),
    category: str = Query(""),
    severity: str = Query(""),
    project: str = Query(""),
    user_filter: str = Query("", alias="user"),
    q: str = Query(""),
):
    """The filtered events as CSV (newest first, at most 50,000)."""
    start_ns, end_ns = _range(range, start, end)
    query = await _selector(user, category, project, user_filter, q, severity)
    rows = []
    if query is not None:
        cursor = end_ns
        try:
            while cursor and len(rows) < EXPORT_LIMIT:
                page, cursor = await audit_logger.search(query, start_ns, cursor, min(4000, EXPORT_LIMIT - len(rows)))
                rows.extend(page)
        except Exception as e:
            logger.warning("Audit export failed: %r", e)
            raise HTTPException(status_code=503, detail="The audit log store (Loki) is not answering. Try again shortly.")

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["time", "severity", "outcome", "user", "ip", "action", "action_name", "category", "project",
                     "target_type", "target", "run", "details"])
    for e in rows:
        writer.writerow([_cell(v) for v in (
            e["timestamp"], e["severity"], e["outcome"], e["user"], e["ip"], e["action_label"], e["action"],
            e["category_label"], e["project"], e["target_type"], e["target_id"], e["run_title"],
            json.dumps(e["details"], sort_keys=True) if e["details"] else "")])
    filename = "qubiva-audit-log.csv"
    return StreamingResponse(iter([out.getvalue()]), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _cell(value) -> str:
    """Spreadsheets run cells that start with = + - @ as formulas; make them text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/dashboard/audit-log")
@page("Audit Log", NavGroup.GOVERNANCE, "fas fa-clipboard-list", anywhere=["project_audit_view"], keywords=("events", "history", "who", "changes", "activity"))
@permissions([])
async def dashboard_audit_log(
    request: Request,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    return templates.TemplateResponse(
        "dashboard_audit_log.html",
        {"request": request, "user": user["username"], "permissions": user_permissions},
    )
