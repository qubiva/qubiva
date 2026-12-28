"""Action tools: start a benchmark or a plan-only Terraform run.

They go through the same endpoint code as the UI (permission check, run record,
background job), so a run started by an AI is an ordinary run: it shows in the
runs list with its live status, labelled with where it came from, and is
audit-logged. Nothing is applied or destroyed: plans still need a person to
approve them in Qubiva.
"""

import asyncio
import json
import logging

from fastapi import BackgroundTasks, HTTPException
from starlette.requests import Request

from app.tools.data_tools import ACCOUNT_ARGS, account_path, resolve_account
from app.tools.registry import ToolContext, tool

logger = logging.getLogger("uvicorn.error")

_RUNNING = set()  # keep background job tasks referenced until they finish

SOURCE_LABELS = {"cloud_analyst": "Cloud Analyst", "mcp": "MCP"}


def _json_request(path: str, body: dict) -> Request:
    data = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": data, "more_body": False}
    return Request({
        "type": "http", "method": "POST", "path": path, "query_string": b"",
        "headers": [(b"content-type", b"application/json")], "client": ("127.0.0.1", 0),
        # This tool writes the run's audit event itself (with its source). A scope key,
        # not a header, so an HTTP caller cannot use it to skip auditing.
        "qubiva_tool_run": True,
    }, receive)


async def _start(route, path: str, body: dict, **kwargs):
    """Call a run endpoint as the user, then let its job run in the background
    (what the web server does after replying). Returns (response, error)."""
    tasks = BackgroundTasks()
    try:
        response = await route(request=_json_request(path, body), background_tasks=tasks, **kwargs)
    except HTTPException as e:
        return None, {"error": e.detail if isinstance(e.detail, str) else json.dumps(e.detail)}
    job = asyncio.create_task(tasks())
    _RUNNING.add(job)
    job.add_done_callback(_RUNNING.discard)
    return response, None


async def _label_and_audit(ctx: ToolContext, run_id: str, run_type: str, target_type: str, target_id: str,
                           project: str, extra: dict = None):
    """Label the run with where it came from and write the same start_run audit
    event as a run started in Qubiva."""
    from app.audit_logger import started_via_label
    source = ctx.source.split(":")[0]
    fields = {"trigger_source": ctx.source, "started_via": SOURCE_LABELS.get(source, ctx.source)}
    try:
        await ctx.request_tracker.update_request_fields(run_id, fields)
    except Exception as e:
        logger.warning("Could not label run %s: %s", run_id, e)
    if ctx.audit_logger:
        from app.decorators import RUN_STARTED
        try:
            await RUN_STARTED.write(ctx.user, target_id, project,
                                    {"run_id": run_id, "run_type": run_type,
                                     "started_via": started_via_label(ctx.source), **(extra or {})},
                                    target_type=target_type, audit_logger=ctx.audit_logger)
        except Exception as e:
            logger.warning("Could not audit run start %s: %s", run_id, e)


def _benchmarks_for(platform: str):
    from app.app_config_manager import ConfigManager
    return (ConfigManager.get_config("compliance_mods") or {}).get(platform, {})


@tool(
    "list_benchmarks",
    "Benchmarks that can be run on a cloud account, by category: 'compliance' "
    "(CIS, NIST, PCI DSS, SOC 2 …), 'public_access_risks' and 'cost'. Instant.",
    {"type": "object", "properties": dict(ACCOUNT_ARGS)},
    permission=["project_cloud_account_get"],
    takes_project=True,
)
async def _list_benchmarks(ctx: ToolContext, args: dict):
    acct, err = await resolve_account(ctx, args["project_name"], args.get("account_id"))
    if err:
        return err
    categories = _benchmarks_for(acct["platform"])
    return {
        "account_id": acct["account_id"],
        "cloud_platform": acct["platform"],
        "categories": {
            category: [{"benchmark_id": b.get("id"), "name": b.get("display")} for b in cfg.get("benchmarks", [])]
            for category, cfg in categories.items()
        },
        "how_to_run": "start_benchmark(category, benchmark_id); results via get_compliance_results.",
    }


@tool(
    "start_benchmark",
    "Start a compliance benchmark run on a cloud account. It runs in the background "
    "(usually a few minutes) and shows in Qubiva's runs list. Returns the run ID and a "
    "link; follow it with get_run_status, then read the results with "
    "get_compliance_results. Use list_benchmarks for valid IDs.",
    {
        "type": "object",
        "properties": {
            **ACCOUNT_ARGS,
            "category": {"type": "string", "description": "'compliance', 'public_access_risks' or 'cost'."},
            "benchmark_id": {"type": "string", "description": "Benchmark ID from list_benchmarks, e.g. 'cis_v300'."},
        },
        "required": ["category", "benchmark_id"],
    },
    permission=["project_cloud_account_query_run"],  # POST .../run_query
    takes_project=True,
    writes=True,
)
async def _start_benchmark(ctx: ToolContext, args: dict):
    project = args["project_name"]
    acct, err = await resolve_account(ctx, project, args.get("account_id"))
    if err:
        return err
    category, wanted = args.get("category") or "", args.get("benchmark_id") or ""
    choices = _benchmarks_for(acct["platform"]).get(category)
    if not choices:
        return {"error": f"Unknown category '{category}'. Use list_benchmarks."}
    match = next((b for b in choices.get("benchmarks", [])
                  if wanted == b.get("id") or wanted in (b.get("aliases") or [])), None)
    if not match:
        return {"error": f"Unknown benchmark '{wanted}' in {category}. Use list_benchmarks."}

    from app.models import Models
    from app.routes.discovery import execute_cloud_query
    path = f"/api/v1/projects/{project}/cloud_accounts/{acct['platform']}/{acct['account_id']}/run_query"
    body = {"cloud_account": acct["account_id"], "cloud_platform": acct["platform"], "run_type": "benchmark",
            "use_auto_benchmark": True, "mod_type": category, "benchmark_id": match["id"]}
    response, err = await _start(
        execute_cloud_query, path, body,
        project_name=project, cloud_platform=acct["platform"], account_id=acct["account_id"],
        payload=Models.QueryTriggerPayload(**body),
        user={"username": ctx.user, "projects": [], "org_roles": ctx.org_roles},
        user_permissions=[], tracker=ctx.request_tracker,
    )
    if err:
        return err
    run_id = response.get("request_id")
    await _label_and_audit(ctx, run_id, "Benchmark", "cloud_account", acct["account_id"], project,
                           {"cloud_platform": acct["platform"], "benchmark": match["id"]})
    return {
        "run_id": run_id,
        "project_name": project,
        "status": "queued",
        "benchmark": match.get("display"),
        "account_id": acct["account_id"],
        "typical_duration": "a few minutes",
        "url": ctx.link(f"{account_path(project, acct)}/logs/{run_id}"),
        "next": "Tell the user it started (with the link). Check get_run_status; when done, "
                "read get_compliance_results.",
    }


@tool(
    "start_plan",
    "Start a plan-only Terraform run on a workspace: shows what would change, applies "
    "nothing. Runs in the background (usually 1-3 minutes) and shows in the "
    "workspace's runs list. Returns the run ID and a link; then use get_plan. "
    "Applying or destroying always needs a person to approve in Qubiva.",
    {
        "type": "object",
        "properties": {
            "project_name": {"type": "string", "description": "Project that holds the workspace."},
            "workspace_name": {"type": "string", "description": "Workspace to plan."},
        },
        "required": ["workspace_name"],
    },
    permission=["project_workspace_execute"],  # POST .../workspaces/{ws}/execute
    takes_project=True,
    writes=True,
)
async def _start_plan(ctx: ToolContext, args: dict):
    project, workspace = args["project_name"], (args.get("workspace_name") or "").strip()
    if not workspace:
        return {"error": "workspace_name is required"}
    ok, _ = await ctx.project_manager.get_workspace_details(project, workspace)
    if not ok:
        return {"error": f"Workspace '{workspace}' not found in project '{project}'."}

    from app.models import Models
    from app.routes.workspaces import execute_terraform
    body = {"phases": ["validate", "plan"]}
    response, err = await _start(
        execute_terraform, f"/api/v1/projects/{project}/workspaces/{workspace}/execute", body,
        project_name=project, workspace_name=workspace,
        payload=Models.TerraformExecutePayload(**body),
        user={"username": ctx.user, "projects": [], "org_roles": ctx.org_roles},
        user_permissions=[], tracker=ctx.request_tracker,
    )
    if err:
        return err
    run_id = response.get("request_id")
    await _label_and_audit(ctx, run_id, "Plan only", "workspace", workspace, project,
                           {"phases": body["phases"]})
    return {
        "run_id": run_id,
        "project_name": project,
        "status": "queued",
        "workspace_name": workspace,
        "run_type": "plan only",
        "typical_duration": "1-3 minutes",
        "url": ctx.link(f"/dashboard/projects/{project}/workspaces/{workspace}/logs/{run_id}"),
        "next": "Tell the user it started (with the link). Check get_run_status; when done, use get_plan.",
    }
