"""Secrets never leave the server (app/redact.py).

Canary secrets are stored, encrypted as Qubiva stores them, on a project, two cloud
accounts (one with its own keys, one with a stored credential), a credential, a
workspace and a Git repository. Every GET API route is then called as an org admin, a
project viewer and a cloud account viewer: no response may contain a canary. Edits that
leave a secret field empty keep the stored secret.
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
CANARY = "CANARY-SECRET-7f3a91"
DB = "qubiva_secret_canary"

# GET routes left out, with why: they call services outside the test (GitHub, Loki, the
# AI gateway, Kubernetes) and none returns accounts, credentials, workspaces or repos.
SKIP = (
    ("/api/v1/org/github-app", "GitHub API"),
    ("/api/v1/audit", "Loki"),
    ("/logs", "Loki"),
    ("/stream", "Loki"),
    ("/artifacts", "run artifact files"),
    ("/api/v1/ai-governance", "AI gateway"),
    ("/api/v1/analyst", "AI model and query sessions"),
    ("/keys", "AI gateway"),
    ("/api/v1/health", "Kubernetes and dependencies"),
    ("/discovery", "discovery artifact files"),
    ("/benchmark", "benchmark artifact files"),
    ("/insights", "discovery artifact files"),
    ("/cost", "cloud cost APIs"),
    ("/tokens", "AI gateway service tokens"),
    ("/lock-status", "state backend"),
)
VALUES = {"project_name": "canary", "cloud_platform": "aws", "account_id": "acct1", "workspace_name": "ws1",
          "credential_name": "cred1", "repo_name": "repo1", "provider_name": "aws"}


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
        enc = deps.project_manager._cloud_account_mgr.encrypt_data
        await db.projects.insert_one({"project_name": "canary", "description": "", "secrets": {"PSEC": enc(CANARY)},
                                      "variables": {}, "members": [
                                          {"username": "viewer", "roles": ["project_viewer"]},
                                          {"username": "cloudviewer", "roles": ["project_cloud_account_viewer"]}]})
        await db.cloud_accounts.insert_many([
            {"project_name": "canary", "cloud_platform": "aws", "account_id": "acct1", "variables": {},
             "secrets": {"ASEC": enc(CANARY)},
             "auth_secrets": {"type": "key_pair", "access_key_id": enc(CANARY + "-ID"), "secret_access_key": enc(CANARY)}},
            {"project_name": "canary", "cloud_platform": "gcp", "account_id": "acct2", "variables": {}, "secrets": {},
             "credential_reference": "cred1"}])
        await db.credentials.insert_one({"project_name": "canary", "credential_name": "cred1", "credential_type": "gcp",
                                         "auth_secrets": {"type": "gcp_service_account",
                                                          "google_application_credentials": enc(CANARY + "-JSON")}})
        await db.workspaces.insert_one({"project_name": "canary", "name": "ws1", "variables": {},
                                        "secrets": {"WSEC": enc(CANARY)}, "cloud_account": "acct1",
                                        "cloud_platform": "aws", "github_repo_name": "repo1"})
        await db.github_repos.insert_one({"project_name": "canary", "repo_name": "repo1",
                                          "repo_url": "https://github.com/x/y", "token": enc(CANARY)})
        await db.users.insert_many([{"username": u, "org_roles": r, "projects": ["canary"]} for u, r in
                                    (("root", ["org_admin"]), ("viewer", []), ("cloudviewer", []))])
        return motor

    loop = asyncio.new_event_loop()
    motor = loop.run_until_complete(seed())
    real_db = deps.db_manager.db
    async def no_audit(*a, **k):  # refusals are audited; Loki is not part of this test
        return None
    with patch("app.deps.rbac._get_permissions", lambda: ROLES),             patch("app.audit_logger.AuditLogger.log_event", no_audit):
        yield Client(TestClient(app, raise_server_exceptions=False))
    deps.db_manager.db = real_db
    loop.run_until_complete(motor.drop_database(DB))
    motor.close()


class Client:
    """The test client runs each request in a new event loop, and a Motor client works only
    in the loop that first used it: each request gets its own connection."""

    def __init__(self, client):
        self.client = client

    def get(self, path, **kw):
        from app import deps
        conn = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
        deps.db_manager.db = conn[DB]
        try:
            return self.client.get(path, **kw)
        finally:
            conn.close()


def get_routes():
    from app.app import app
    for route in app.routes:
        if not isinstance(route, APIRoute) or "GET" not in route.methods or not route.path.startswith("/api/"):
            continue
        if any(s in route.path for s, _ in SKIP):
            continue
        params = re.findall(r"\{(\w+)\}", route.path)
        path = route.path
        for p in params:
            path = path.replace("{" + p + "}", VALUES.get(p, "x"))
        yield route.path, path


def as_user(username, org_roles):
    from app.app import app
    from app.auth_helpers import authenticate_http_user
    app.dependency_overrides[authenticate_http_user] = lambda: {"username": username, "org_roles": org_roles,
                                                                "projects": ["canary"], "token_type": "session"}


@pytest.mark.parametrize("username,org_roles", [("root", ["org_admin"]), ("viewer", []), ("cloudviewer", [])])
def test_no_get_route_returns_a_secret(client, username, org_roles):
    from app.app import app
    as_user(username, org_roles)
    leaked, called = [], 0
    try:
        import time
        for template, path in get_routes():
            t0 = time.time()
            if os.environ.get("CANARY_TIMES"):
                print(f"START {template}", flush=True)
            r = client.get(path, params={"q": "c", "query": "c"})
            if os.environ.get("CANARY_TIMES"):
                print(f"TIME {time.time() - t0:5.1f}s {r.status_code} {template}", flush=True)
            called += 1
            if CANARY in r.text:
                leaked.append(f"{template} ({r.status_code})")
    finally:
        app.dependency_overrides.clear()
    assert called > 40
    assert leaked == [], f"secrets returned to {username}: {leaked}"


def test_the_records_say_which_secrets_are_set(client):
    from app.app import app
    as_user("root", ["org_admin"])
    try:
        for path in ("/api/v1/projects/canary", "/api/v1/projects/canary/cloud_accounts",
                     "/api/v1/projects/canary/cloud_accounts/gcp/acct2", "/api/v1/projects/canary/credentials/cred1",
                     "/api/v1/projects/canary/workspaces/ws1", "/api/v1/projects/canary/workspaces",
                     "/api/v1/projects/canary/git_repos", "/api/v1/projects/canary/credentials"):
            r = client.get(path)
            assert r.status_code == 200, (path, r.status_code, r.text[:200])  # the record is really returned
        acct = client.get("/api/v1/projects/canary/cloud_accounts/aws/acct1").json()
        assert acct["auth_secrets"]["type"] == "key_pair" and acct["auth_secrets"]["secret_access_key"] == ""
        assert acct["auth_secrets_set"] == ["access_key_id", "secret_access_key"]
        assert acct["secrets"] == {"ASEC": ""} and acct["secrets_set"] == ["ASEC"]
        repo = client.get("/api/v1/projects/canary/git_repos/repo1").json()
        assert repo["token"] == "" and repo["token_set"] is True
    finally:
        app.dependency_overrides.clear()


def test_an_empty_secret_field_keeps_the_stored_secret():
    from app.redact import SECRET_AUTH_FIELDS, keep_existing_secrets
    stored = {"type": "key_pair", "access_key_id": "AKIA", "secret_access_key": "s3cret"}
    assert keep_existing_secrets({"type": "key_pair", "access_key_id": "AKIA2", "secret_access_key": ""},
                                 stored, SECRET_AUTH_FIELDS) == {"type": "key_pair", "access_key_id": "AKIA2",
                                                                 "secret_access_key": "s3cret"}
    # a different kind of credential keeps nothing
    assert keep_existing_secrets({"type": "external_certificate_authority", "certificate": ""}, stored,
                                 SECRET_AUTH_FIELDS) == {"type": "external_certificate_authority", "certificate": ""}
    # secret variables: empty keeps, a removed name is removed, a new value replaces
    assert keep_existing_secrets({"A": "", "C": "new"}, {"A": "a", "B": "b", "C": "c"}) == {"A": "a", "C": "new"}

