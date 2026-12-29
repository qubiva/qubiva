"""
Organization management routes for Qubiva.

User CRUD, org roles, policy repo, deactivation/reactivation.
"""

import logging
from typing import List

from fastapi import APIRouter, Depends, HTTPException

from app.audit_events import Category, Severity, GRANTS_ORG_ADMIN
from app.auditing import audit, audited
from app.deps import (
    authenticator,
    db_manager,
    email_service,
    project_manager,
    rbac,
)
from app.models import Models
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions

logger = logging.getLogger("uvicorn.error")

router = APIRouter()

NO_ADMIN_LEFT = ("Qubiva needs at least one active org admin. Make another user an org admin first, "
                 "then change this one.")


async def _refuse_if_no_org_admin_left(losing_admin: set):
    """400 if, after this change, no active user would be an org admin."""
    users = await db_manager.find_documents("users", {"org_roles": "org_admin"})
    remaining = [u for u in users or [] if u.get("active", True) and u.get("username") not in losing_admin]
    if not remaining:
        raise HTTPException(status_code=400, detail=NO_ADMIN_LEFT)


@router.get("/api/v1/org/list_org_roles")
async def list_org_roles(user: dict = Depends(authenticate_http_user)):
    return rbac.get_all_org_roles()


@router.post("/api/v1/org/users/add")
@permissions(["org_user_add"])
@audited("create_user", category=Category.USERS_ROLES, severity=Severity.INFO, target_type="user", org_level=True,
         per_item=True)
async def create_users(
    data: Models.CreateUsersRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: [])
):
    if not email_service.enabled and any(not u.password for u in data.users):
        # Without email, a generated password could never reach the new user.
        raise HTTPException(status_code=400, detail=(
            "Email is not set up, so Qubiva cannot send a generated password. "
            "Enter a password for each new user."))
    # Convert each UserCreateData instance to a dictionary
    users_data = [u.dict() for u in data.users]
    username = user.get("username", "")
    # Call the create_users method with the list of dictionaries
    success, message = await project_manager.create_users(users=users_data, acting_user=username)

    if success:
        for u in data.users:
            audit.add(u.username)
        return {"message": message, "user_count": len(data.users)}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.post("/api/v1/org/users/modify-users-org-roles")
@permissions(["org_user_roles_edit"])
@audited("modify_org_roles", category=Category.USERS_ROLES, severity=Severity.INFO, target_type="user",
         org_level=True, when=(GRANTS_ORG_ADMIN,),
         per_item=True)
async def modify_users_org_roles(
    data: Models.ModifyOrgUsersRolesRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: [])
):
    # Convert Pydantic model to a list of dictionaries
    users_data = [
        user.dict() for user in data.users
    ]  # `user.dict()` converts each model instance to a dictionary

    await _refuse_if_no_org_admin_left(
        {u["username"] for u in users_data if "org_admin" not in (u.get("org_roles") or [])})

    # Call the modify_users_org_roles method with the list of users
    username = user.get("username", "")
    success, message = await project_manager.modify_users_org_roles(users=users_data, acting_user=username)

    if success:
        for u in users_data:
            audit.add(u.get("username", ""), new_roles=u.get("org_roles", []))
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.post("/api/v1/org/users/delete")
@permissions(["org_user_delete"])
@audited("delete_user", category=Category.USERS_ROLES, severity=Severity.WARNING, target_type="user", org_level=True,
         per_item=True)
async def delete_users(
    data: Models.DeleteUsersRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: [])
):
    # Extract the list of usernames from the request data
    usernames = data.usernames
    await _refuse_if_no_org_admin_left(set(usernames))

    # Call the delete_users method with the list of usernames
    acting_username = user.get("username", "")
    success, message = await project_manager.delete_users(usernames=usernames, acting_user=acting_username)

    if success:
        for uname in usernames:
            audit.add(uname)
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.get("/api/v1/users/search/")
async def search_users(query: str, user: dict = Depends(authenticate_http_user)):
    return await authenticator.search_users(query)


@router.get("/api/v1/users/get_all_users/")
async def get_all_users(user: dict = Depends(authenticate_http_user)):
    return await authenticator.get_all_users()


@router.post("/api/v1/org/users/set-name")
@permissions(["org_user_roles_edit"])
@audited("change_user_name", category=Category.USERS_ROLES, severity=Severity.INFO, target_type="user",
         org_level=True, target="data.username")
async def set_user_name(
    data: Models.SetUserNameRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: [])
):
    """Set a user's display name (an empty one clears it). Users who sign in with SSO get
    the name their identity provider sends, when it sends one, at each sign-in."""
    from app.managers.user_manager import clean_display_name
    exists, _ = await project_manager.user_exists(data.username)
    if not exists:
        raise HTTPException(status_code=404, detail="User not found")
    name = clean_display_name(data.display_name)
    await db_manager.db["users"].update_one({"username": data.username}, {"$set": {"display_name": name}})
    audit.note(display_name=name or "(cleared)")
    return {"message": "Name saved", "display_name": name}


@router.post("/api/v1/org/users/deactivate")
@permissions(["org_admin"])
@audited("deactivate_user", category=Category.USERS_ROLES, severity=Severity.WARNING, target_type="user",
         org_level=True, target="deactivate_request.username")
async def deactivate_user(
    deactivate_request: Models.DeactivateUserRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    """Deactivate a user (soft delete)."""
    await _refuse_if_no_org_admin_left({deactivate_request.username})
    acting_username = user.get("username", "")
    success, message = await project_manager.deactivate_user(
        username=deactivate_request.username,
        reason=deactivate_request.reason,
        acting_user=acting_username,
    )

    if success:
        audit.note(reason=deactivate_request.reason)
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.post("/api/v1/org/users/reactivate")
@permissions(["org_admin"])
@audited("reactivate_user", category=Category.USERS_ROLES, severity=Severity.INFO, target_type="user", org_level=True,
         target="reactivate_request.username")
async def reactivate_user(
    reactivate_request: Models.ReactivateUserRequest,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    """Reactivate a previously deactivated user."""
    acting_username = user.get("username", "")
    success, message = await project_manager.reactivate_user(
        username=reactivate_request.username,
        acting_user=acting_username,
    )

    if success:
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.get("/api/v1/org/policy-repo")
@permissions(["org_admin"])
async def get_org_policy_repo(
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, repo_data = await project_manager.get_org_policy_repo()
    if not success:
        raise HTTPException(status_code=500, detail=repo_data)

    if repo_data is None:
        return {"message": "No organization policy repository configured", "repo": None}

    return {"repo": repo_data}


@router.put("/api/v1/org/policy-repo")
@permissions(["org_admin"])
@audited("update_org_policy_repo", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="policy_repo",
         org_level=True, target=lambda kw: kw["repo_data"].repo_url or "")
async def update_org_policy_repo(
    repo_data: Models.OrgPolicyRepoUpdate,  # You'll need to create this model
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, message = await project_manager.update_org_policy_repo(
        repo_url=repo_data.repo_url,
        branch=repo_data.branch,
        token=repo_data.token,
        policy_path=repo_data.policy_path,
        conftest_version=repo_data.conftest_version
    )

    if success:
        audit.note(branch=repo_data.branch, policy_path=repo_data.policy_path)
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)
