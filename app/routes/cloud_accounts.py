"""
Cloud account and credential management routes for Qubiva.

Also includes git repo CRUD and cloud account search.
"""

import logging
import traceback
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.audit_changes import dict_changes, field_changes
from app.audit_events import Category, Severity
from app.auditing import audit, audited
from app.deps import (
    db_manager,
    project_manager,
)
from app.models import Models
from app.redact import SECRET_AUTH_FIELDS, keep_existing_secrets, redact
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions

logger = logging.getLogger("uvicorn.error")

router = APIRouter()


# ---- Credentials ----

@router.get("/api/v1/projects/{project_name}/credentials")
@permissions(["project_credential_get"])
async def get_project_credentials(
    project_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, credentials = await project_manager.get_credentials_by_project(project_name)
    if success:
        return {"credentials": redact(credentials)}
    else:
        raise HTTPException(status_code=404, detail=credentials)


@router.post("/api/v1/projects/{project_name}/credentials")
@permissions(["project_credential_create"])
@audited("create_credential", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="credential",
         target="credential_data.credential_name")
async def create_project_credential(
    project_name: str,
    credential_data: Models.CredentialData,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, message = await project_manager.create_credential(project_name, credential_data.dict(), acting_user=username)
    if success:
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.get("/api/v1/projects/{project_name}/credentials/search")
@permissions(["project_credential_get"])
async def search_credentials(
    project_name: str,
    query: str = Query("", description="Search term for filtering credentials"),
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    try:
        logger.debug("JSR")
        logger.debug(f"Searching credentials in project {project_name} with query: '{query}'")

        # Use the existing ProjectManager method
        success, credentials = await project_manager.get_credentials_by_project(project_name)
        if not success:
            logger.error(f"Failed to get credentials: {credentials}")
            return {"results": []}

        logger.debug(f"Found {len(credentials)} total credentials for project {project_name}")

        # Filter credentials based on query (case-insensitive)
        if query.strip():
            query_lower = query.lower()
            filtered_credentials = [
                cred for cred in credentials
                if query_lower in cred.get("credential_name", "").lower() or
                   query_lower in cred.get("credential_type", "").lower()
            ]
        else:
            filtered_credentials = credentials

        # Format for select2 - EXACTLY matching your existing JS expectations
        results = [
            {
                "id": cred["credential_name"],
                "credential_name": cred["credential_name"],
                "credential_type": cred["credential_type"],
                "text": f"{cred['credential_name']} ({cred['credential_type']})"
            }
            for cred in filtered_credentials
        ]

        logger.debug(f"Returning {len(results)} filtered credentials")
        return {"results": results}

    except Exception as e:
        logger.error(f"Failed to search credentials: {str(e)}")
        logger.error(traceback.format_exc())
        return {"results": []}


@router.get("/api/v1/projects/{project_name}/credentials/{credential_name}")
@permissions(["project_credential_get"])
async def get_credential_details(
    project_name: str,
    credential_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, credential = await project_manager.get_credential_details(project_name, credential_name)
    if success:
        return redact(credential)
    else:
        raise HTTPException(status_code=404, detail=credential)


@router.put("/api/v1/projects/{project_name}/credentials/{credential_name}")
@permissions(["project_credential_edit"])
@audited("update_credential", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="credential",
         target="credential_name")
async def update_credential(
    project_name: str,
    credential_name: str,
    credential_update: Models.CredentialUpdate,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    update = credential_update.dict()
    if update.get("auth_secrets"):
        # The page never receives stored secrets (app/redact.py): a secret left empty keeps its value.
        found, stored = await project_manager.get_credential_details(project_name, credential_name)
        if found and isinstance(stored, dict):
            update["auth_secrets"] = keep_existing_secrets(update["auth_secrets"], stored.get("auth_secrets"),
                                                           SECRET_AUTH_FIELDS)
    success, message = await project_manager.update_credential(
        project_name, credential_name, update, acting_user=username
    )
    if success:
        fields = sorted(k for k, v in (credential_update.auth_secrets or {}).items() if k in SECRET_AUTH_FIELDS and v)
        if fields:  # fields left empty keep their stored secret
            audit.note(changes=["secret values replaced (" + ", ".join(fields) + ")"])
        else:
            audit.note(changes=["details saved, secrets kept"])
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


@router.delete("/api/v1/projects/{project_name}/credentials/{credential_name}")
@permissions(["project_credential_delete"])
@audited("delete_credential", category=Category.CONFIGURATION, severity=Severity.WARNING, target_type="credential",
         target="credential_name")
async def delete_credential(
    project_name: str,
    credential_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, message = await project_manager.delete_credential(project_name, credential_name, acting_user=username)
    if success:
        return {"message": message}
    else:
        raise HTTPException(status_code=400, detail=message)


# ---- Cloud account search ----

@router.get("/api/v1/projects/{project_name}/cloud_accounts/search")
@permissions(["project_cloud_account_get"])
async def search_cloud_accounts(
    project_name: str,
    query: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),  # Add this line
):
    success, results = await project_manager.search_cloud_accounts(project_name, query)

    if not success:
        raise HTTPException(status_code=500, detail="Failed to search cloud accounts")

    return {"results": redact(results)}


# ---- Cloud accounts list ----

@router.get("/api/v1/projects/{project_name}/cloud_accounts")
@permissions(["project_get"])
async def get_cloud_accounts(
    project_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, cloud_accounts = await project_manager.get_cloud_accounts_by_project_name(
        project_name
    )
    if not success:
        raise HTTPException(status_code=404, detail=cloud_accounts)
    return redact(cloud_accounts)


# ---- Coverage checks: exclude an account from a Dashboard check ----

class CoverageExclusion(BaseModel):
    area: str = Field(..., description="inventory (discovery), compliance (benchmarks) or alerts")
    excluded: bool = Field(..., description="true: exclude the account from this check; false: include it again")


@router.put("/api/v1/projects/{project_name}/cloud_accounts/{cloud_platform}/{account_id}/coverage")
@permissions(["project_cloud_account_edit"])
@audited("set_coverage_exclusion", category=Category.CONFIGURATION, severity=Severity.INFO,
         target_type="cloud_account", target="account_id")
async def set_coverage_exclusion(
    project_name: str,
    cloud_platform: str,
    account_id: str,
    body: CoverageExclusion,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    """Mark the account as not needing discovery, benchmarks or alert forwarding, so Home
    leaves it out of those blind-spot counts (or include it again). Real problems on the
    account (a failed discovery, violations, broken forwarding) still show."""
    from datetime import datetime, timezone
    from app.home import EXCLUSION_AREAS
    if body.area not in EXCLUSION_AREAS:
        raise HTTPException(status_code=400, detail=f"area must be one of: {', '.join(EXCLUSION_AREAS)}")
    where = {"project_name": project_name, "cloud_platform": cloud_platform.lower(), "account_id": account_id}
    field = f"coverage_exclusions.{body.area}"
    if body.excluded:
        change = {"$set": {field: {"by": user.get("username"), "at": datetime.now(timezone.utc).isoformat()}}}
    else:
        change = {"$unset": {field: ""}}
    result = await db_manager.db["cloud_accounts"].update_one(where, change)
    if not result.matched_count:
        raise HTTPException(status_code=404, detail="Cloud account not found in this project")
    audit.note(area=body.area, not_needed=body.excluded)
    return {"status": "success", "area": body.area, "excluded": body.excluded}


# ---- Cloud account CRUD ----

@router.put("/api/v1/projects/{project_name}/cloud_accounts/{cloud_platform}/{account_id}/edit")
@permissions(["project_cloud_account_edit"])
@audited("update_cloud_account", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="cloud_account",
         target="account_id")
async def edit_cloud_account(
    project_name: str,
    cloud_platform: str,
    account_id: str,
    cloud_account_update: Models.CloudAccountUpdate,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    found, before = await project_manager.get_cloud_account_details(project_name, cloud_platform, account_id)
    before = before if found and isinstance(before, dict) else {}
    # The page never receives stored secrets (app/redact.py): a secret left empty keeps its value.
    stored_auth = before.get("auth_secrets") if not before.get("credential_reference") else None
    updated_account = {
        "cloud_platform": cloud_platform,
        "account_id": account_id,
        "variables": cloud_account_update.variables,
        "secrets": keep_existing_secrets(cloud_account_update.secrets, before.get("secrets")),
    }

    # ONLY add the auth method that's actually provided
    if cloud_account_update.auth_secrets:
        updated_account["auth_secrets"] = keep_existing_secrets(
            cloud_account_update.auth_secrets, stored_auth, SECRET_AUTH_FIELDS)

    if cloud_account_update.credential_reference:
        updated_account["credential_reference"] = cloud_account_update.credential_reference
    success, response = await project_manager.update_project_cloud_account(
        project_name, cloud_platform, account_id, updated_account, acting_user=username
    )
    if success:
        changes = field_changes(before, updated_account, {"credential_reference": "credential"})
        typed = [f for f in SECRET_AUTH_FIELDS if (cloud_account_update.auth_secrets or {}).get(f)]
        if typed:  # a field left empty keeps the stored secret: that is not a change
            changes.append("sign-in details replaced")  # stored encrypted, so new values are not compared
        changes += dict_changes("variable", before.get("variables"), cloud_account_update.variables)
        # secrets: only names added or removed can be known reliably here
        changes += [c for c in dict_changes("secret", before.get("secrets"), cloud_account_update.secrets)
                    if not c.endswith(" changed")]
        if changes:
            audit.note(changes=changes)
        else:
            audit.skip()
        audit.note(cloud_platform=cloud_platform)
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)


@router.post("/api/v1/projects/{project_name}/add_cloud_account")
@permissions(["project_cloud_account_create"])
@audited("add_cloud_account", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="cloud_account",
         target="request.account_id")
async def add_cloud_account_to_project(
    project_name: str,
    request: Models.CloudAccount,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, response = await project_manager.add_cloud_account_to_project(
        project_name, request.model_dump(), acting_user=username
    )
    if success:
        audit.note(cloud_platform=request.cloud_platform)
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)


@router.delete(
    "/api/v1/projects/{project_name}/cloud_accounts/{cloud_platform}/{account_id}/delete"
)
@permissions(["project_cloud_account_delete"])
@audited("delete_cloud_account", category=Category.CONFIGURATION, severity=Severity.WARNING,
         target_type="cloud_account", target="account_id")
async def remove_cloud_account_from_project(
    project_name: str,
    account_id: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, response = await project_manager.delete_cloud_account_from_project(
        project_name, account_id, acting_user=username
    )
    if success:
        return {"message": response}
    raise HTTPException(status_code=404, detail=response)


# ---- Git repos ----

@router.get("/api/v1/projects/{project_name}/git_repos/search")
@permissions(["project_git_repo_get"])
async def search_github_repos(
    project_name: str,
    query: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),  # Add this line
):
    success, results = await project_manager.search_github_repos(project_name, query)

    if not success:
        raise HTTPException(
            status_code=500, detail="Failed to search GitHub repositories"
        )

    return {"results": redact(results)}


@router.post("/api/v1/projects/{project_name}/git_repos/add")
@permissions(["project_git_repo_add"])
@audited("add_github_repo", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="github_repo",
         target="github_repo.repo_name")
async def add_github_repo_to_project(
    project_name: str,
    github_repo: Models.GitHubRepoDetails,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, response = await project_manager.add_github_repo_to_project(
        project_name, github_repo.dict(), acting_user=username
    )
    if success:
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)


@router.get("/api/v1/projects/{project_name}/git_repos")
@permissions(["project_get"])
async def get_all_github_repos_in_project(
    project_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, repos = await project_manager.get_github_repos_by_project(project_name)
    if not success:
        raise HTTPException(status_code=404, detail=repos)

    return redact(repos)


@router.get("/api/v1/projects/{project_name}/git_repos/{repo_name}")
@permissions(["project_git_repo_get"])
async def get_github_repo_details(
    project_name: str,
    repo_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, repo_details = await project_manager.get_github_repo_details(
        project_name, repo_name
    )
    if success:
        return redact(repo_details)
    else:
        raise HTTPException(status_code=404, detail=repo_details)


@router.put("/api/v1/projects/{project_name}/git_repos/{repo_name}/edit")
@permissions(["project_git_repo_edit"])
@audited("update_github_repo", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="github_repo",
         target="repo_name")
async def edit_github_repo(
    project_name: str,
    repo_name: str,
    github_repo_update: Models.GitHubRepoUpdate,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    found, before = await project_manager.get_github_repo_details(project_name, repo_name)  # token decrypted
    before = before if found and isinstance(before, dict) else {}
    success, response = await project_manager.update_github_repo(
        project_name, repo_name, github_repo_update.dict(), acting_user=username
    )
    if success:
        changes = field_changes(before, github_repo_update.dict(), {
            "branch": "branch", "terraform_config_path": "Terraform path", "policy_governance_path": "policy path",
            "discovery_queries_path": "queries path", "custom_benchmark_path": "benchmark path", "token": "token"},
            secret_fields=["token"])
        if changes:
            audit.note(changes=changes)
        else:
            audit.skip()
        return {"message": response}
    else:
        raise HTTPException(status_code=400, detail=response)


@router.delete("/api/v1/projects/{project_name}/git_repos/{repo_name}/delete")
@permissions(["project_git_repo_delete"])
@audited("delete_github_repo", category=Category.CONFIGURATION, severity=Severity.WARNING, target_type="github_repo",
         target="repo_name")
async def delete_github_repo_from_project(
    project_name: str,
    repo_name: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    username = user.get("username", "")
    success, response = await project_manager.delete_github_repo(
        project_name, repo_name, acting_user=username
    )
    if success:
        return {"message": response}
    else:
        raise HTTPException(status_code=404, detail=response)


# ---- Cloud account detail (catch-all, must be registered LAST) ----

@router.get("/api/v1/projects/{project_name}/cloud_accounts/{cloud_platform}/{account_id}")
@permissions(["project_cloud_account_get"])
async def get_cloud_account_details(
    project_name: str,
    cloud_platform: str,
    account_id: str,
    user: dict = Depends(authenticate_http_user),
    user_permissions: List[str] = Depends(lambda: []),
):
    success, account_details = await project_manager.get_cloud_account_details(
        project_name, cloud_platform, account_id
    )
    if success:
        return redact(account_details)
    else:
        raise HTTPException(status_code=404, detail=account_details)
