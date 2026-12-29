"""List pages API (app/lists.py, GET /api/v1/lists/projects), and the older GET
/api/v1/projects, which scripts use, keeping its exact shape."""
import json
import os
import pathlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from motor.motor_asyncio import AsyncIOMotorClient
from unittest.mock import patch

ROLES = json.loads((pathlib.Path(__file__).resolve().parents[1] / "app_config.default.json")
                   .read_text(encoding="utf-8"))["roles_and_permissions"]
DB = "qubiva_lists_test"


def _ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).isoformat()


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
        await db.projects.insert_many([
            {"project_name": "alpha", "description": "Payments platform", "created_at": "2026-01-01", "updated_at": _ago(days=9),
             "members": []},
            {"project_name": "beta", "description": "Data (lake) team", "created_at": "2026-01-02", "updated_at": _ago(days=5),
             "members": [{"username": "viewer", "roles": ["project_viewer"]}]},
            {"project_name": "gamma", "description": "Sandbox", "created_at": "2026-01-03", "updated_at": _ago(days=1),
             "members": []},
        ])
        await db.cloud_accounts.insert_many([
            {"project_name": "alpha", "cloud_platform": "aws", "account_id": "a1"},
            {"project_name": "alpha", "cloud_platform": "aws", "account_id": "a2", "credential_reference": "shared-aws"},
            {"project_name": "beta", "cloud_platform": "gcp", "account_id": "b1"},
        ])
        await db.workspaces.insert_many([{"project_name": "alpha", "name": "w1", "github_repo_name": "infra"},
                                         {"project_name": "gamma", "name": "g1"}])
        await db.github_repos.insert_many([
            {"project_name": "alpha", "repo_name": "infra", "repo_url": "https://bot:REPO-SECRET-1@github.com/acme/infra",
             "branch": "main", "token": "REPO-SECRET-2"},
            {"project_name": "alpha", "repo_name": "old-stuff", "repo_url": "https://github.com/acme/old", "branch": ""},
            {"project_name": "alpha", "repo_name": "acme~bench", "repo_url": "https://github.com/acme/bench.git", "branch": "main"},
        ])
        # a scheduled custom benchmark names its repository by URL
        await db.schedules.insert_one({"schedule_id": "s1", "project_name": "alpha", "status": "enabled", "frequency": "rate(1 day)",
                                       "payload": {"run_type": "benchmark", "cloud_account": "a1",
                                                   "git_repo": "https://github.com/acme/bench.git"}})
        # beta: two accounts' worth of open alerts on one account (one Dashboard item), plus a review in alpha
        await db.alerts.insert_many([
            {"project_name": "beta", "cloud_platform": "gcp", "account_id": "b1", "status": "open", "created_at": _ago(hours=3)},
            {"project_name": "beta", "cloud_platform": "gcp", "account_id": "b1", "status": "open", "created_at": _ago(hours=2)},
            {"project_name": "alpha", "cloud_platform": "aws", "account_id": "a1", "status": "closed", "created_at": _ago(hours=2)},
        ])
        await db.credentials.insert_many([
            {"project_name": "alpha", "credential_name": "shared-aws", "credential_type": "aws",
             "auth_secrets": {"type": "key_pair", "access_key_id": "CRED-SECRET-1", "secret_access_key": "CRED-SECRET-2"}},
            {"project_name": "alpha", "credential_name": "spare-gcp", "credential_type": "gcp",
             "auth_secrets": {"type": "gcp_service_account", "google_application_credentials": "CRED-SECRET-3"}},
        ])
        await db.requests.insert_many([
            {"request_id": "r1", "request_type": "terraform_run", "project_name": "gamma", "workspace_name": "g1",
             "state": "completed", "requested_on": _ago(hours=1), "requested_by": "root"},
            {"request_id": "r2", "request_type": "terraform_run", "project_name": "alpha", "workspace_name": "w1",
             "state": "planned", "requested_on": _ago(hours=5), "requested_by": "root"},
        ])
        await db.users.insert_many([{"username": u, "org_roles": r, "projects": p} for u, r, p in
                                    (("root", ["org_admin"], []), ("viewer", [], ["beta"]))])
        return motor

    loop = asyncio.new_event_loop()
    motor = loop.run_until_complete(seed())
    real_db = deps.db_manager.db

    async def no_audit(*a, **k):
        return None
    with patch("app.deps.rbac._get_permissions", lambda: ROLES), patch("app.audit_logger.AuditLogger.log_event", no_audit):
        yield Client(TestClient(app, raise_server_exceptions=False))
    deps.db_manager.db = real_db
    loop.run_until_complete(motor.drop_database(DB))
    motor.close()


class Client:
    """Each request gets its own Motor connection (the test client runs a new event loop each time)."""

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


def as_user(username, org_roles, projects):
    from app.app import app
    from app.auth_helpers import authenticate_http_user
    app.dependency_overrides[authenticate_http_user] = lambda: {"username": username, "org_roles": org_roles,
                                                                "projects": projects, "token_type": "session"}


@pytest.fixture
def root():
    from app.app import app
    as_user("root", ["org_admin"], [])
    yield
    app.dependency_overrides.clear()


@pytest.fixture
def viewer():
    from app.app import app
    as_user("viewer", [], ["beta"])
    yield
    app.dependency_overrides.clear()


# --- the older endpoint scripts use: unchanged -----------------------------------------

def test_old_projects_endpoint_keeps_its_shape(client, root):
    body = client.get("/api/v1/projects").json()
    assert sorted(body) == ["alpha", "beta", "gamma"]           # a dict keyed by project name
    for details in body.values():
        assert sorted(details) == ["created_at", "description", "my_permissions", "updated_at"]
        assert isinstance(details["my_permissions"], list)
    assert body["beta"]["description"] == "Data (lake) team"


def test_old_projects_endpoint_for_a_member(client, viewer):
    body = client.get("/api/v1/projects").json()
    assert list(body) == ["beta"] and "project_get" in body["beta"]["my_permissions"]


# --- the list ----------------------------------------------------------------------------

def test_projects_list_counts_and_problems_first(client, root):
    d = client.get("/api/v1/lists/projects").json()
    assert d["total"] == 3 and d["sort"] == "attention" and d["chip"] == "all"
    by = {i["project"]: i for i in d["items"]}
    assert by["alpha"]["accounts"] == 2 and by["alpha"]["workspaces"] == 1
    assert by["beta"]["attention"] == 1        # open alerts on one account: one item, as on the Dashboard
    assert by["alpha"]["attention"] == 1       # a plan waiting for review
    assert by["gamma"]["attention"] == 0
    assert [i["project"] for i in d["items"]] == ["alpha", "beta", "gamma"]   # problems first, then by name
    assert all("last_run" not in i for i in d["items"])      # runs belong to accounts and workspaces, not here
    assert d["can_create"] is True
    assert by["alpha"]["roles"] == ["Org admin"] and by["alpha"]["can"] == {"edit": True, "delete": True}
    assert d["chips"] == {"all": 3, "attention": 2, "member": 0}


def test_search_matches_name_or_description_as_plain_text(client, root):
    assert [i["project"] for i in client.get("/api/v1/lists/projects", params={"q": "PAY"}).json()["items"]] == ["alpha"]
    assert [i["project"] for i in client.get("/api/v1/lists/projects", params={"q": "(lake)"}).json()["items"]] == ["beta"]
    none = client.get("/api/v1/lists/projects", params={"q": ".*"}).json()     # not a pattern
    assert none["total"] == 0 and none["items"] == []


def test_chips_sorting_and_paging(client, root):
    d = client.get("/api/v1/lists/projects", params={"chip": "attention"}).json()
    assert sorted(i["project"] for i in d["items"]) == ["alpha", "beta"] and d["total"] == 2
    assert [i["project"] for i in client.get("/api/v1/lists/projects", params={"sort": "name"}).json()["items"]] == \
        ["alpha", "beta", "gamma"]
    assert client.get("/api/v1/lists/projects", params={"sort": "accounts"}).json()["items"][0]["project"] == "alpha"
    page = client.get("/api/v1/lists/projects", params={"size": 25, "page": 9}).json()
    assert page["page"] == 1 and page["pages"] == 1 and len(page["items"]) == 3     # past the end: the last page
    odd = client.get("/api/v1/lists/projects", params={"size": 7, "sort": "nonsense", "chip": "nope"}).json()
    assert odd["size"] == 50 and odd["sort"] == "attention" and odd["chip"] == "all"


def test_a_member_sees_only_their_projects_and_what_their_role_allows(client, viewer):
    d = client.get("/api/v1/lists/projects").json()
    assert [i["project"] for i in d["items"]] == ["beta"] and "member" not in d["chips"]
    beta = d["items"][0]
    # project_viewer: the project itself, not its accounts, workspaces or runs
    assert beta["accounts"] is None and beta["workspaces"] is None
    assert beta["roles"] == ["Viewer"] and beta["can"] == {"edit": False, "delete": False}
    assert d["can_create"] is False       # the empty list then says how to be added, not "no projects"


def test_attention_counts_match_the_project_dashboard(client, root):
    listed = {i["project"]: i["attention"] for i in client.get("/api/v1/lists/projects").json()["items"]}
    for p in ("alpha", "beta", "gamma"):
        home = client.get("/api/v1/home", params={"scope": p}).json()
        assert listed[p] == len(home["sections"]["attention"]["items"]), p


# --- cloud accounts ------------------------------------------------------------------------

def test_old_cloud_accounts_endpoint_unchanged(client, root):
    body = client.get("/api/v1/projects/alpha/cloud_accounts").json()
    assert isinstance(body, list) and sorted(a["account_id"] for a in body) == ["a1", "a2"]


def test_cloud_accounts_list(client, root):
    d = client.get("/api/v1/lists/projects/alpha/cloud_accounts").json()
    assert d["detailed"] is True and d["total"] == 2 and d["chips"]["aws"] == 2 and d["chips"]["gcp"] == 0
    assert sorted(a["account"] for a in d["items"]) == ["a1", "a2"]
    a1 = [a for a in d["items"] if a["account"] == "a1"][0]
    assert a1["inventory"]["status"] == "never" and a1["alerts"]["open"] == 0 and "attention" in a1
    assert d["can"] == {"add": True, "edit": True, "delete": True}
    assert client.get("/api/v1/lists/projects/alpha/cloud_accounts", params={"q": "A2"}).json()["total"] == 1
    assert client.get("/api/v1/lists/projects/alpha/cloud_accounts", params={"chip": "gcp"}).json()["total"] == 0
    beta = client.get("/api/v1/lists/projects/beta/cloud_accounts").json()
    assert beta["items"][0]["alerts"]["open"] == 2 and beta["items"][0]["attention"] == 1 and beta["chips"]["attention"] == 1


def test_cloud_accounts_list_for_a_viewer(client, viewer):
    d = client.get("/api/v1/lists/projects/beta/cloud_accounts").json()
    # project_viewer: the accounts, not their status, and no changes
    assert d["detailed"] is False and [a["account"] for a in d["items"]] == ["b1"] and "inventory" not in d["items"][0]
    assert d["can"] == {"add": False, "edit": False, "delete": False} and "attention" not in d["chips"]
    assert client.get("/api/v1/lists/projects/alpha/cloud_accounts").status_code in (403, 404)   # not their project


def test_project_page_and_list_show_the_same_account_rows(client, root):
    overview = client.get("/api/v1/projects/alpha/overview").json()
    listed = client.get("/api/v1/lists/projects/alpha/cloud_accounts").json()     # its default order
    assert overview["accounts"] == listed["items"][:10] and overview["accounts_total"] == listed["total"]


# --- workspaces ----------------------------------------------------------------------------

def test_old_workspaces_endpoint_unchanged(client, root):
    body = client.get("/api/v1/projects/alpha/workspaces").json()
    assert isinstance(body, list) and [w["name"] for w in body] == ["w1"]


def test_workspaces_list(client, root):
    d = client.get("/api/v1/lists/projects/alpha/workspaces").json()
    assert d["runs_visible"] is True and d["total"] == 1 and d["can"] == {"add": True, "edit": True, "delete": True}
    w1 = d["items"][0]
    assert w1["workspace"] == "w1" and w1["last_run"]["waiting"] is True and w1["attention"] == 1   # a plan waits for review
    assert d["chips"] == {"all": 1, "attention": 1} and d["engine"]
    assert client.get("/api/v1/lists/projects/alpha/workspaces", params={"q": "nope"}).json()["total"] == 0
    g = client.get("/api/v1/lists/projects/gamma/workspaces").json()["items"][0]
    assert g["last_run"]["status"] == "ok" and g["attention"] == 0


def test_workspaces_list_for_a_viewer(client, viewer):
    d = client.get("/api/v1/lists/projects/beta/workspaces").json()
    assert d["runs_visible"] is False and d["items"] == [] and "attention" not in d["chips"]
    assert d["can"] == {"add": False, "edit": False, "delete": False}


def test_project_page_and_list_show_the_same_workspace_rows(client, root):
    overview = client.get("/api/v1/projects/alpha/overview").json()
    listed = client.get("/api/v1/lists/projects/alpha/workspaces").json()
    assert overview["workspaces"] == listed["items"][:10] and overview["workspaces_total"] == listed["total"]
    assert overview["runs_visible"] is True and overview["repositories_total"] == 3
    assert [r["repository"] for r in overview["repositories"]] == ["acme~bench", "infra", "old-stuff"]   # used first


def test_project_page_preview_is_the_first_ten_most_to_look_at_first():
    from app.lists import PREVIEW, preview
    rows = [{"account": f"acct{i:02d}", "attention": 0} for i in range(25)] + [{"account": "zz-broken", "attention": 2},
                                                                              {"account": "mm-stale", "attention": 1}]
    shown, total = preview(rows, "account")
    assert total == 27 and len(shown) == PREVIEW == 10
    assert [r["account"] for r in shown[:3]] == ["zz-broken", "mm-stale", "acct00"]


# --- repositories --------------------------------------------------------------------------

def test_repositories_list_never_returns_secrets(client, root):
    r = client.get("/api/v1/lists/projects/alpha/git_repos")
    assert "REPO-SECRET" not in r.text
    d = r.json()
    by = {x["repository"]: x for x in d["items"]}
    infra = by["infra"]
    assert infra["url"] == "https://github.com/acme/infra" and "token" not in infra
    assert infra["used_by"] == 1 and infra["schedules"] == 0 and infra["workspaces_url"].endswith("/workspaces?q=infra")
    # used only by a scheduled custom benchmark: used, not "unused"
    assert by["acme~bench"]["used_by"] == 0 and by["acme~bench"]["schedules"] == 1
    assert d["chips"] == {"all": 3, "unused": 1} and d["can"] == {"add": True, "edit": True, "delete": True}
    assert [x["repository"] for x in client.get("/api/v1/lists/projects/alpha/git_repos", params={"chip": "unused"}).json()["items"]] == ["old-stuff"]
    assert client.get("/api/v1/lists/projects/alpha/git_repos", params={"q": "acme/old"}).json()["total"] == 1


def test_repositories_list_for_a_viewer(client, viewer):
    d = client.get("/api/v1/lists/projects/beta/git_repos").json()
    assert d["items"] == [] and d["can"] == {"add": False, "edit": False, "delete": False}


# --- credentials ---------------------------------------------------------------------------

def test_credentials_list_never_returns_secrets(client, root):
    r = client.get("/api/v1/lists/projects/alpha/credentials")
    assert r.status_code == 200 and "CRED-SECRET" not in r.text
    d = r.json()
    assert [(c["credential"], c["cloud"], c["kind"], c["used_by"]) for c in d["items"]] == [
        ("shared-aws", "AWS", "Access key pair", ["a2"]), ("spare-gcp", "GCP", "Service account", [])]
    assert d["chips"] == {"all": 2, "unused": 1, "aws": 1, "azure": 0, "gcp": 1}
    assert [c["credential"] for c in client.get("/api/v1/lists/projects/alpha/credentials",
                                                params={"q": "a2"}).json()["items"]] == ["shared-aws"]   # by the account using it
    overview = client.get("/api/v1/projects/alpha/overview").json()
    assert overview["credentials"] == {"total": 2, "by_cloud": {"AWS": 1, "GCP": 1}}


def test_credentials_list_needs_credential_read(client, viewer):
    # a project viewer may not see credentials at all, as with GET /api/v1/projects/{p}/credentials
    assert client.get("/api/v1/lists/projects/beta/credentials").status_code == 403


def test_repo_name_from_url():
    from app.lists import repo_name_from_url
    assert repo_name_from_url("https://github.com/acme/infra.git") == "acme~infra"
    assert repo_name_from_url("https://github.com/acme/infra/") == "acme~infra"
    assert repo_name_from_url("") == ""
