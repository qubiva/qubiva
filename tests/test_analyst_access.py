"""Cloud Analyst tools only read projects the user may see, with REST API rules."""
import json
from pathlib import Path

from app.access import has_project_permission
from app.chat_manager import ChatManager
from app.llm.base_provider import LLMToolCall
from app.managers.project_crud_manager import NOT_A_MEMBER
from app.rbac import RBAC

ROLES = json.loads(
    (Path(__file__).resolve().parent.parent / "app_config.default.json").read_text()
)["roles_and_permissions"]


class FakeConfig:
    def get_config(self, key):
        return ROLES if key == "roles_and_permissions" else None


class FakeProjects:
    """Project membership: {project: {username: [roles]}}."""

    def __init__(self, members):
        self.members = members
        self.calls = []

    async def get_user_roles_by_project(self, username, project_name, is_org_user=False):
        project = self.members.get(project_name)
        if project is None:
            return False, "Project not found"
        if username in project:
            return True, project[username]
        if is_org_user:
            return True, ["*"]
        return False, NOT_A_MEMBER

    async def get_project_details_for_projects(self, username, project_names=None, is_org_user=False):
        names = [p for p, m in self.members.items() if is_org_user or username in m]
        return True, {p: {} for p in names}

    async def list_workspaces(self, project):
        self.calls.append(("list_workspaces", project))
        return True, [{"name": f"{project}-ws"}]

    async def get_project_members(self, project):
        self.calls.append(("get_project_members", project))
        return True, list(self.members.get(project, {}))


class FakeDb:
    def __init__(self, users):
        self.users = users

    async def find_document(self, collection, query):
        if collection == "users":
            return self.users.get(query.get("username"))
        return None


class FakeSessions:
    def get_connected_accounts(self, conversation_id):
        return []


class FakeTracker:
    def __init__(self, requests):
        self.requests = requests

    async def list_requests(self, project_name, request_type=None, page=1, page_size=15, **kw):
        runs = [r for r in self.requests.values() if r["project_name"] == project_name]
        return True, {"runs": runs, "total": len(runs), "page": 1, "total_pages": 1}

    async def get_request_details(self, request_id):
        r = self.requests.get(request_id)
        return (True, r) if r else (False, "Request not found")


class FakeLogs:
    async def get_full_logs(self, request_id):
        return f"logs of {request_id}"


MEMBERS = {
    "alpha": {
        "analyst": ["project_analyst_user"],
        "engineer": ["project_analyst_user", "project_editor"],
    },
    "beta": {
        "owner": ["project_admin"],
    },
}
REQUESTS = {
    "req-a": {"request_id": "req-a", "project_name": "alpha"},
    "req-b": {"request_id": "req-b", "project_name": "beta"},
}


def make_manager():
    projects = FakeProjects(MEMBERS)
    m = ChatManager.__new__(ChatManager)
    m.db = FakeDb({})
    m.session_manager = FakeSessions()
    m.project_manager = projects
    m.rbac = RBAC(FakeConfig())
    m.request_tracker = FakeTracker(REQUESTS)
    m.log_streamer = FakeLogs()
    m.audit_logger = None
    return m, projects


def conv(user, project="alpha", scope="project"):
    return {"user": user, "project_name": project, "scope": scope}


async def call(m, c, name, org_roles=None, **args):
    return await m._execute_tool("conv-1", c, LLMToolCall(id="t1", name=name, arguments=args), org_roles)


async def check(projects, user, project, perms, org_roles=None):
    return await has_project_permission(projects, RBAC(FakeConfig()), user, org_roles, project, perms)


# --- shared permission check ------------------------------------------------

async def test_project_member_with_analyst_role_has_analyst_access():
    assert await check(FakeProjects(MEMBERS), "analyst", "alpha", ["project_analyst_use"])


async def test_non_member_has_no_access():
    assert not await check(FakeProjects(MEMBERS), "analyst", "beta", ["project_analyst_use"])
    assert not await check(FakeProjects(MEMBERS), "analyst", "beta", ["project_get"])


async def test_unknown_project_has_no_access():
    assert not await check(FakeProjects(MEMBERS), "analyst", "nope", ["project_get"])


async def test_members_always_get_project_get():
    assert await check(FakeProjects(MEMBERS), "analyst", "alpha", ["project_get"])


async def test_org_admin_has_access_everywhere():
    assert await check(FakeProjects(MEMBERS), "boss", "beta", ["project_workspace_execute"], ["org_admin"])


async def test_org_analyst_role_grants_analyst_use():
    assert await check(FakeProjects(MEMBERS), "auditor", "beta", ["project_analyst_use"], ["org_analyst_user"])


# --- project and account chats stay in their own project --------------------

async def test_own_project_is_allowed():
    m, projects = make_manager()
    result = await call(m, conv("analyst"), "list_project_workspaces")
    assert result["workspaces"][0]["workspace_name"] == "alpha-ws"


async def test_other_project_is_refused_without_reading_it():
    m, projects = make_manager()
    for tool in ("list_project_workspaces", "get_project_members", "get_request_history"):
        result = await call(m, conv("engineer"), tool, project_name="beta")
        assert "error" in result and "limited to project 'alpha'" in result["error"]
    assert ("list_workspaces", "beta") not in projects.calls
    assert ("get_project_members", "beta") not in projects.calls


async def test_account_chat_is_limited_like_project_chat():
    m, _ = make_manager()
    result = await call(m, conv("engineer", scope="account"), "get_project_members", project_name="beta")
    assert "limited to project 'alpha'" in result["error"]


# --- the user also needs the REST endpoint's permission ---------------------

async def test_run_history_needs_execute_permission_like_the_api():
    m, _ = make_manager()
    denied = await call(m, conv("analyst"), "get_request_history")
    assert "do not have permission" in denied["error"]
    allowed = await call(m, conv("engineer"), "get_request_history")
    assert [r["request_id"] for r in allowed["requests"]] == ["req-a"]


async def test_logs_of_another_projects_request_are_refused():
    m, _ = make_manager()
    result = await call(m, conv("engineer"), "get_request_logs", request_id="req-b")
    assert result == {"error": "Request not found in the specified project"}
    ok = await call(m, conv("engineer"), "get_request_logs", request_id="req-a")
    assert ok["logs"] == "logs of req-a"


async def test_logs_are_refused_when_ownership_cannot_be_checked():
    m, _ = make_manager()

    async def broken(request_id):
        raise RuntimeError("db down")
    m.request_tracker.get_request_details = broken
    result = await call(m, conv("engineer"), "get_request_logs", request_id="req-a")
    assert "error" in result and "logs" not in result


# --- org chats: only projects where the user has analyst access -------------

async def test_org_chat_refuses_projects_the_user_is_not_in():
    m, projects = make_manager()
    m.db = FakeDb({"engineer": {"org_roles": ["org_analyst_user"]}})
    c = conv("engineer", project=None, scope="org")

    ok = await call(m, c, "list_project_workspaces", ["org_analyst_user"], project_name="alpha")
    assert ok["workspaces"][0]["workspace_name"] == "alpha-ws"

    result = await call(m, c, "list_project_workspaces", ["org_analyst_user"], project_name="beta")
    assert "not found or not accessible" in result["error"]
    assert ("list_workspaces", "beta") not in projects.calls


async def test_org_admin_org_chat_can_read_any_project():
    m, _ = make_manager()
    m.db = FakeDb({"boss": {"org_roles": ["org_admin"]}})
    c = conv("boss", project=None, scope="org")
    result = await call(m, c, "get_request_history", ["org_admin"], project_name="beta")
    assert [r["request_id"] for r in result["requests"]] == ["req-b"]
