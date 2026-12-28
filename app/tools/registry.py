"""Tool registry shared by the Cloud Analyst and (later) the MCP server.

A tool is declared once with its schema, the permission it needs and whether it
changes anything. Every caller runs it through run_tool(), which checks
permissions on each call the same way the REST API does, so an AI caller can
never do more than its user could do by hand.
"""

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.access import has_project_permission
from app.audit_events import Category, Event, Outcome, Severity

logger = logging.getLogger("uvicorn.error")

PROJECT_REQUIRED = (
    "project_name is required. Call list_available_accounts first — it returns "
    "a 'projects' list with all accessible project names."
)


@dataclass
class ToolContext:
    """Who is calling, where, and with which services.

    session_key identifies the caller's query pod (an Analyst conversation ID).
    fixed_project limits every tool to one project (project/account chats).
    Without it (org chats), a project is allowed when the user can access it
    and holds per_project_permission there.
    """

    user: str
    org_roles: List[str]
    session_key: str
    project_manager: Any
    rbac: Any
    session_manager: Any = None
    schema_registry: Any = None
    request_tracker: Any = None
    log_streamer: Any = None
    audit_logger: Any = None
    db: Any = None
    config_manager: Any = None
    scope: str = "org"
    fixed_project: Optional[str] = None
    platform_hint: Optional[str] = None
    per_project_permission: List[str] = field(default_factory=lambda: ["project_analyst_use"])
    # Where links in results point: "" gives paths like /dashboard/... (the
    # Analyst UI); MCP sets the server's public address for full URLs.
    base_url: str = ""
    # Where the call comes from, recorded on runs and in the audit log:
    # "cloud_analyst" or "mcp:<client name>".
    source: str = "cloud_analyst"
    # Other services by name (tests inject fakes); default: the app's own.
    services: Dict[str, Any] = field(default_factory=dict)
    _accessible: Optional[List[str]] = field(default=None, repr=False)

    def service(self, name: str):
        if name not in self.services:
            import app.deps as deps
            self.services[name] = getattr(deps, name)
        return self.services[name]

    def link(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}{path}" if self.base_url else path

    async def can(self, project_name: str, permissions: List[str]) -> bool:
        return await has_project_permission(
            self.project_manager, self.rbac, self.user, self.org_roles, project_name, permissions
        )

    async def accessible_projects(self) -> List[str]:
        """Projects the user belongs to (all projects for org admins)."""
        if self._accessible is not None:
            return self._accessible
        try:
            user_doc = await self.db.find_document("users", {"username": self.user}) if self.db else None
            stored_roles = (user_doc or {}).get("org_roles", [])
            ok, details = await self.project_manager.get_project_details_for_projects(
                self.user, project_names=None, is_org_user="org_admin" in stored_roles,
            )
            self._accessible = list(details.keys()) if ok and details else []
        except Exception as e:
            logger.warning("Failed to get accessible projects for %s: %s", self.user, e)
            self._accessible = []
        return self._accessible

    def session_config(self) -> dict:
        if not self.config_manager:
            return {}
        return (self.config_manager.get_config("cloud_analyst") or {}).get("session", {})


Handler = Callable[[ToolContext, dict], Awaitable[Any]]


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Handler
    # Permission on the target project, matching the REST endpoint for the
    # same data. None: no project-level data beyond what the chat already allows.
    permission: Optional[List[str]] = None
    takes_project: bool = False   # tool reads one project's data (project_name arg)
    writes: bool = False          # starts or changes something
    listed: bool = True           # offered to the model (False: legacy alias)


REGISTRY: Dict[str, ToolSpec] = {}


def tool(name: str, description: str, parameters: Optional[dict] = None, **options):
    """Register a tool handler."""
    def register(handler: Handler) -> Handler:
        if name in REGISTRY:
            raise ValueError(f"Tool {name} registered twice")
        REGISTRY[name] = ToolSpec(
            name=name, description=description,
            parameters=parameters or {"type": "object", "properties": {}},
            handler=handler, **options,
        )
        return handler
    return register


async def resolve_project(ctx: ToolContext, args: dict, spec: ToolSpec) -> Tuple[Optional[str], Optional[dict]]:
    """Pick the project a tool may read, or explain why not.

    The project name comes from the model, so it is never trusted: a chat
    limited to one project stays there, otherwise the user must be able to
    access the project and hold per_project_permission on it. The user must
    also hold the tool's own permission (the matching REST endpoint's).
    """
    requested = args.get("project_name") or ctx.fixed_project
    if not requested:
        return None, {"error": PROJECT_REQUIRED}

    if ctx.fixed_project:
        if requested != ctx.fixed_project:
            return None, {"error": f"This conversation is limited to project '{ctx.fixed_project}'."}
    else:
        if requested not in await ctx.accessible_projects():
            return None, {"error": f"Project '{requested}' not found or not accessible."}
        if ctx.per_project_permission and not await ctx.can(requested, ctx.per_project_permission):
            return None, {"error": f"You do not have analyst permission on project '{requested}'."}

    if spec.permission and not await ctx.can(requested, spec.permission):
        return None, {"error": f"You do not have permission to view this in project '{requested}'."}
    return requested, None


def parse_arguments(arguments) -> Tuple[Optional[dict], Optional[dict]]:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError:
            return None, {"error": f"Invalid tool arguments: {arguments}"}
    if not isinstance(arguments, dict):
        arguments = {}
    return arguments, None


# Every tool call, from the Cloud Analyst or through MCP, is recorded here.
AI_TOOL_CALL = Event("ai_tool_call", Category.AI, Severity.INFO, "ai_tool", label="AI tool call")


def _summarise_args(args: Any) -> dict:
    """Arguments for the audit log, shortened."""
    if not isinstance(args, dict):
        return {}
    return {k: (v[:300] if isinstance(v, str) else v) for k, v in list(args.items())[:12]}


async def run_tool(ctx: ToolContext, name: str, arguments, read_only: bool = False) -> Any:
    """Check permissions, run one tool and record the call in the audit log. Never
    raises: errors come back as {"error": ...} so the caller (and the model) can
    explain them. read_only: the caller's token may not start anything."""
    result, outcome, needs = await _run(ctx, name, arguments, read_only)
    await _audit_call(ctx, name, arguments, result, outcome, needs)
    return result


async def _run(ctx: ToolContext, name: str, arguments, read_only: bool):
    spec = REGISTRY.get(name)
    if spec is None:
        return {"error": f"Unknown tool: {name}"}, Outcome.SUCCESS, None
    if read_only and spec.writes:
        return ({"error": "This API token is read-only, so it can't start runs. Use a token without "
                          "the read-only option, or start the run in Qubiva."}, Outcome.DENIED, None)
    args, problem = parse_arguments(arguments)
    if problem:
        return problem, Outcome.SUCCESS, None
    if spec.takes_project:
        project, denied = await resolve_project(ctx, args, spec)
        if denied:
            return denied, Outcome.DENIED, list(spec.permission or ctx.per_project_permission or [])
        args = {**args, "project_name": project}
    try:
        return await spec.handler(ctx, args), Outcome.SUCCESS, None
    except Exception as e:
        logger.exception("Tool %s failed", name)
        return {"error": f"{name} failed: {e}"}, Outcome.FAILED, None


async def _audit_call(ctx: ToolContext, name: str, arguments, result, outcome: Outcome, needs):
    if not ctx.audit_logger:
        return
    from app.audit_logger import started_via_label
    error = result.get("error") if isinstance(result, dict) else None
    details = {"via": started_via_label(ctx.source), "args": _summarise_args(arguments), "ok": not error}
    if error:
        details["error" if outcome == Outcome.SUCCESS else "reason"] = str(error)[:300]
    if needs:
        details["needs"] = needs
    project = arguments.get("project_name", "") if isinstance(arguments, dict) else ""
    try:
        await AI_TOOL_CALL.write(ctx.user, name, project or "", details, outcome=outcome,
                                 audit_logger=ctx.audit_logger)
    except Exception as e:
        logger.warning("Could not audit tool call %s: %s", name, e)


def listed_tools(order: Optional[List[str]] = None) -> List[ToolSpec]:
    """Tools offered to a model, in a stable order."""
    specs = [s for s in REGISTRY.values() if s.listed]
    if order:
        rank = {n: i for i, n in enumerate(order)}
        specs.sort(key=lambda s: rank.get(s.name, len(rank)))
    return specs
