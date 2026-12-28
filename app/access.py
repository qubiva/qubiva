"""
Shared project permission checks.

Same rules as the @permissions route decorator, as a plain function, so code
that calls managers directly (Cloud Analyst tools, and later MCP) gives a user
exactly the access the REST API gives them.
"""

import logging
from typing import List, Optional

from fastapi import HTTPException

logger = logging.getLogger("uvicorn.error")


async def require_request_in_project(tracker, request_id: str, project_name: str, **fields) -> dict:
    """Return the run's details, or 404 unless it belongs to `project_name`.

    Run IDs are global, so an endpoint under /projects/{project_name}/ must
    check the run is in that project; otherwise a user with rights in one
    project could read another project's runs by putting its ID in their URL.
    Extra `fields` (e.g. workspace_name=...) must match too.
    """
    try:
        success, details = await tracker.get_request_details(request_id)
    except Exception as e:
        logger.warning("Run lookup failed for %s: %s", request_id, e)
        success, details = False, None
    if not success or not isinstance(details, dict) or details.get("project_name") != project_name:
        raise HTTPException(status_code=404, detail="Run not found in this project")
    for key, value in fields.items():
        if value is not None and details.get(key) not in (None, value):
            raise HTTPException(status_code=404, detail="Run not found in this project")
    return details


async def has_project_permission(
    project_manager,
    rbac,
    username: str,
    org_roles: Optional[List[str]],
    project_name: str,
    required: List[str],
) -> bool:
    """True if the user holds all `required` permissions on the project.

    Mirrors app.decorators.permissions: org roles count, project members get
    project_get automatically, and anything unexpected denies access.
    """
    org_roles = org_roles or []
    if not username or not project_name:
        return False
    if "org_admin" in org_roles:
        return True
    if not rbac:
        return False

    try:
        result = await project_manager.get_user_roles_by_project(
            username, project_name, is_org_user=bool(org_roles)
        )
        if not isinstance(result, tuple) or len(result) != 2:
            return False
        success, project_roles = result
        if not success or not isinstance(project_roles, list):
            return False

        has_permission, _ = rbac.check_permissions(required, project_roles, org_roles)
        if has_permission:
            return True

        # Project members always get project_get (same as the decorator).
        if project_roles and required == ["project_get"]:
            return True
        return False
    except Exception as e:
        logger.warning(
            "Permission check failed for %s on %s: %s", username, project_name, e
        )
        return False


async def anywhere_permissions(user: dict) -> List[str]:
    """Permissions the user holds org-wide or in at least one project. Pages use it to
    hide links to what the user can't use anywhere (e.g. the Audit Log for a user who
    administers no project). Org admins: ["*"]."""
    from app.deps import db_manager, rbac
    org_roles = user.get("org_roles") or []
    if "org_admin" in org_roles:
        return ["*"]
    perms = set(rbac._get_user_permissions(org_roles, []))
    username = user.get("username")
    projects = await db_manager.find_documents_with_projection(
        "projects", {"members.username": username}, {"members": 1, "_id": 0})
    for project in projects or []:
        for member in project.get("members") or []:
            if member.get("username") == username:
                perms |= set(rbac._get_user_permissions([], member.get("roles") or []))
    return sorted(perms)
