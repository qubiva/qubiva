"""Qubiva MCP server: Qubiva's AI tools for any MCP client (desktop AI apps,
coding agents, IDEs such as Cursor and VS Code).

Implements the MCP Streamable HTTP transport in its stateless form: the client
POSTs JSON-RPC messages to /mcp and gets plain JSON back (no server-initiated
stream). Supported methods: initialize, ping, tools/list, tools/call.

The caller is the user of the API token: every tool runs through the shared
registry with that user's permissions, exactly as in the UI and REST API.
Read-only tokens never see or run tools that start anything. Every tool call
is written to the audit log.
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from app.tools import REGISTRY, ToolContext, listed_tools, run_tool

logger = logging.getLogger("uvicorn.error")

SUPPORTED_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"]
SERVER_INSTRUCTIONS = (
    "Qubiva: your organisation's cloud inventory, costs, compliance results, alerts and "
    "Terraform/OpenTofu runs, with your Qubiva permissions. Prefer the instant stored-data "
    "tools (get_inventory_summary, find_resources, get_costs, get_compliance_results, "
    "list_open_alerts) and say when the data is from. For the current state, connect_account "
    "then run_query (read-only SQL). start_benchmark and start_plan run in the background: "
    "tell the user they started and give the link; follow with get_run_status. Nothing is ever "
    "applied or destroyed through MCP; plans are approved by a person in Qubiva."
)

# Tools that need the caller's query pod (live SQL).
SESSION_TOOLS = {"connect_account", "run_query"}
# Tools that read the live cloud rather than Qubiva's stored data.
LIVE_TOOLS = {"connect_account", "run_query", "start_benchmark", "start_plan"}

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602

# Client names by MCP session ID (best effort, for audit labels).
_clients: Dict[str, Tuple[str, float]] = {}


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _result(msg_id, result: dict) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def query_session_key(username: str) -> str:
    """One query pod per user for MCP (not per client connection)."""
    return "mcp-" + hashlib.sha256(username.encode("utf-8")).hexdigest()[:16]


def visible_tools(read_only: bool) -> List[dict]:
    """tools/list entries. Read-only tokens don't see tools that start anything."""
    tools = []
    for spec in listed_tools():
        if read_only and spec.writes:
            continue
        tools.append({
            "name": spec.name,
            "description": spec.description,
            "inputSchema": spec.parameters,
            "annotations": {
                "readOnlyHint": not spec.writes,
                "destructiveHint": False,       # nothing is applied or destroyed via MCP
                "idempotentHint": not spec.writes,
                "openWorldHint": spec.name in LIVE_TOOLS,
            },
        })
    return tools


def _summarise_args(args: Any) -> dict:
    """Arguments for the audit log, shortened."""
    if not isinstance(args, dict):
        return {}
    return {k: (v[:300] if isinstance(v, str) else v) for k, v in list(args.items())[:12]}


class McpServer:
    def __init__(self, deps):
        self.deps = deps  # app.deps (or a test double)

    def context(self, user: dict, client: str, base_url: str) -> ToolContext:
        d = self.deps
        return ToolContext(
            user=user["username"],
            org_roles=user.get("org_roles") or [],
            session_key=query_session_key(user["username"]),
            project_manager=d.project_manager,
            rbac=d.rbac,
            session_manager=d.session_manager,
            schema_registry=d.schema_registry,
            request_tracker=d.request_tracker,
            log_streamer=d.logstreamer,
            audit_logger=d.audit_logger,
            db=d.db_manager,
            config_manager=d.ConfigManager,
            scope="mcp",
            # Any project the user can access; each tool checks its own permission
            # (live SQL checks the Cloud Analyst permission in connect_account).
            fixed_project=None,
            per_project_permission=[],
            base_url=base_url,
            source=f"mcp:{client}",
        )

    async def ensure_query_session(self, ctx: ToolContext) -> Optional[dict]:
        """Start (or reuse) the caller's query pod; None when ready, else an error to return."""
        sm = ctx.session_manager
        if sm is None or getattr(sm, "core_v1", None) is None:
            return {"error": "Live queries need Kubernetes (not available on this install)."}
        status = await sm.get_session_status(ctx.session_key)
        if status in ("terminated", "error"):
            if status == "error":
                await sm.destroy_session_pod(ctx.session_key)
            await sm.create_session_pod(ctx.session_key, None, ctx.user)  # warm pool pod when available
            status = await sm.get_session_status(ctx.session_key)
        wait = int((self.deps.ConfigManager.get_config("mcp") or {}).get("max_session_wait_seconds", 20))
        deadline = time.time() + wait
        while status == "starting" and time.time() < deadline:
            await asyncio.sleep(1)
            status = await sm.get_session_status(ctx.session_key)
        if status == "ready":
            return None
        if status == "starting":
            return {"error": "The live query engine is starting (about two minutes the first time). "
                             "Try again shortly; stored-data tools work meanwhile.",
                    "retry_after_seconds": 30}
        detail = await sm.get_session_error(ctx.session_key)
        return {"error": f"The live query engine could not start: {detail or status}"}

    async def call_tool(self, ctx: ToolContext, name: str, arguments: Any, read_only: bool) -> dict:
        spec = REGISTRY.get(name)
        if spec is None or not spec.listed:
            return {"error": f"Unknown tool: {name}"}
        if read_only and spec.writes:
            return {"error": "This API token is read-only, so it can't start runs. Use a token without "
                             "the read-only option, or start the run in Qubiva."}
        if name in SESSION_TOOLS:
            problem = await self.ensure_query_session(ctx)
            if problem:
                return problem
        return await run_tool(ctx, name, arguments)

    async def audit(self, ctx: ToolContext, name: str, arguments: Any, result: Any):
        if not ctx.audit_logger:
            return
        project = arguments.get("project_name", "") if isinstance(arguments, dict) else ""
        try:
            await ctx.audit_logger.log_event(
                "mcp_tool_call", ctx.user, "mcp_tool", name, project_name=project or "",
                details={"client": ctx.source.split(":", 1)[-1], "args": _summarise_args(arguments),
                         "ok": not (isinstance(result, dict) and result.get("error"))},
            )
        except Exception as e:
            logger.warning("MCP audit failed: %s", e)

    async def handle(self, message: Any, user: dict, session_id: Optional[str], base_url: str,
                     user_agent: str = "") -> Tuple[Optional[dict], Optional[str]]:
        """One JSON-RPC message -> (response or None for notifications, new session ID)."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return _error(message.get("id") if isinstance(message, dict) else None, INVALID_REQUEST,
                          "Not a JSON-RPC 2.0 message"), None
        method, msg_id, params = message.get("method"), message.get("id"), message.get("params") or {}
        if method is None:
            return None, None  # a response from the client; nothing to do
        if "id" not in message:
            return None, None  # notification (e.g. notifications/initialized)
        if not isinstance(params, dict):
            return _error(msg_id, INVALID_PARAMS, "params must be an object"), None

        read_only = bool(user.get("read_only"))

        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_VERSIONS else SUPPORTED_VERSIONS[0]
            info = params.get("clientInfo") or {}
            client = str(info.get("name") or "unknown")[:60]
            new_session = secrets.token_urlsafe(18)
            _clients[new_session] = (client, time.time())
            if len(_clients) > 5000:  # forget the oldest
                for key in sorted(_clients, key=lambda k: _clients[k][1])[:1000]:
                    _clients.pop(key, None)
            return _result(msg_id, {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "qubiva", "title": "Qubiva", "version": str(getattr(self.deps, "release_version", ""))},
                "instructions": SERVER_INSTRUCTIONS + (" This token is read-only." if read_only else ""),
            }), new_session

        if method == "ping":
            return _result(msg_id, {}), None

        if method == "tools/list":
            return _result(msg_id, {"tools": visible_tools(read_only)}), None

        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or not name:
                return _error(msg_id, INVALID_PARAMS, "tools/call needs a tool name"), None
            arguments = params.get("arguments") or {}
            client = (_clients.get(session_id or "") or (None,))[0] or (user_agent.split("/")[0][:60] or "unknown")
            ctx = self.context(user, client, base_url)
            result = await self.call_tool(ctx, name, arguments, read_only)
            await self.audit(ctx, name, arguments, result)
            is_error = isinstance(result, dict) and bool(result.get("error"))
            content = {"content": [{"type": "text", "text": json.dumps(result, default=str)}], "isError": is_error}
            if isinstance(result, dict):
                content["structuredContent"] = json.loads(json.dumps(result, default=str))
            return _result(msg_id, content), None

        return _error(msg_id, METHOD_NOT_FOUND, f"Method not supported: {method}"), None
