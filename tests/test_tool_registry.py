"""Shared AI tool registry: declarations are complete and every call is checked."""
import pytest

from app.tools import ANALYST_TOOL_ORDER, REGISTRY, ToolContext, listed_tools, run_tool
from app.tools.registry import tool
from app.rbac import RBAC
from tests.test_analyst_access import MEMBERS, FakeConfig, FakeDb, FakeProjects


class FakeQueryResult:
    def __init__(self, error=None):
        self.error, self.columns, self.rows, self.row_count, self.truncated = error, ["n"], [{"n": 1}], 1, False


class FakeSessions:
    def __init__(self):
        self.queries, self.connected, self.commands = [], [], []

    def get_connected_accounts(self, key):
        return []

    async def execute_query(self, key, sql):
        self.queries.append((key, sql))
        return FakeQueryResult()

    async def connect_account(self, **kw):
        self.connected.append(kw)
        return {"status": "connected"}

    async def exec_in_pod(self, key, cmd, timeout=30):
        self.commands.append(cmd)
        return {"output": "{}"}


class AccountProjects(FakeProjects):
    async def get_cloud_accounts_by_project_name(self, name):
        return {"alpha": (True, [{"account_id": "111", "cloud_platform": "aws"}]),
                "beta": (True, [{"account_id": "222", "cloud_platform": "gcp"}])}.get(name, (False, "none"))


def ctx(user="engineer", fixed="alpha", org_roles=None, sessions=None):
    return ToolContext(
        user=user, org_roles=org_roles or [], session_key="conv-9",
        project_manager=AccountProjects(MEMBERS), rbac=RBAC(FakeConfig()),
        session_manager=sessions or FakeSessions(), db=FakeDb({}),
        scope="project" if fixed else "org", fixed_project=fixed,
    )


# --- declarations ------------------------------------------------------------

def test_analyst_tools_are_all_registered_in_order():
    assert [s.name for s in listed_tools(ANALYST_TOOL_ORDER)] == ANALYST_TOOL_ORDER


@pytest.mark.parametrize("name", sorted(REGISTRY))
def test_every_tool_is_fully_declared(name):
    spec = REGISTRY[name]
    assert spec.description.strip()
    assert spec.parameters.get("type") == "object"
    for required in spec.parameters.get("required", []):
        assert required in spec.parameters.get("properties", {})
    if spec.takes_project:
        assert spec.permission, "a tool that reads a project must name the permission it needs"


def test_legacy_alias_is_not_offered_to_the_model():
    assert "list_cloud_accounts" in REGISTRY
    assert "list_cloud_accounts" not in [s.name for s in listed_tools()]


# --- run_tool ------------------------------------------------------------------

async def test_unknown_tool_and_bad_arguments_return_errors():
    assert "Unknown tool" in (await run_tool(ctx(), "no_such_tool", {}))["error"]
    assert "Invalid tool arguments" in (await run_tool(ctx(), "run_query", "{not json"))["error"]


async def test_a_crashing_tool_returns_an_error_instead_of_raising():
    @tool("test_crash", "Raises on purpose.")
    async def _crash(c, a):
        raise RuntimeError("boom")
    try:
        assert (await run_tool(ctx(), "test_crash", {}))["error"] == "test_crash failed: boom"
    finally:
        REGISTRY.pop("test_crash")


async def test_project_is_checked_before_the_handler_runs():
    called = []

    @tool("test_reader", "Reads a project.", permission=["project_workspace_execute"], takes_project=True)
    async def _reader(c, a):
        called.append(a["project_name"])
        return {"ok": True}
    try:
        assert "limited to project 'alpha'" in (await run_tool(ctx(), "test_reader", {"project_name": "beta"}))["error"]
        assert "do not have permission" in (await run_tool(ctx(user="analyst"), "test_reader", {}))["error"]
        assert await run_tool(ctx(), "test_reader", {}) == {"ok": True}
        assert called == ["alpha"]
    finally:
        REGISTRY.pop("test_reader")


# --- cloud tools ------------------------------------------------------------

async def test_sql_runs_in_the_callers_own_query_session():
    sessions = FakeSessions()
    r = await run_tool(ctx(sessions=sessions), "run_query", {"sql": "SELECT 1", "explanation": "x"})
    assert r["rows"] == [{"n": 1}] and sessions.queries == [("conv-9", "SELECT 1")]


async def test_connect_account_uses_the_chats_project():
    sessions = FakeSessions()
    await run_tool(ctx(sessions=sessions), "connect_account", {"platform": "AWS", "account_id": "111"})
    assert sessions.connected == [{"conversation_id": "conv-9", "platform": "aws", "account_id": "111", "project_name": "alpha"}]


async def test_org_chat_connects_only_accounts_in_the_users_projects():
    sessions = FakeSessions()
    c = ctx(fixed=None, sessions=sessions)
    assert "not found in any accessible project" in (await run_tool(c, "connect_account", {"platform": "gcp", "account_id": "222"}))["error"]
    await run_tool(c, "connect_account", {"platform": "aws", "account_id": "111"})
    assert sessions.connected[-1]["project_name"] == "alpha"
