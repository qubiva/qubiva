"""MCP server: protocol basics, tool visibility, permissions, read-only tokens, audit."""
import json

import pytest

from app.mcp_server import McpServer, SUPPORTED_VERSIONS, query_session_key, visible_tools
from app.rbac import RBAC
from app.routes.mcp import _origin_allowed, _public_base_url
from app.tools import REGISTRY
from starlette.requests import Request
from tests.test_analyst_access import MEMBERS, FakeConfig, FakeDb
from tests.test_tool_registry import AccountProjects, FakeSessions


class Audit:
    def __init__(self):
        self.events = []

    async def log_event(self, action, user, target_type, target_id="", project_name="", details=None,
                        severity=None, outcome=None, ip=""):
        self.events.append((action, user, target_id, project_name, details, severity, outcome))


class Deps:
    def __init__(self):
        self.project_manager = AccountProjects(MEMBERS)
        self.rbac = RBAC(FakeConfig())
        self.session_manager = FakeSessions()
        self.session_manager.core_v1 = object()
        self.schema_registry = None
        self.request_tracker = None
        self.logstreamer = None
        self.audit_logger = Audit()
        self.db_manager = FakeDb({})
        self.release_version = "v-test"

        class Config:
            @staticmethod
            def get_config(*keys):
                return {}
        self.ConfigManager = Config


USER = {"username": "engineer", "org_roles": [], "read_only": False}
READ_ONLY = {**USER, "read_only": True}


async def rpc(server, method, params=None, user=USER, msg_id=1, session=None):
    msg = {"jsonrpc": "2.0", "method": method, "id": msg_id}
    if params is not None:
        msg["params"] = params
    return await server.handle(msg, user, session, "https://q.example.com")


async def test_initialize_negotiates_version_and_issues_a_session():
    reply, session = await rpc(McpServer(Deps()), "initialize",
                               {"protocolVersion": "2025-06-18", "clientInfo": {"name": "example-client"}})
    result = reply["result"]
    assert result["protocolVersion"] == "2025-06-18" and result["serverInfo"]["name"] == "qubiva"
    assert "tools" in result["capabilities"] and session
    reply, _ = await rpc(McpServer(Deps()), "initialize", {"protocolVersion": "1999-01-01"})
    assert reply["result"]["protocolVersion"] == SUPPORTED_VERSIONS[0]


async def test_notifications_get_no_reply_and_unknown_methods_an_error():
    server = McpServer(Deps())
    assert await server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, USER, None, "") == (None, None)
    reply, _ = await rpc(server, "resources/list")
    assert reply["error"]["code"] == -32601
    reply, _ = await server.handle({"method": "ping", "id": 1}, USER, None, "")
    assert reply["error"]["code"] == -32600


def test_tools_carry_schema_and_honest_annotations():
    tools = {t["name"]: t for t in visible_tools(read_only=False)}
    assert "list_cloud_accounts" not in tools  # legacy alias stays hidden
    assert tools["get_inventory_summary"]["annotations"]["readOnlyHint"] is True
    assert tools["start_plan"]["annotations"]["readOnlyHint"] is False
    assert all(t["annotations"]["destructiveHint"] is False for t in tools.values())
    assert all(t["inputSchema"]["type"] == "object" for t in tools.values())


def test_read_only_tokens_do_not_see_tools_that_start_things():
    names = {t["name"] for t in visible_tools(read_only=True)}
    writes = {n for n, s in REGISTRY.items() if s.writes}
    assert writes and not (names & writes)


async def test_read_only_tokens_cannot_call_write_tools_even_by_name():
    deps = Deps()
    reply, _ = await rpc(McpServer(deps), "tools/call",
                         {"name": "start_plan", "arguments": {"project_name": "alpha", "workspace_name": "prod"}},
                         user=READ_ONLY)
    payload = json.loads(reply["result"]["content"][0]["text"])
    assert reply["result"]["isError"] is True and "read-only" in payload["error"]


async def test_tool_calls_use_the_users_permissions_and_are_audited():
    deps = Deps()
    server = McpServer(deps)
    # beta: engineer is not a member
    reply, _ = await rpc(server, "tools/call", {"name": "get_project_members", "arguments": {"project_name": "beta"}})
    assert reply["result"]["isError"] is True and "not found or not accessible" in reply["result"]["structuredContent"]["error"]
    reply, _ = await rpc(server, "tools/call", {"name": "list_available_accounts", "arguments": {}})
    assert reply["result"]["isError"] is False
    assert {a["project_name"] for a in reply["result"]["structuredContent"]["accounts"]} == {"alpha"}
    assert [e[0] for e in deps.audit_logger.events] == ["ai_tool_call", "ai_tool_call"]
    assert deps.audit_logger.events[0][2:4] == ("get_project_members", "beta")
    # the refused call is recorded as refused (a warning), the other as done
    assert [e[6].value for e in deps.audit_logger.events] == ["denied", "success"]
    assert deps.audit_logger.events[0][4]["via"] == "MCP (test-client)" or deps.audit_logger.events[0][4]["via"].startswith("MCP")


async def test_live_sql_needs_the_analyst_permission():
    # 'viewer'-like user in alpha without analyst role
    members = {**MEMBERS, "alpha": {**MEMBERS["alpha"], "dev": ["project_editor"]}}
    deps = Deps()
    deps.project_manager = AccountProjects(members)

    async def status(key):
        return "ready"
    deps.session_manager.get_session_status = status
    reply, _ = await rpc(McpServer(deps), "tools/call",
                         {"name": "connect_account", "arguments": {"platform": "aws", "account_id": "111"}},
                         user={"username": "dev", "org_roles": []})
    assert "analyst permission" in reply["result"]["structuredContent"]["error"]
    assert deps.session_manager.connected == []


async def test_a_cold_query_engine_says_to_retry():
    deps = Deps()

    async def status(key):
        return "starting"
    deps.session_manager.get_session_status = status
    deps.ConfigManager.get_config = staticmethod(lambda *k: {"max_session_wait_seconds": 0})
    reply, _ = await rpc(McpServer(deps), "tools/call", {"name": "run_query", "arguments": {"sql": "SELECT 1"}})
    content = reply["result"]["structuredContent"]
    assert "starting" in content["error"] and content["retry_after_seconds"] == 30


def test_one_query_pod_per_user():
    assert query_session_key("a@x.com") == query_session_key("a@x.com") != query_session_key("b@x.com")


@pytest.mark.parametrize("origin, host, ok", [
    (None, "q.example.com", True),                      # non-browser client
    ("https://q.example.com", "q.example.com", True),
    ("https://evil.example.net", "q.example.com", False),
    ("http://localhost:8080", "localhost:8080", True),
])
def test_browser_origins_must_be_this_server(monkeypatch, origin, host, ok):
    import app.deps as deps
    monkeypatch.setattr(deps, "get_app_base_url", lambda: None)
    headers = [(b"host", host.encode())] + ([(b"origin", origin.encode())] if origin else [])
    req = Request({"type": "http", "method": "POST", "path": "/mcp", "query_string": b"", "headers": headers})
    assert _origin_allowed(req) is ok


def _request(host, extra=()):
    headers = [(b"host", host.encode())] + list(extra)
    return Request({"type": "http", "scheme": "http", "method": "POST", "path": "/mcp", "query_string": b"",
                    "headers": headers, "server": (host, 80)})


def test_public_url_setting_wins_over_request_headers(monkeypatch):
    import app.deps as deps
    monkeypatch.setattr(deps, "get_app_base_url", lambda: None)
    assert _public_base_url(_request("10.0.0.5:8080")) == "http://10.0.0.5:8080"
    proxied = _request("qubiva:80", [(b"x-forwarded-proto", b"https"), (b"x-forwarded-host", b"q.acme.com")])
    assert _public_base_url(proxied) == "https://q.acme.com"
    monkeypatch.setattr(deps, "get_app_base_url", lambda: "https://qubiva.acme.com")
    assert _public_base_url(_request("10.0.0.5:8080")) == "https://qubiva.acme.com"
    # a browser on the public address is allowed even if the proxy rewrote Host
    assert _origin_allowed(_request("qubiva:80", [(b"origin", b"https://qubiva.acme.com")])) is True


# --- on/off switch -------------------------------------------------------------

@pytest.mark.parametrize("deployment, admin, expected", [
    (True, True, True), (True, False, False), (False, True, False), (False, False, False),
])
def test_mcp_is_on_only_when_deployment_and_admin_allow_it(monkeypatch, deployment, admin, expected):
    import app.deps as deps
    monkeypatch.setattr(deps.ConfigManager, "get_config", staticmethod(lambda *k: {"enabled": deployment} if k == ("mcp",) else {}))
    monkeypatch.setattr(deps, "_mcp_admin_enabled", admin)
    assert deps.mcp_enabled() is expected


async def test_only_org_admins_change_the_switch_and_changes_are_audited(monkeypatch):
    from fastapi import HTTPException
    import app.deps as deps
    from app.routes.mcp import McpSetting, set_mcp_setting
    saved, audit = [], Audit()
    monkeypatch.setattr(deps, "mcp_deployment_enabled", lambda: True)

    async def save(enabled, by):
        saved.append((enabled, by))
    monkeypatch.setattr(deps, "save_mcp_setting", save)
    monkeypatch.setattr(deps, "audit_logger", audit, raising=False)
    with pytest.raises(HTTPException) as err:
        await set_mcp_setting(McpSetting(enabled=False), {"username": "engineer", "org_roles": []})
    assert err.value.status_code == 403 and saved == []
    assert await set_mcp_setting(McpSetting(enabled=False), {"username": "boss", "org_roles": ["org_admin"]}) == {"enabled": False}
    assert saved == [(False, "boss")]
    # the refused attempt and the change, both as the route's own event
    assert [(e[0], e[6].value) for e in audit.events] == [("update_mcp_setting", "denied"), ("update_mcp_setting", "success")]
    monkeypatch.setattr(deps, "mcp_deployment_enabled", lambda: False)
    with pytest.raises(HTTPException) as err:
        await set_mcp_setting(McpSetting(enabled=True), {"username": "boss", "org_roles": ["org_admin"]})
    assert err.value.status_code == 409


def test_warm_pool_only_while_something_uses_it(monkeypatch):
    import app.deps as deps
    monkeypatch.setattr(deps, "is_analyst_ready", lambda: False)
    monkeypatch.setattr(deps, "mcp_enabled", lambda: True)
    monkeypatch.setattr(deps, "_last_mcp_use", 0.0)
    assert deps.query_pool_wanted() is False
    deps.mark_mcp_used()
    assert deps.query_pool_wanted() is True
    monkeypatch.setattr(deps, "mcp_enabled", lambda: False)
    assert deps.query_pool_wanted() is False
