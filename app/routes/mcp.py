"""/mcp — Qubiva's MCP endpoint (Streamable HTTP, stateless JSON responses).

Clients authenticate with a Qubiva API token (Authorization: Bearer ...).
Cookies are ignored, so a web page can't make a signed-in browser call MCP.
"""

import json
import logging
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

import app.deps as deps
from app.audit_events import Category, Severity
from app.decorators import RUN_STARTED
from app.tools.registry import AI_TOOL_CALL
from app.auditing import audit, audited, not_audited
from app.auth_helpers import authenticate_http_user
from app.mcp_server import PARSE_ERROR, INVALID_REQUEST, McpServer, _error

logger = logging.getLogger("uvicorn.error")

router = APIRouter()
server = McpServer(deps)


def _origin_allowed(request: Request) -> bool:
    """Browsers send Origin; it must be this server (DNS-rebinding protection).
    Non-browser MCP clients send no Origin."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    host = urlparse(origin).netloc.lower()
    configured = urlparse(deps.get_app_base_url() or "").netloc
    allowed = {h.lower() for h in (request.headers.get("host"), request.headers.get("x-forwarded-host"), configured) if h}
    return host in allowed


def _public_base_url(request: Request) -> str:
    """The configured public URL (Helm publicUrl); otherwise the address the caller used."""
    configured = deps.get_app_base_url()
    if configured:
        return configured
    proto = request.headers.get("x-forwarded-proto") or request.url.scheme
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def _unauthorized(detail: str) -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": detail},
                        headers={"WWW-Authenticate": 'Bearer realm="qubiva"'})


@router.post("/mcp", include_in_schema=False)
@audited(AI_TOOL_CALL, also=(RUN_STARTED,), recorded_elsewhere=True)  # written by app/tools (run_tool, action tools)
async def mcp_post(request: Request):
    if not deps.mcp_enabled():
        return JSONResponse(status_code=403, content={"detail": "MCP is turned off by your Qubiva administrator."})
    if not _origin_allowed(request):
        return JSONResponse(status_code=403, content={"detail": "Origin not allowed"})

    authorization = request.headers.get("authorization", "")
    if not authorization.lower().startswith("bearer "):
        return _unauthorized("Send a Qubiva API token: Authorization: Bearer <token>")
    user_doc, claims = await deps.authenticator.authenticate_token(authorization.split(" ", 1)[1].strip())
    if not user_doc:
        return _unauthorized("Invalid, expired or revoked token")
    user = {
        "username": user_doc.get("username"),
        "org_roles": user_doc.get("org_roles", []),
        "read_only": bool(claims.get("read_only")),
    }

    try:
        body = json.loads(await request.body() or b"null")
    except ValueError:
        return JSONResponse(status_code=400, content=_error(None, PARSE_ERROR, "Invalid JSON"))
    if body is None or (isinstance(body, list) and not body):
        return JSONResponse(status_code=400, content=_error(None, INVALID_REQUEST, "Empty request"))

    deps.mark_mcp_used()  # keep a warm query pod around while MCP is in use
    session_id = request.headers.get("mcp-session-id")
    base_url = _public_base_url(request)
    user_agent = request.headers.get("user-agent", "")

    messages = body if isinstance(body, list) else [body]
    replies, new_session = [], None
    for message in messages[:50]:
        reply, created = await server.handle(message, user, session_id, base_url, user_agent)
        if reply is not None:
            replies.append(reply)
        new_session = new_session or created

    if not replies:
        return Response(status_code=202)  # only notifications / client responses
    response = JSONResponse(content=replies if isinstance(body, list) else replies[0])
    if new_session:
        response.headers["Mcp-Session-Id"] = new_session
    return response


@router.get("/mcp", include_in_schema=False)
async def mcp_get():
    # No server-initiated stream: every reply comes back on the POST.
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/mcp", include_in_schema=False)
@not_audited("ends an MCP session; nothing is stored")
async def mcp_delete():
    # Stateless: nothing to tear down (query pods stop when idle).
    return Response(status_code=204)


# --- org switch (Settings -> MCP Server) ------------------------------------------

class McpSetting(BaseModel):
    enabled: bool


@router.get("/api/v1/mcp/settings", tags=["mcp"])
async def get_mcp_setting(request: Request, user: dict = Depends(authenticate_http_user)):
    """Whether MCP is available, and its address (any signed-in user may read this)."""
    return {
        "enabled": deps.mcp_enabled(),
        "deployment_enabled": deps.mcp_deployment_enabled(),
        "endpoint": f"{_public_base_url(request)}/mcp",
        "can_change": "org_admin" in (user.get("org_roles") or []),
    }


@router.put("/api/v1/mcp/settings", tags=["mcp"])
@audited("update_mcp_setting", category=Category.AI, severity=Severity.INFO, target_type="org", org_level=True,
         target=lambda kw: "mcp")
async def set_mcp_setting(body: McpSetting, user: dict = Depends(authenticate_http_user)):
    """Turn the MCP server on or off for the organisation (org admins)."""
    if "org_admin" not in (user.get("org_roles") or []):
        raise HTTPException(status_code=403, detail="org_admin role required")
    if body.enabled and not deps.mcp_deployment_enabled():
        raise HTTPException(status_code=409, detail="MCP is turned off in the deployment settings (Helm mcp.enabled).")
    await deps.save_mcp_setting(body.enabled, user["username"])
    audit.note(enabled=body.enabled)
    return {"enabled": body.enabled}
