"""Edits are recorded as what really changed; the org always keeps an admin; new users
always get a usable password; severity is stored with each event and filterable."""
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.audit_changes import dict_changes, field_changes, member_changes, value_changes
from app.audit_logger import AuditLogger, build_selector

ROLES = json.loads((__import__("pathlib").Path(__file__).resolve().parents[1]
                     / "app_config.default.json").read_text(encoding="utf-8"))["roles_and_permissions"]


@pytest.fixture(autouse=True)
def roles_config():
    with patch("app.deps.rbac._get_permissions", lambda: ROLES):
        yield


# --- the change helper --------------------------------------------------------------

def test_member_changes_name_who_and_what():
    before = [{"username": "a", "roles": ["project_viewer"]}, {"username": "b", "roles": ["project_admin"]}]
    after = [{"username": "a", "roles": ["project_admin"]}, {"username": "c", "roles": ["project_editor"]}]
    got = {(e, u): d["changes"][0] for e, u, d in member_changes(before, after)}
    assert got == {
        ("add_project_member", "c"): "as project_editor",
        ("remove_project_member", "b"): "had project_admin",
        ("change_project_member_roles", "a"): "project_viewer → project_admin",
    }


def test_unchanged_members_and_role_order_make_no_events():
    m = [{"username": "a", "roles": ["x", "y"]}]
    assert member_changes(m, [{"username": "a", "roles": ["y", "x"]}]) == []


def test_value_changes_never_return_values():
    out = value_changes({"A": "1", "B": "2", "C": "s3cret"}, {"A": "1", "B": "20", "D": "new-s3cret"})
    assert out == [("D", "added"), ("C", "removed"), ("B", "changed")]
    assert "s3cret" not in json.dumps(out)


def test_field_changes_show_old_and_new_and_hide_secrets():
    out = field_changes({"branch": "main", "token": "t1", "path": "a"},
                        {"branch": "release", "token": "t2", "path": "a", "unsent": None},
                        {"branch": "branch", "token": "token", "path": "path", "unsent": "unsent"},
                        secret_fields=["token"])
    assert out == ["branch: main → release", "token changed"]


def test_dict_changes_skip_maps_that_were_not_sent():
    assert dict_changes("variable", {"A": "1"}, None) == []
    assert dict_changes("variable", {"A": "1"}, {}) == ["variable A removed"]


# --- a project save -------------------------------------------------------------------

BEFORE = {"description": "d", "members": [{"username": "a", "roles": ["project_admin"]}],
          "variables": {"REGION": "eu"}, "secrets": {"DB": "old"}}


async def _save(body, before=BEFORE):
    from app.routes import projects
    from app.auth_helpers import authenticate_http_user
    app = FastAPI()
    app.include_router(projects.router)
    app.dependency_overrides[authenticate_http_user] = lambda: {"username": "admin@x.io", "org_roles": ["org_admin"]}
    log = AsyncMock()
    with patch.object(projects.project_manager, "get_project_details", AsyncMock(return_value=(True, before))), \
            patch.object(projects.project_manager, "update_project", AsyncMock(return_value=(True, "ok"))), \
            patch("app.routes.projects.project_manager.get_user_roles_by_project",
                  AsyncMock(return_value=(True, ["*"]))), \
            patch("app.deps.audit_logger.log_event", log):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.put("/api/v1/projects/p1/edit", json=body)
    return r, [(c.args, c.kwargs) for c in log.await_args_list]


async def test_saving_the_form_unchanged_records_nothing():
    r, calls = await _save({"description": "d", "members": BEFORE["members"],
                            "variables": {"REGION": "eu"}, "secrets": {"DB": "old"}})
    assert r.status_code == 200 and calls == []


async def test_a_save_records_one_event_per_real_change():
    _, calls = await _save({"description": "d", "members": BEFORE["members"] + [{"username": "b", "roles": ["project_viewer"]}],
                            "variables": {"REGION": "us"}, "secrets": {"DB": "new"}})
    got = sorted((a[0], a[3]) for a, _ in calls)
    assert got == [("add_project_member", "b"), ("change_project_secret", "DB"), ("change_project_variable", "REGION")]
    assert all(k["project_name"] == "p1" for _, k in calls)
    assert "new" not in json.dumps([k for _, k in calls])  # no secret value anywhere


# --- the org keeps an admin -------------------------------------------------------------

async def test_the_last_org_admin_cannot_lose_the_role():
    from app.routes import org
    with patch.object(org.db_manager, "find_documents",
                      AsyncMock(return_value=[{"username": "only@x.io", "org_roles": ["org_admin"]}])):
        with pytest.raises(HTTPException) as e:
            await org._refuse_if_no_org_admin_left({"only@x.io"})
        assert e.value.status_code == 400
        await org._refuse_if_no_org_admin_left({"someone-else@x.io"})  # fine


async def test_a_deactivated_admin_does_not_count():
    from app.routes import org
    users = [{"username": "a", "org_roles": ["org_admin"]}, {"username": "b", "org_roles": ["org_admin"], "active": False}]
    with patch.object(org.db_manager, "find_documents", AsyncMock(return_value=users)):
        with pytest.raises(HTTPException):
            await org._refuse_if_no_org_admin_left({"a"})


async def test_without_email_a_new_user_needs_a_password():
    from app.routes import org
    from app.auth_helpers import authenticate_http_user
    app = FastAPI()
    app.include_router(org.router)
    app.dependency_overrides[authenticate_http_user] = lambda: {"username": "admin@x.io", "org_roles": ["org_admin"]}
    create = AsyncMock(return_value=(True, "ok"))
    with patch.object(org.email_service, "enabled", False), patch.object(org.project_manager, "create_users", create):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/v1/org/users/add", json={"users": [{"username": "n@x.io"}]})
            ok = await c.post("/api/v1/org/users/add", json={"users": [{"username": "n@x.io", "password": "Long-pass-1"}]})
    assert r.status_code == 400 and "password" in r.json()["detail"]
    assert ok.status_code == 200 and create.await_count == 1


def test_generated_passwords_use_secrets():
    import app.managers.user_manager as um
    src = open(um.__file__, encoding="utf-8").read()
    assert "secrets.choice" in src and "random.choices" not in src


# --- severity ---------------------------------------------------------------------------

async def test_severity_is_stored_as_a_label():
    pushed = []

    class Loki:
        async def post(self, url, json=None, headers=None, timeout=None):
            pushed.append(json)

            class R:
                status_code = 204
                text = ""
            return R()
    a = AuditLogger(loki_url="http://loki")
    a._get_client = lambda: Loki()
    from app.audit_events import Outcome, Severity
    await a.log_event("delete_workspace", "u", "workspace", "w", "p", severity=Severity.WARNING)
    await a.log_event("create_workspace", "u", "workspace", "w", "p", severity=Severity.INFO)
    await a.log_event("create_workspace", "u", "workspace", "w", "p", severity=Severity.INFO, outcome=Outcome.DENIED)
    await a.log_event("create_workspace", "u", "workspace", "w", "p", severity=Severity.INFO, outcome=Outcome.FAILED)
    streams = [p["streams"][0]["stream"] for p in pushed]
    assert [s["severity"] for s in streams] == ["warning", "info", "warning", "error"]
    assert [s["outcome"] for s in streams] == ["success", "success", "denied", "failed"]
    await a.log_event("create_workspace", "u", "workspace", "w", "p", severity="info")  # not a Severity
    assert pushed[-1]["streams"][0]["stream"]["severity"] == "warning"


def test_severity_filter():
    assert 'severity="error"' in build_selector(severity="error")
    assert build_selector(severity="nonsense") is None
