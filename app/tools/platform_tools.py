"""Qubiva platform tools: workspaces, runs, logs, members and the audit log.

Each tool's permission matches the REST endpoint that serves the same data,
and the project is checked by run_tool() before the handler runs.
"""

import re

from app.run_types import run_type_name
from app.tools.registry import ToolContext, tool

PROJECT_ARG = {
    "type": "string",
    "description": "Project name to query. Required at org scope, optional at project scope (defaults to current project).",
}
PROJECT_ARG_SHORT = {
    "type": "string",
    "description": "Project name. Required at org scope, optional at project scope.",
}

LOG_CHARS = 15000  # keep logs within a model's context

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_PLAN_LINE = re.compile(r"Plan: (\d+) to add, (\d+) to change, (\d+) to destroy")
_PLAN_START = ("will perform the following actions", "No changes.",
               "Terraform used the selected providers", "OpenTofu used the selected providers")


def plan_from_log(log: str) -> str:
    """The plan section of a Terraform/OpenTofu run log ('' if none)."""
    lines = _ANSI.sub("", log).splitlines()
    start = next((i for i, line in enumerate(lines) if any(m in line for m in _PLAN_START)), None)
    if start is None:
        return ""
    end = next((i for i in range(start, len(lines))
                if _PLAN_LINE.search(lines[i]) or "No changes." in lines[i]), len(lines) - 1)
    return "\n".join(lines[start:end + 1]).strip()


def plan_counts(plan_text: str):
    """{add, change, destroy} from a plan's summary line, or None."""
    m = _PLAN_LINE.search(plan_text)
    if m:
        return {"add": int(m.group(1)), "change": int(m.group(2)), "destroy": int(m.group(3))}
    if "No changes." in plan_text:
        return {"add": 0, "change": 0, "destroy": 0}
    return None


@tool(
    "list_project_workspaces",
    "List all Terraform workspaces in a project. "
    "Returns workspace names with their cloud account and "
    "Terraform version. At org scope you MUST pass project_name.",
    {"type": "object", "properties": {"project_name": PROJECT_ARG}},
    permission=["project_get"],  # GET .../workspaces
    takes_project=True,
)
async def _list_project_workspaces(ctx: ToolContext, args: dict):
    try:
        result = await ctx.project_manager.list_workspaces(args["project_name"])
        workspaces = result[1] if isinstance(result, tuple) else result
        return {"workspaces": [
            {
                "workspace_name": w.get("name") or w.get("workspace_name"),
                "terraform_version": w.get("terraform_version", ""),
                "cloud_platform": w.get("cloud_platform", ""),
                "account_id": (w.get("cloud_account", "") if isinstance(w.get("cloud_account"), str)
                               else (w.get("cloud_account") or {}).get("account_id", "")),
                "github_repo": w.get("github_repo_name", ""),
            }
            for w in (workspaces or [])
        ]}
    except Exception as e:
        return {"error": f"Failed to list workspaces: {e}"}


@tool(
    "get_request_history",
    "Get recent run history for a project. Returns "
    "request IDs, types, status, timestamps, and who requested "
    "them. Use this to audit infrastructure changes and runs. "
    "At org scope you MUST pass project_name.",
    {
        "type": "object",
        "properties": {
            "project_name": PROJECT_ARG,
            "request_type": {
                "type": "string",
                "description": (
                    "Filter by request type: 'terraform_run' (for Terraform plan/apply/destroy), "
                    "'query_run' (for cloud queries and benchmarks), 'discovery_run' "
                    "(for cloud resource discovery), or leave empty for all types"
                ),
            },
            "page": {"type": "integer", "description": "Page number (default 1)"},
            "workspace_name": {"type": "string", "description": "Only runs of this Terraform workspace (optional)."},
        },
    },
    permission=["project_workspace_execute"],  # GET .../requests/{id}
    takes_project=True,
)
async def _get_request_history(ctx: ToolContext, args: dict):
    if not ctx.request_tracker:
        return {"error": "Request history is not available"}
    try:
        success, result = await ctx.request_tracker.list_requests(
            project_name=args["project_name"],
            request_type=args.get("request_type") or None,
            page=args.get("page", 1),
            page_size=15,
            custom_filter={"workspace_name": args["workspace_name"]} if args.get("workspace_name") else None,
        )
        if not success:
            return {"error": str(result)}
        return {
            "requests": [
                {
                    "request_id": r.get("request_id"),
                    "request_type": r.get("request_type"),
                    "state": r.get("state"),
                    "requested_by": r.get("requested_by"),
                    "requested_on": str(r.get("requested_on", "")),
                    "workspace_name": r.get("workspace_name", ""),
                    "cloud_platform": r.get("cloud_platform", ""),
                    "account_id": r.get("account_id", ""),
                }
                for r in result.get("runs", [])
            ],
            "total": result.get("total", 0),
            "page": result.get("page", 1),
            "total_pages": result.get("total_pages", 1),
        }
    except Exception as e:
        return {"error": f"Failed to get request history: {e}"}


@tool(
    "get_request_details",
    "Get detailed information about a specific run. Returns "
    "full metadata including state, error details, workspace, "
    "cloud account, timing, and for terraform_run the specific "
    "operation (plan/apply/destroy). At org scope you MUST pass project_name.",
    {
        "type": "object",
        "properties": {
            "request_id": {"type": "string", "description": "The request ID to look up"},
            "project_name": PROJECT_ARG_SHORT,
        },
        "required": ["request_id"],
    },
    permission=["project_workspace_execute"],  # GET .../requests/{id}
    takes_project=True,
)
async def _get_request_details(ctx: ToolContext, args: dict):
    if not ctx.request_tracker:
        return {"error": "Request details are not available"}
    try:
        success, result = await ctx.request_tracker.get_request_details(args.get("request_id", ""))
        if not success:
            return {"error": str(result)}
        if result.get("project_name") != args["project_name"]:
            return {"error": "Request not found in the specified project"}
        details = {
            "request_id": result.get("request_id"),
            "request_type": result.get("request_type"),
            "state": result.get("state"),
            "requested_by": result.get("requested_by"),
            "requested_on": str(result.get("requested_on", "")),
            "workspace_name": result.get("workspace_name", ""),
            "cloud_platform": result.get("cloud_platform", ""),
            "account_id": result.get("account_id", ""),
            "error": result.get("error"),
            "completed_on": str(result.get("completed_on", "")),
        }
        for key in ("terraform_operation", "terraform_version", "run_type", "benchmark_id"):
            if result.get(key):
                details[key] = result[key]
        return details
    except Exception as e:
        return {"error": f"Failed to get request details: {e}"}


@tool(
    "get_request_logs",
    "Retrieve the execution logs for a specific run. Returns "
    "the full log output from the Terraform or discovery runner "
    "pod. Use this to see what happened during a run — terraform "
    "plan output, apply changes, query results, errors, etc. "
    "At org scope you MUST pass project_name.",
    {
        "type": "object",
        "properties": {
            "request_id": {"type": "string", "description": "The request ID whose logs to fetch"},
            "project_name": PROJECT_ARG_SHORT,
        },
        "required": ["request_id"],
    },
    permission=["project_workspace_execute"],  # GET .../logs/download
    takes_project=True,
)
async def _get_request_logs(ctx: ToolContext, args: dict):
    request_id = args.get("request_id", "")
    if not request_id:
        return {"error": "request_id is required"}
    # The run must belong to the checked project; deny when that can't be confirmed.
    if not ctx.request_tracker:
        return {"error": "Request logs are not available"}
    try:
        success, result = await ctx.request_tracker.get_request_details(request_id)
    except Exception as e:
        return {"error": f"Failed to look up request: {e}"}
    if not success:
        return {"error": str(result)}
    if result.get("project_name") != args["project_name"]:
        return {"error": "Request not found in the specified project"}
    if not ctx.log_streamer:
        return {"error": "Log retrieval is not available"}
    try:
        log_text = await ctx.log_streamer.get_full_logs(request_id)
        if not log_text:
            return {"error": "No logs found for this request. The logs may have expired or the run may not have produced output."}
        truncated = len(log_text) > LOG_CHARS
        if truncated:
            log_text = log_text[:LOG_CHARS] + "\n... [logs truncated]"
        return {"request_id": request_id, "logs": log_text, "truncated": truncated}
    except Exception as e:
        return {"error": f"Failed to retrieve logs: {e}"}


@tool(
    "get_project_members",
    "List all members of a project. Returns usernames "
    "(email addresses) of people who have access. "
    "At org scope you MUST pass project_name.",
    {"type": "object", "properties": {"project_name": PROJECT_ARG}},
    permission=["project_get"],  # GET .../members
    takes_project=True,
)
async def _get_project_members(ctx: ToolContext, args: dict):
    try:
        result = await ctx.project_manager.get_project_members(args["project_name"])
        members = result[1] if isinstance(result, tuple) else result
        return {"members": members or []}
    except Exception as e:
        return {"error": f"Failed to get project members: {e}"}


@tool(
    "get_audit_log",
    "Query a project's audit trail: who started, approved, rejected or "
    "stopped runs, changed members and roles, created or revoked service "
    "tokens, and created/updated/deleted cloud accounts, credentials, "
    "workspaces, schedules and git repos. Project admins only (the same "
    "rule as the Audit Log page). Filter by target type, action, or user. "
    "At org scope you MUST pass project_name.",
    {
        "type": "object",
        "properties": {
            "project_name": PROJECT_ARG,
            "target_type": {
                "type": "string",
                "description": (
                    "Filter by resource type: 'project', 'cloud_account', 'credential', "
                    "'workspace', 'user', 'github_repo', or leave empty for all"
                ),
            },
            "action": {
                "type": "string",
                "description": (
                    "Filter by action: 'create_project', 'update_credential', "
                    "'delete_cloud_account', 'add_member', etc. Leave empty for all actions"
                ),
            },
            "user_filter": {"type": "string", "description": "Filter by who performed the action (username/email)"},
            "days_back": {"type": "integer", "description": "How many days back to search (default 30, max 365)"},
        },
    },
    permission=["project_audit_view"],  # same as the Audit Log page: project admins and org admins
    takes_project=True,
)
async def _get_audit_log(ctx: ToolContext, args: dict):
    if not ctx.audit_logger:
        return {"error": "Audit log is not available"}
    try:
        target_type = args.get("target_type", "")
        action_filter = args.get("action", "")
        user_filter = args.get("user_filter", "")
        days_back = min(args.get("days_back", 30), 365)
        events = await ctx.audit_logger.query_events(
            project_name=args["project_name"],
            target_type=target_type,
            action=action_filter,
            user=user_filter,
            limit=50,
            days_back=days_back,
        )
        return {
            "events": events,
            "count": len(events),
            "project": args["project_name"],
            "filters": {
                "target_type": target_type or "all",
                "action": action_filter or "all",
                "user": user_filter or "all",
                "days_back": days_back,
            },
        }
    except Exception as e:
        return {"error": f"Failed to query audit log: {e}"}


# --- runs: status and plans ------------------------------------------------

def run_path(project: str, run: dict) -> str:
    """Logs page of a run (Terraform runs live under their workspace)."""
    rid = run.get("request_id")
    if run.get("request_type") == "terraform_run" and run.get("workspace_name"):
        return f"/dashboard/projects/{project}/workspaces/{run['workspace_name']}/logs/{rid}"
    account = run.get("cloud_account") or run.get("account_id")
    if account and run.get("cloud_platform"):
        return f"/dashboard/projects/{project}/cloud_accounts/{run['cloud_platform']}/{account}/logs/{rid}"
    return f"/dashboard/projects/{project}"


async def _run_in_project(ctx: ToolContext, project: str, request_id: str):
    """The run's record, or an error if it isn't in this project or the user
    lacks the permission its REST endpoint needs."""
    if not request_id:
        return None, {"error": "run_id is required"}
    if not ctx.request_tracker:
        return None, {"error": "Run details are not available"}
    try:
        ok, run = await ctx.request_tracker.get_request_details(request_id)
    except Exception as e:
        return None, {"error": f"Failed to look up run: {e}"}
    if not ok or not isinstance(run, dict) or run.get("project_name") != project:
        return None, {"error": "Run not found in this project"}
    # Terraform runs follow the workspace run endpoints; query and discovery
    # runs the cloud account ones.
    needed = ["project_workspace_execute"] if run.get("request_type") == "terraform_run" else ["project_cloud_account_get"]
    if not await ctx.can(project, needed):
        return None, {"error": "You do not have permission to view this run."}
    return run, None


@tool(
    "get_run_status",
    "Current status of a run (Terraform, discovery, benchmark or query) with a link to "
    "its live page. Use it to follow a run started with start_benchmark or start_plan; "
    "finished benchmark runs include their score.",
    {
        "type": "object",
        "properties": {
            "project_name": PROJECT_ARG_SHORT,
            "run_id": {"type": "string", "description": "The run (request) ID."},
        },
        "required": ["run_id"],
    },
    permission=["project_get"],  # plus the run type's own permission, checked per run
    takes_project=True,
)
async def _get_run_status(ctx: ToolContext, args: dict):
    project = args["project_name"]
    run, err = await _run_in_project(ctx, project, args.get("run_id") or args.get("request_id"))
    if err:
        return err
    from app.request_manager import RequestTracker
    state = run.get("state")
    done = state in RequestTracker.TERMINAL_STATES
    status = {
        "run_id": run.get("request_id"),
        "type": run.get("request_type"),
        "run_type": run.get("run_type"),
        "state": state,
        "done": done,
        "awaiting_approval": state == "planned",
        "requested_by": run.get("requested_by"),
        "requested_on": str(run.get("requested_on", "")),
        "completed_on": str(run.get("completed_on", "")) if run.get("completed_on") else None,
        "error": run.get("error"),
        "url": ctx.link(run_path(project, run)),
    }
    if run.get("phases"):
        status["phases"] = run["phases"]
    if run.get("plan_summary"):
        status["plan_summary"] = run["plan_summary"]
    elif run.get("request_type") == "terraform_run" and done and ctx.log_streamer:
        # Plan-only runs keep their plan in the run log only.
        try:
            counts = plan_counts(plan_from_log(await ctx.log_streamer.get_full_logs(run.get("request_id")) or ""))
            if counts:
                status["plan_summary"] = counts
        except Exception:
            pass
    if run.get("run_type") == "benchmark" and done:
        from app.tools.data_tools import BENCHMARK_OUTCOMES
        if state in BENCHMARK_OUTCOMES:
            status["outcome"] = BENCHMARK_OUTCOMES[state]
        try:
            from app.benchmark_results import load_benchmark_results
            data = load_benchmark_results(run.get("request_id"))
            if data and not data.get("credential_error"):
                status["benchmark"] = {"title": data.get("benchmark_title"), "summary": data.get("summary")}
        except Exception:
            pass
    if not done:
        status["next"] = "Check again in a minute, or follow it live at the url."
    return status


@tool(
    "get_plan",
    "What a Terraform run will change: resources to add, change, replace and destroy, "
    "and the plan output. Use it before approving a run. Approval itself is done by a "
    "person in Qubiva (the url).",
    {
        "type": "object",
        "properties": {
            "project_name": PROJECT_ARG_SHORT,
            "run_id": {"type": "string", "description": "The Terraform run (request) ID."},
        },
        "required": ["run_id"],
    },
    permission=["project_workspace_execute"],  # GET .../runs/{id}/plan
    takes_project=True,
)
async def _get_plan(ctx: ToolContext, args: dict):
    project = args["project_name"]
    run, err = await _run_in_project(ctx, project, args.get("run_id") or args.get("request_id"))
    if err:
        return err
    if run.get("request_type") != "terraform_run":
        return {"error": "This run is not a Terraform run."}
    output, summary, source = run.get("plan_output") or "", run.get("plan_summary") or None, "plan"
    if not output and ctx.log_streamer:
        # Plan-only runs don't upload a plan (nothing to approve); it's in the run log.
        try:
            output = plan_from_log(await ctx.log_streamer.get_full_logs(run.get("request_id")) or "")
            source = "run log"
        except Exception:
            output = ""
    if not summary and output:
        summary = plan_counts(output)
    truncated = len(output) > LOG_CHARS
    phases = run.get("phases") or []
    return {
        "run_id": run.get("request_id"),
        "workspace_name": run.get("workspace_name"),
        "state": run.get("state"),
        "run_type": run_type_name("terraform_run", phases).lower(),  # plan only, plan and apply, ...
        "phases": phases,
        "awaiting_approval": run.get("state") == "planned",
        "summary": summary,
        "plan_output": (output[:LOG_CHARS] + "\n... [plan truncated]") if truncated else output,
        "plan_source": source if output else None,
        "truncated": truncated,
        "url": ctx.link(run_path(project, run)),
    }
