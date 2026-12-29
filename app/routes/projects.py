"""
Project CRUD routes for Qubiva.
"""

import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query

from app.audit_changes import member_changes, value_changes
from app.audit_events import Category, Event, Severity, GRANTS_PROJECT_ADMIN, MAKES_PROJECT_ADMIN
from app.auditing import audit, audited
from app.deps import (
    project_manager,
    rbac,
)
from app.models import Models
from app.redact import keep_existing_secrets, redact
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions

logger = logging.getLogger("uvicorn.error")

router = APIRouter()


@router.post("/api/v1/org/projects/create")
@permissions(["org_project_create"])
@audited("create_project", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="project",
         org_level=True, target="project_data.project_name")
async def create_project(
    project_data: Models.ProjectData,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):

    # Prepare the member_dicts if members are provided
    member_dicts = (
        [
            {"username": member.username, "roles": member.roles}
            for member in project_data.members
        ]
        if project_data.members
        else None
    )

    # Call the create_project method with all the new parameters
    username = user.get("username", "")
    success, response = await project_manager.create_project(
        project_name=project_data.project_name,
        description=project_data.description,
        members=member_dicts,
        variables=project_data.variables,
        secrets=project_data.secrets,
        acting_user=username,
    )

    if success:
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)


@router.delete("/api/v1/org/projects/{project_name}/delete")
@permissions(["org_project_delete"])
@audited("delete_project", category=Category.CONFIGURATION, severity=Severity.WARNING, target_type="project",
         org_level=True, target="project_name")
async def delete_project(
    project_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, response = await project_manager.delete_project(project_name, acting_user=username)
    if success:
        return {"message": response}
    raise HTTPException(status_code=404, detail=response)


@router.get("/api/v1/projects/search")
async def search_projects(query: str, user: dict = Depends(authenticate_http_user)):
    success, results = await project_manager.search_projects(query)

    if not success:
        raise HTTPException(status_code=500, detail="Failed to search projects")

    return {"results": results}


@router.get("/api/v1/projects/roles/list")
async def get_roles(user: dict = Depends(authenticate_http_user)):
    return rbac.get_all_project_roles()


# Project-related endpoints
async def _with_my_permissions(user: dict, projects: dict) -> dict:
    """Add each project's permissions for this user, so list pages can grey
    out actions per project (the page itself only knows org permissions)."""
    org_roles = user.get("org_roles") or []
    for name, details in (projects or {}).items():
        if not isinstance(details, dict):
            continue
        ok, roles = await project_manager.get_user_roles_by_project(
            user["username"], name, is_org_user=bool(org_roles)
        )
        perms = set(rbac._get_user_permissions(org_roles, roles if ok and isinstance(roles, list) else []))
        if ok:
            perms.add("project_get")  # every member can view the project
        details["my_permissions"] = sorted(perms)
    return projects


@router.get("/api/v1/projects")
async def get_projects(user: dict = Depends(authenticate_http_user)):
    if user["org_roles"]:
        (
            success,
            projects_and_roles,
        ) = await project_manager.get_project_details_for_projects(
            username=user["username"], is_org_user=True
        )
        if success:
            return await _with_my_permissions(user, projects_and_roles)
    if user["projects"]:
        (
            success,
            projects_and_roles,
        ) = await project_manager.get_project_details_for_projects(
            username=user["username"], project_names=user["projects"]
        )
        if success:
            return await _with_my_permissions(user, projects_and_roles)
    return False


@router.get("/api/v1/projects/{project_name}")
@permissions(["project_get"])
async def get_project(
    project_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, project_details = await project_manager.get_project_details(project_name)
    if not success:
        raise HTTPException(status_code=404, detail=project_details)
    return redact(project_details)


@router.get("/api/v1/projects/{project_name}/members")
@permissions(["project_get"])
async def get_project_members(
    project_name: str,
    search: str = Query(
        "", description="Search term for filtering members by email"
    ),  # Added search query parameter
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    # Call the get_project_members method with the search query
    success, response = await project_manager.get_project_members(
        project_name=project_name,
        search_query=search,  # Pass search query to the backend method
    )

    if success:
        return response
    else:
        raise HTTPException(status_code=400, detail=response)


@router.put("/api/v1/projects/{project_name}/edit")
@permissions(["project_edit"])
@audited("change_project_description", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="project",
         label="Changed project description", target="project_name", per_item=True,
         also=(
             Event("add_project_member", Category.USERS_ROLES, Severity.INFO, "user", label="Added member", when=(GRANTS_PROJECT_ADMIN,)),
             Event("remove_project_member", Category.USERS_ROLES, Severity.WARNING, "user", label="Removed member"),
             Event("change_project_member_roles", Category.USERS_ROLES, Severity.INFO, "user", label="Changed member roles", when=(MAKES_PROJECT_ADMIN,)),
             Event("change_project_variable", Category.CONFIGURATION, Severity.INFO, "variable", label="Changed variable"),
             Event("change_project_secret", Category.CONFIGURATION, Severity.INFO, "secret", label="Changed secret"),
         ))
async def edit_project(
    project_name: str,
    update_data: Models.ProjectUpdateRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    # The form sends everything; the audit log records only what really changes.
    found, before = await project_manager.get_project_details(project_name)  # secrets decrypted, in memory only
    before = before if found and isinstance(before, dict) else {}
    new_members = [member.dict() for member in update_data.members] if update_data.members else None
    # The page never receives stored secrets (app/redact.py): a secret left empty keeps its value.
    new_secrets = keep_existing_secrets(update_data.secrets, before.get("secrets"))
    success, response = await project_manager.update_project(
        project_name,
        new_description=update_data.description,
        new_members=new_members,
        new_variables=update_data.variables,
        new_secrets=new_secrets,
        acting_user=username,
    )
    if success:
        if update_data.description is not None and (update_data.description or "") != (before.get("description") or ""):
            audit.add(project_name, event="change_project_description")
        if new_members is not None:
            for event, member, details in member_changes(before.get("members"), new_members):
                audit.add(member, event=event, **details)
        if update_data.variables is not None:
            for name, change in value_changes(before.get("variables"), update_data.variables):
                audit.add(name, event="change_project_variable", change=change, changes=[change])
        if new_secrets is not None:
            for name, change in value_changes(before.get("secrets"), new_secrets):
                audit.add(name, event="change_project_secret", change=change, changes=[change])  # never the value
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)
