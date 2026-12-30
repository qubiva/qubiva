"""Without Kubernetes (the Docker Compose demo): nothing that starts work crashes or changes data,
and no write route anywhere answers with a server error or Python internals.

The app runs with no Kubernetes client. Every POST/PUT/PATCH/DELETE API route is called as an
org admin; each must answer properly (success, or a plain refusal or validation error), never
a 500 and never text like "'NoneType' object has no attribute". Starting work is refused before
anything is recorded: a plan waiting for approval stays waiting, and no run record is created.
"""
import json
import os
import pathlib
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from motor.motor_asyncio import AsyncIOMotorClient
from unittest.mock import patch

ROLES = json.loads((pathlib.Path(__file__).resolve().parents[1] / "app_config.default.json")
                   .read_text(encoding="utf-8"))["roles_and_permissions"]
DB = "qubiva_no_k8s"
INTERNALS = re.compile(r"Traceback|object has no attribute|NoneType|Errno|KeyError|TypeError|AttributeError")

# Write routes left out, with why: they call services outside the test (cloud providers, GitHub,
# the AI gateway, an identity provider, mail), or sign people in and out.
SKIP = (
    ("/auth", "signs in and out"), ("/login", "signs in"), ("/logout", "signs out"),
    ("/sso", "identity provider"), ("/github", "GitHub API"), ("/git_repos", "GitHub API"),
    ("/analyst", "AI model"), ("/ai-governance", "AI gateway"), ("/keys", "AI gateway"),
    ("/mcp", "AI clients"), ("/webhooks", "cloud provider and GitHub webhooks"),
    ("/internal", "runner callbacks"), ("/alert", "cloud provider APIs"),
    ("/cloud_accounts/create", "checks the credentials with the cloud provider"),
    ("/edit", "re-checks credentials with the cloud provider"), ("/credentials", "cloud provider APIs"),
    ("/test-email", "mail server"), ("/smtp", "mail server"), ("/password", "mail"),
    ("/users/add", "mail"), ("/tokens", "AI gateway service tokens"),
)
VALUES = {"project_name": "demo", "cloud_platform": "aws", "account_id": "acct1", "cloud_account_id": "acct1",
          "workspace_name": "ws1", "request_id": "run-planned", "repo_name": "repo1", "credential_name": "cred1",
          "provider_name": "aws", "schedule_id": "sched1", "task_id": "t1", "sprint_id": "s1"}


@pytest.fixture(scope="module")
def client():
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("MongoDB not available")
    import asyncio
    from app import deps
    from app.app import app

    async def seed():
        motor = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
        await motor.admin.command("ping")
        await motor.drop_database(DB)
        db = motor[DB]
        await db.projects.insert_one({"project_name": "demo", "description": "", "variables": {}, "secrets": {},
                                      "members": []})
        enc = deps.project_manager._cloud_account_mgr.encrypt_data
        await db.cloud_accounts.insert_one({"project_name": "demo", "cloud_platform": "aws", "account_id": "acct1",
                                            "variables": {}, "secrets": {},
                                            "auth_secrets": {"type": "key_pair", "access_key_id": enc("AKIATEST"),
                                                             "secret_access_key": enc("secret")}})
        await db.github_repos.insert_one({"project_name": "demo", "repo_name": "repo1", "repo_url": "https://github.com/x/repo1",
                                          "branch": "main", "token": enc("ghp_test"), "terraform_config_path": "."})
        await db.workspaces.insert_one({"project_name": "demo", "name": "ws1", "variables": {}, "secrets": {},
                                        "cloud_account": "acct1", "cloud_platform": "aws", "terraform_version": "1.9.0",
                                        "github_repo_name": "repo1", "locked": True})
        await db.requests.insert_one({"request_id": "run-planned", "request_type": "terraform_run", "project_name": "demo",
                                      "workspace_name": "ws1", "state": "planned", "phases": ["init", "plan", "apply"],
                                      "requested_by": "root", "requested_on": "2026-12-30T00:00:00+00:00"})
        await db.users.insert_one({"username": "root", "org_roles": ["org_admin"], "projects": []})
        return motor

    loop = asyncio.new_event_loop()
    motor = loop.run_until_complete(seed())
    real_db = deps.db_manager.db

    async def no_audit(*a, **k):
        return None
    with patch("app.deps.rbac._get_permissions", lambda: ROLES), \
            patch("app.audit_logger.AuditLogger.log_event", no_audit), \
            patch("app.runner_check.kubernetes_connected", lambda: False):
        from app.auth_helpers import authenticate_http_user
        app.dependency_overrides[authenticate_http_user] = lambda: {"username": "root", "org_roles": ["org_admin"],
                                                                    "projects": [], "token_type": "session"}
        try:
            yield Client(TestClient(app, raise_server_exceptions=False), motor)
        finally:
            app.dependency_overrides.clear()
    deps.db_manager.db = real_db
    loop.run_until_complete(motor.drop_database(DB))
    motor.close()


class Client:
    """Each request gets its own Motor connection (the test client runs a new event loop each time)."""

    def __init__(self, client, motor):
        self.client = client

    def call(self, method, path, **kw):
        from app import deps
        conn = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
        deps.db_manager.db = conn[DB]
        try:
            return self.client.request(method, path, **kw)
        finally:
            conn.close()

    def find(self, collection, query):
        import asyncio

        async def go():
            conn = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
            try:
                return await conn[DB][collection].find(query, {"_id": 0}).to_list(None)
            finally:
                conn.close()
        return asyncio.new_event_loop().run_until_complete(go())


def write_routes():
    from app.app import app
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        for method in sorted(route.methods & {"POST", "PUT", "PATCH", "DELETE"}):
            if any(s in route.path for s, _ in SKIP):
                continue
            path = route.path
            for p in re.findall(r"\{(\w+)\}", path):
                path = path.replace("{" + p + "}", VALUES.get(p, "x"))
            yield method, route.path, path


def test_starting_work_is_refused_and_changes_nothing(client):
    from app.runner_check import NO_KUBERNETES
    before = client.find("requests", {})
    r = client.call("POST", "/api/v1/projects/demo/workspaces/ws1/execute", json={"phases": ["init", "plan"]})
    assert r.status_code == 503 and r.json()["detail"] == NO_KUBERNETES
    r = client.call("POST", "/api/v1/projects/demo/cloud_accounts/aws/acct1/run_discovery", json={})
    assert r.status_code in (503, 422)
    assert client.find("requests", {}) == before                    # no run record created
    r = client.call("POST", "/api/v1/projects/demo/workspaces/ws1/runs/run-planned/approve")
    assert NO_KUBERNETES in r.text and "NoneType" not in r.text
    assert client.find("requests", {"request_id": "run-planned"})[0]["state"] == "planned"   # still waiting


def test_no_write_route_crashes_without_kubernetes(client):
    crashed, called = [], 0
    for method, template, path in write_routes():
        r = client.call(method, path, json={})
        called += 1
        if r.status_code >= 500 and r.status_code != 503 or INTERNALS.search(r.text or ""):
            crashed.append(f"{method} {template} -> {r.status_code}: {r.text[:160]}")
    assert called > 30
    assert crashed == [], "\n".join(crashed)
