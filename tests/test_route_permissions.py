"""Every project API route checks permissions, and run IDs are tied to their project."""
import ast
from pathlib import Path

import pytest
from fastapi import HTTPException

from app.access import require_request_in_project

ROUTES = Path(__file__).resolve().parent.parent / "app" / "routes"

# Routes under /projects/{project_name} that check access inside the function
# (or on purpose not at all), with the reason.
CHECKED_INSIDE = {
    "/api/v1/projects/{project_name}/workspaces/{workspace_name}/runs/{request_id}/approve": "_require_workspace_execute",
    "/api/v1/projects/{project_name}/workspaces/{workspace_name}/runs/{request_id}/reject": "_require_workspace_execute",
    "/api/v1/projects/{project_name}/workspaces/{workspace_name}/runs/{request_id}/cancel": "_require_workspace_execute",
    "/keys/project/{project_name}": "_require_project_key_admin",
    "/keys/project/{project_name}/{key_id}": "_require_project_key_admin",
    "/api/v1/webhooks/cloud_alerts/{project_name}/{cloud_platform}/{account_id}": "cloud provider webhook, signature verified",
}


def project_routes():
    for f in sorted(ROUTES.glob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            path, decorators = None, []
            for d in node.decorator_list:
                if not isinstance(d, ast.Call):
                    continue
                name = getattr(d.func, "attr", None) or getattr(d.func, "id", None)
                if name in ("get", "post", "put", "delete", "patch", "websocket") and d.args \
                        and isinstance(d.args[0], ast.Constant):
                    path = d.args[0].value
                else:
                    decorators.append(name)
            if path and "{project_name}" in path:
                params = [a.arg for a in node.args.args + node.args.kwonlyargs]
                yield f.name, node.name, path, decorators, params


def test_every_project_route_checks_permissions():
    missing = [f"{f}:{fn} {path}" for f, fn, path, decos, _ in project_routes()
               if "permissions" not in decos and path not in CHECKED_INSIDE]
    assert missing == []


def test_permission_checks_receive_the_project_name():
    # Without a project_name parameter the decorator only sees org roles.
    broken = [f"{f}:{fn}" for f, fn, path, decos, params in project_routes()
              if "permissions" in decos and "project_name" not in params]
    assert broken == []


def test_permission_check_runs_before_schedules_or_run_records_are_created():
    wrong = [f"{f}:{fn}" for f, fn, _, decos, _ in project_routes()
             if "permissions" in decos and any(d in decos[:decos.index("permissions")]
                                               for d in ("schedulable_endpoint", "track_request"))]
    assert wrong == []


def test_stats_routes_require_login():
    src = (ROUTES / "stats.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name in ("get_global_stats", "get_project_stats"):
            assert "authenticate_http_user" in ast.unparse(node.args)


class Tracker:
    def __init__(self, runs):
        self.runs = runs

    async def get_request_details(self, request_id):
        r = self.runs.get(request_id)
        return (True, r) if r else (False, "not found")


RUNS = {"r1": {"request_id": "r1", "project_name": "gcptest", "workspace_name": "prod", "cloud_account": "acct-1"}}


async def test_run_in_its_own_project_is_returned():
    assert (await require_request_in_project(Tracker(RUNS), "r1", "gcptest"))["request_id"] == "r1"


@pytest.mark.parametrize("request_id, project, fields", [
    ("r1", "sandbox", {}),                            # another project's run
    ("missing", "gcptest", {}),                       # unknown run
    ("r1", "gcptest", {"workspace_name": "other"}),   # right project, other workspace
    ("r1", "gcptest", {"cloud_account": "acct-2"}),   # right project, other account
    ("..", "gcptest", {}),                            # not a run ID (used in file paths)
])
async def test_other_runs_are_404(request_id, project, fields):
    with pytest.raises(HTTPException) as e:
        await require_request_in_project(Tracker(RUNS), request_id, project, **fields)
    assert e.value.status_code == 404


async def test_lookup_errors_deny():
    class Broken:
        async def get_request_details(self, request_id):
            raise RuntimeError("db down")
    with pytest.raises(HTTPException):
        await require_request_in_project(Broken(), "r1", "gcptest")
