"""Workspace run endpoints: run list, plan output, approve, reject and cancel need project access."""
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from app.rbac import RBAC
from app.routes import run_actions, workspaces
from tests.test_analyst_access import FakeConfig, FakeProjects

MEMBERS = {
    "gcptest": {"priya": ["project_admin"], "raj": ["project_workspace_deployment_manager"],
                "viewer": ["project_workspace_viewer"]},
    "sandbox": {"bob": ["project_admin"]},
}


class Projects(FakeProjects):
    async def get_project_details(self, project_name):
        return (True, {}) if project_name in self.members else (False, "Project not found")


class Tracker:
    def __init__(self):
        self.runs = {
            "run-1": {"request_id": "run-1", "project_name": "gcptest", "workspace_name": "prod",
                      "state": "queued", "plan_output": "secret plan", "requested_by": "priya",
                      "requested_on": "2026-12-26"},
        }
        self.cancelled = []
        self.db_manager = self

    async def find_document(self, collection, query):
        return self.runs.get(query.get("request_id"))

    async def get_request_details(self, request_id):
        r = self.runs.get(request_id)
        return (True, r) if r else (False, "not found")

    async def list_requests(self, project_name, request_type, page, page_size, custom_filter=None):
        runs = [r for r in self.runs.values() if r["project_name"] == project_name]
        return True, {"runs": runs, "total": len(runs), "page": 1, "page_size": page_size, "total_pages": 1}

    async def update_request_state(self, request_id, state):
        self.cancelled.append(request_id)


@pytest.fixture
def env():
    projects, rbac = Projects(MEMBERS), RBAC(FakeConfig())
    with patch("app.decorators.project_manager", projects), patch("app.decorators.rbac", rbac), \
            patch.object(run_actions, "project_manager", projects), patch.object(run_actions, "rbac", rbac):
        yield Tracker()


def user(name, org_roles=None):
    return {"username": name, "projects": [], "org_roles": org_roles or []}


async def forbidden(coro):
    with pytest.raises(HTTPException) as e:
        await coro
    return e.value.status_code


async def runs(tracker, who, project="gcptest"):
    return await workspaces.get_terraform_runs(project_name=project, workspace_name="prod", page=1,
                                               page_size=10, user=who, tracker=tracker)


async def plan(tracker, who, project="gcptest"):
    return await run_actions.get_plan_output(project_name=project, workspace_name="prod",
                                             request_id="run-1", user=who, tracker=tracker)


async def cancel(tracker, who, project="gcptest", workspace="prod"):
    return await run_actions.cancel_queued_run(project_name=project, workspace_name=workspace,
                                               request_id="run-1", tracker=tracker, user=who)


# --- non-members are blocked ------------------------------------------------

async def test_non_member_cannot_list_runs(env):
    assert await forbidden(runs(env, user("bob"))) == 403


async def test_non_member_cannot_read_plan_output(env):
    assert await forbidden(plan(env, user("bob"))) == 403


async def test_non_member_cannot_cancel(env):
    assert await forbidden(cancel(env, user("bob"))) == 403
    assert env.cancelled == []


async def test_admin_elsewhere_cannot_cancel_through_their_own_project(env):
    # bob is admin of sandbox, but run-1 belongs to gcptest
    assert await forbidden(cancel(env, user("bob"), project="sandbox")) == 404
    assert env.cancelled == []


# --- members with the right role are allowed --------------------------------

async def test_workspace_viewer_can_list_runs_but_not_read_plan(env):
    result = await runs(env, user("viewer"))
    assert result["runs"][0]["request_id"] == "run-1"
    assert await forbidden(plan(env, user("viewer"))) == 403


async def test_project_admin_can_read_plan_and_cancel(env):
    assert (await plan(env, user("priya")))["plan_output"] == "secret plan"
    await cancel(env, user("priya"))
    assert env.cancelled == ["run-1"]


async def test_deployment_manager_can_cancel(env):
    await cancel(env, user("raj"))
    assert env.cancelled == ["run-1"]


async def test_org_admin_can_do_everything(env):
    boss = user("boss", ["org_admin"])
    assert (await runs(env, boss))["runs"]
    assert (await plan(env, boss))["plan_output"] == "secret plan"


async def test_approve_and_reject_use_the_same_check(env):
    await run_actions._require_workspace_execute(user("raj"), "gcptest")
    await run_actions._require_workspace_execute(user("priya"), "gcptest")
    assert await forbidden(run_actions._require_workspace_execute(user("bob"), "gcptest")) == 403
    assert await forbidden(run_actions._require_workspace_execute(user("viewer"), "gcptest")) == 403


# --- status codes from the shared @permissions check ------------------------

async def test_unknown_project_is_404(env):
    assert await forbidden(runs(env, user("priya"), project="nope")) == 404


async def test_role_lookup_failure_is_still_500(env):
    async def broken(username, project_name, is_org_user=False):
        return False, "Failed to get user roles by project: db down"
    with patch("app.decorators.project_manager.get_user_roles_by_project", broken):
        assert await forbidden(runs(env, user("priya"))) == 500
