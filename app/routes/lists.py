"""
List pages API: one read-only endpoint per list, all with the same envelope (app/lists.py).

GET  /api/v1/lists/projects                                  the user's projects
GET  /api/v1/lists/projects/{project_name}/cloud_accounts    a project's cloud accounts, with their status
GET  /api/v1/lists/projects/{project_name}/workspaces        a project's workspaces, with their last run
GET  /api/v1/lists/projects/{project_name}/git_repos         a project's repositories, and what uses them
GET  /api/v1/lists/projects/{project_name}/credentials       a project's credentials, and what uses them (no secrets)

These are for the list pages. The older endpoints (e.g. GET /api/v1/projects) stay as they
are for scripts and API users.
"""

from typing import List

from fastapi import APIRouter, Depends, Query

from app import lists
from app.access import Access
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions
from app.deps import db_manager

router = APIRouter()


@router.get("/api/v1/lists/projects")
async def list_projects(user: dict = Depends(authenticate_http_user),
                        q: str = Query("", max_length=200, description="matches name or description"),
                        chip: str = Query("all", description="all | attention | member"),
                        sort: str = Query("attention", description="attention | name | accounts | workspaces"),
                        page: int = Query(1, ge=1, le=100000),
                        size: int = Query(lists.DEFAULT_SIZE, description="25, 50 or 100")):
    access = await Access.load(user)
    return await lists.projects_page(db_manager.db, access, q=q, chip=chip, sort=sort, page=page, size=size)


@router.get("/api/v1/lists/projects/{project_name}/cloud_accounts")
@permissions(["project_get"])   # as GET /api/v1/projects/{p}/cloud_accounts; status needs cloud account read
async def list_cloud_accounts(project_name: str,
                              user: dict = Depends(authenticate_http_user),
                              user_permissions: List[str] = Depends(lambda: []),
                              q: str = Query("", max_length=200, description="matches account ID or cloud"),
                              chip: str = Query("all", description="all | attention | aws | azure | gcp"),
                              sort: str = Query("attention", description="attention | name | cloud"),
                              page: int = Query(1, ge=1, le=100000),
                              size: int = Query(lists.DEFAULT_SIZE, description="25, 50 or 100")):
    access = await Access.load(user)
    return await lists.accounts_page(db_manager.db, access, project_name, q=q, chip=chip, sort=sort, page=page, size=size)


@router.get("/api/v1/lists/projects/{project_name}/workspaces")
@permissions(["project_get"])   # as GET /api/v1/projects/{p}/workspaces; runs need workspace read or execute
async def list_workspaces(project_name: str,
                          user: dict = Depends(authenticate_http_user),
                          user_permissions: List[str] = Depends(lambda: []),
                          q: str = Query("", max_length=200, description="matches name, description, repository or account"),
                          chip: str = Query("all", description="all | attention"),
                          sort: str = Query("attention", description="attention | name | activity"),
                          page: int = Query(1, ge=1, le=100000),
                          size: int = Query(lists.DEFAULT_SIZE, description="25, 50 or 100")):
    access = await Access.load(user)
    return await lists.workspaces_page(db_manager.db, access, project_name, q=q, chip=chip, sort=sort, page=page, size=size)


@router.get("/api/v1/lists/projects/{project_name}/git_repos")
@permissions(["project_get"])   # as GET /api/v1/projects/{p}/git_repos; never returns the token
async def list_git_repos(project_name: str,
                         user: dict = Depends(authenticate_http_user),
                         user_permissions: List[str] = Depends(lambda: []),
                         q: str = Query("", max_length=200, description="matches name, URL or branch"),
                         chip: str = Query("all", description="all | unused"),
                         sort: str = Query("used", description="used | name"),
                         page: int = Query(1, ge=1, le=100000),
                         size: int = Query(lists.DEFAULT_SIZE, description="25, 50 or 100")):
    access = await Access.load(user)
    return await lists.repos_page(db_manager.db, access, project_name, q=q, chip=chip, sort=sort, page=page, size=size)


@router.get("/api/v1/lists/projects/{project_name}/credentials")
@permissions(["project_credential_get"])   # as GET /api/v1/projects/{p}/credentials; never a secret value
async def list_credentials(project_name: str,
                           user: dict = Depends(authenticate_http_user),
                           user_permissions: List[str] = Depends(lambda: []),
                           q: str = Query("", max_length=200, description="matches name, cloud, kind or an account using it"),
                           chip: str = Query("all", description="all | unused | aws | azure | gcp"),
                           sort: str = Query("name", description="name | used"),
                           page: int = Query(1, ge=1, le=100000),
                           size: int = Query(lists.DEFAULT_SIZE, description="25, 50 or 100")):
    access = await Access.load(user)
    return await lists.credentials_page(db_manager.db, access, project_name, q=q, chip=chip, sort=sort, page=page, size=size)
