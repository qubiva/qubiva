"""Chat Manager — orchestrates AI conversations with tool-calling loop.

Manages conversation lifecycle: create, send messages (with streaming),
list, get history, delete. The LLM is given tools to search cloud
schemas, inspect table columns, and execute live SQL queries against
per-session query pods.
"""
import asyncio
import json
import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import AsyncIterator, List, Optional

from app.llm.base_provider import (
    BaseLLMProvider, LLMMessage, LLMTool, LLMToolCall, LLMProviderConfig,
)
from app.llm.provider_factory import create_provider
from app.cloud_schema import CloudSchemaRegistry
from app.query_session import QuerySessionManager
from app.access import has_project_permission
from app.tools import ANALYST_TOOL_ORDER, ToolContext, list_accounts, listed_tools, run_tool
from app.tools.cloud_tools import extract_accounts

logger = logging.getLogger('uvicorn.error')

COLLECTION = "analyst_conversations"


@dataclass
class ChatEvent:
    """A single event yielded during streamed chat processing."""
    type: str   # "pod_status", "thinking", "tool_start", "tool_result",
                # "token", "done", "error"
    data: dict


# ── Fallback tool-call extraction for models that emit JSON in text ──

def _extract_tool_calls_from_text(
    content: str, tool_names: List[str]
) -> Optional[List[LLMToolCall]]:
    """Try to extract tool calls from plain text content.

    Some models (especially smaller open-source models) emit tool calls as JSON
    in the text response instead of using the structured tool_calls field.
    This function detects patterns like:
        {"name": "run_query", "arguments": {"sql": "SELECT ..."}}
    """
    if not content:
        return None

    # Look for JSON objects that contain a known tool name
    # Pattern: {"name": "<tool>", "arguments": ...}
    extracted = []
    for match in re.finditer(r'\{[^{}]*"name"\s*:\s*"([^"]+)"[^{}]*"arguments"\s*:', content):
        tool_name = match.group(1)
        if tool_name not in tool_names:
            continue
        # Try to parse the full JSON object starting at match position
        start = match.start()
        obj = _try_parse_json_at(content, start)
        if obj and isinstance(obj, dict) and "name" in obj and "arguments" in obj:
            args = obj["arguments"]
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            extracted.append(LLMToolCall(
                id=f"text_tc_{uuid.uuid4().hex[:8]}",
                name=obj["name"],
                arguments=args if isinstance(args, dict) else {},
            ))

    return extracted if extracted else None


def _try_parse_json_at(text: str, start: int) -> Optional[dict]:
    """Try to parse a JSON object starting at the given position in text."""
    # Find matching closing brace by counting braces
    depth = 0
    in_string = False
    escape = False
    for i in range(start, len(text)):
        c = text[i]
        if escape:
            escape = False
            continue
        if c == '\\' and in_string:
            escape = True
            continue
        if c == '"' and not escape:
            in_string = not in_string
            continue
        if in_string:
            continue
        if c == '{':
            depth += 1
        elif c == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _strip_tool_json_from_text(content: str, tool_names: List[str]) -> str:
    """Remove tool call JSON objects from text content."""
    result = content
    for match in re.finditer(r'\{[^{}]*"name"\s*:\s*"([^"]+)"[^{}]*"arguments"\s*:', content):
        tool_name = match.group(1)
        if tool_name not in tool_names:
            continue
        start = match.start()
        obj = _try_parse_json_at(content, start)
        if obj and isinstance(obj, dict) and "name" in obj:
            # Find the full extent and remove it
            depth = 0
            in_string = False
            escape = False
            for i in range(start, len(content)):
                c = content[i]
                if escape:
                    escape = False
                    continue
                if c == '\\' and in_string:
                    escape = True
                    continue
                if c == '"' and not escape:
                    in_string = not in_string
                    continue
                if in_string:
                    continue
                if c == '{':
                    depth += 1
                elif c == '}':
                    depth -= 1
                    if depth == 0:
                        result = result.replace(content[start:i + 1], "", 1)
                        break
    # Strip Python-style function call syntax: tool_name("arg", "arg")
    # Models sometimes print these as text instead of structured tool calls
    tool_pattern = '|'.join(re.escape(n) for n in tool_names)
    result = re.sub(
        rf'(?:```[a-z]*\n)?(?:{tool_pattern})\s*\(.*?\)(?:\n```)?',
        '', result, flags=re.DOTALL,
    )
    # Clean up array brackets left after stripping JSON objects from arrays
    # e.g. [\n  ,\n  ,\n] becomes just whitespace
    result = re.sub(r'\[\s*(?:,\s*)*\]', '', result)
    # Clean up code fences that are now empty or contain only whitespace/punctuation
    result = re.sub(r'```[a-z]*\s*```', '', result)
    # Also handle incomplete/dangling code fences (opening without closing)
    # e.g. ```json\n\n (no closing ```)
    result = re.sub(r'```[a-z]*\s*$', '', result)
    # Handle closing fence without opening
    result = re.sub(r'^\s*```\s*', '', result)
    # Collapse multiple blank lines into at most one
    result = re.sub(r'\n{3,}', '\n\n', result)
    return result.strip()


# ── Tool definitions exposed to the LLM ─────────────────────────────

def _build_tools(scope: str) -> List[LLMTool]:
    """Tools offered to the model (declared once in app/tools, shared with MCP)."""
    return [
        LLMTool(name=spec.name, description=spec.description, parameters=spec.parameters)
        for spec in listed_tools(ANALYST_TOOL_ORDER)
    ]


def _build_system_prompt(
    scope: str,
    project_name: Optional[str],
    user: str = "",
    cloud_platform: Optional[str] = None,
    account_id: Optional[str] = None,
    connected_accounts: Optional[List[dict]] = None,
    available_accounts: Optional[List[dict]] = None,
) -> str:
    """Build the system prompt for the LLM."""
    if scope == "account":
        scope_desc = f"a single {(cloud_platform or '').upper()} cloud account (ID: {account_id})"
    elif scope == "project":
        scope_desc = f"all cloud accounts in the '{project_name}' project"
    elif scope == "org":
        scope_desc = "all cloud accounts across all projects the user has access to"
    else:
        scope_desc = "a cloud account"

    context_lines = [f"- You are speaking with: {user}", f"- Scope: {scope_desc}"]
    if project_name:
        context_lines.append(f"- Project: {project_name}")
    if cloud_platform:
        context_lines.append(f"- Primary platform: {cloud_platform.upper()}")
    context_block = "\n".join(context_lines)

    # Available accounts — pre-injected so the model knows exact IDs
    if available_accounts:
        acct_lines = "\n".join(
            f"  - account_id: {a['account_id']}, platform: {a.get('cloud_platform', a.get('platform', ''))}, "
            f"project: {a.get('project_name', project_name or 'unknown')}"
            + (f", alias: {a['alias']}" if a.get('alias') else "")
            for a in available_accounts
        )
        available_block = f"\n\n## Available Accounts (pre-loaded — do NOT call list_available_accounts)\nThese are the ONLY valid account IDs. NEVER guess or make up account IDs.\n{acct_lines}"
    else:
        available_block = "\n\n## Available Accounts (pre-loaded — do NOT call list_available_accounts)\nNo cloud accounts are configured yet. The user needs to add cloud accounts to their project(s) before cloud resources can be queried. You can still help with Category B tools (Terraform runs, workspaces, members, audit logs)."

    # Connected accounts status
    connected_block = ""
    if connected_accounts:
        acct_lines = "\n".join(
            f"  - {a['account_id']} ({a['platform']}) — connection: {a['platform']}_{a['account_id'].replace('-', '_').replace(':', '_')}"
            for a in connected_accounts
        )
        connected_block = f"\n\n## Currently Connected Accounts\n{acct_lines}"
    else:
        connected_block = "\n\n## Currently Connected Accounts\nNone yet. Use `connect_account` before running queries."

    # Scope-specific instructions
    if scope == "account":
        scope_instructions = (
            f"You are scoped to a single account: {account_id} ({(cloud_platform or '').upper()}). "
            f"Connect this account using connect_account(platform=\"{(cloud_platform or 'aws').lower()}\", account_id=\"{account_id}\") "
            f"before running any queries."
        )
    elif scope == "project":
        scope_instructions = (
            f"You are scoped to project '{project_name}'. The available accounts are listed above. "
            "Use `connect_account` with the EXACT account_id from the list above. "
            "Ask the user which account(s) to analyze, or connect the relevant ones based on their question."
        )
    else:  # org
        scope_instructions = (
            "You are at organization level. The available accounts are listed above. "
            "Use `connect_account` with the EXACT account_id from the list above. "
            "NEVER guess account IDs. Ask the user what they want to investigate, then connect the relevant accounts."
        )

    prompt = f"""You are a Cloud Infrastructure Analyst assistant. You help users understand, audit, and optimize their cloud infrastructure by querying live data and Qubiva platform data.

## Current Context
{context_block}
{available_block}
{connected_block}

## Scope Instructions
{scope_instructions}

## CRITICAL Rules
1. NEVER guess or fabricate account IDs. Only use IDs from the "Available Accounts" list.
2. NEVER print tool calls as text. Do not write function call syntax. JUST CALL the tool.
3. Call ONE tool at a time. Wait for the result before calling the next.
4. ALWAYS call `connect_account` BEFORE `run_query`.
5. When the user says "stop" or changes topic, acknowledge and move on.
6. If a tool fails, explain the error in plain English. Do not retry with the same arguments.
7. For multi-part questions, handle them ONE STEP at a time. Do NOT plan all steps upfront — execute each step, see the result, then proceed.
8. ACT IMMEDIATELY. Never say "let me do X" and then stop. Always execute the tool call in the same response. If you plan to call a tool, CALL IT — do not wait for user confirmation.
9. Start runs (`start_benchmark`, `start_plan`) ONLY when the user asks for one. Right after starting, tell the user it started, what it is, and give the link from the result, so they can follow it. Nothing is ever applied or destroyed by you: plans are approved by a person in Qubiva.

## Data — pick the right source

**Stored data (instant — prefer this first)**
Inventory, resources by type/region/tag, costs and cost trend, compliance results, open alerts — from the latest discovery and benchmark runs.
Use: `get_inventory_summary`, `find_resources`, `get_costs`, `get_compliance_results`, `list_open_alerts`. Always say when the data is from (`discovered_at` / `ran_at`).

**Category A: Live Cloud Resources (use `run_query` with SQL)**
S3 buckets, EC2 instances, IAM users, VPCs, security groups, etc. Use when the user needs the current state or details stored data doesn't have.
Requires: connect_account first, then search_tables → get_table_schema → run_query.

**Category B: Qubiva Platform Data (use dedicated tools, NO SQL)**
Terraform runs, workspaces, project members, audit logs, run logs.
These are NOT queryable via SQL. There are NO SQL tables for them.
Use: `get_request_history`, `get_request_details`, `get_request_logs`, `list_project_workspaces`, `get_project_members`, `get_audit_log`, `get_run_status`, `get_plan`.

**Runs you can start (only when asked)**
- `list_benchmarks` → `start_benchmark(category, benchmark_id)` → `get_run_status` → `get_compliance_results`
- `start_plan(workspace_name)` (plan only) → `get_run_status` → `get_plan`

## Tools

### Cloud Account Connection
- `connect_account(platform, account_id)` — REQUIRED before any SQL query
- `list_available_accounts` — already called at startup; only call again if user adds new accounts mid-conversation

### Cloud Resource Queries (Category A — SQL)
- `search_tables(keywords)` — find cloud resource tables
- `get_table_schema(table_name)` — column details for a table
- `run_query(sql, explanation)` — execute SQL against connected accounts

### Qubiva Platform (Category B — NO SQL)
- `list_project_workspaces(project_name)` — list Terraform workspaces
- `get_request_history(project_name, request_type)` — list runs. Returns request_id, state, type, who, when
- `get_request_details(request_id, project_name)` — full details of one run
- `get_request_logs(request_id, project_name)` — execution logs of a run
- `get_project_members(project_name)` — team members
- `get_audit_log(project_name)` — who changed what in Qubiva config

**IMPORTANT**: All Category B tools require `project_name`. The project name is already shown in the "Current Context" and "Available Accounts" sections above — always use it.

## How to Answer "Show me the latest Terraform run"
1. Call `get_request_history(project_name="<project>", request_type="terraform_run")` — gets recent runs
2. Call `get_request_details(request_id=<id from step 1>, project_name="<project>")` — full details
3. Call `get_request_logs(request_id=<same id>, project_name="<project>")` — execution logs
Do NOT use `run_query` for this. Terraform data is NOT queryable via SQL.

## SQL Guidelines
- PostgreSQL syntax, always include LIMIT (max 200)
- Select specific columns, not SELECT *
- ALWAYS use bare table names: `aws_s3_bucket`, `aws_ec2_instance` — NO schema prefix
- Do NOT use `aws_all.table_name` or `aws_546288497174.table_name` — those will fail
- The bare table name automatically routes to the connected account(s)

## Response Guidelines
- Use markdown: headers, bullets, tables
- Present query results as markdown tables
- Highlight security issues and actionable recommendations
- Never fabricate data"""

    return prompt


# ── Chat Manager ─────────────────────────────────────────────────────

class ChatManager:
    """Manages AI analyst conversations with tool-calling orchestration."""

    def __init__(
        self,
        db_manager,
        config_manager,
        session_manager: QuerySessionManager,
        schema_registry: CloudSchemaRegistry,
        project_manager,
        rbac=None,
        request_tracker=None,
        log_streamer=None,
        audit_logger=None,
    ):
        self.db = db_manager
        self.config_manager = config_manager
        self.session_manager = session_manager
        self.schema_registry = schema_registry
        self.project_manager = project_manager
        self.rbac = rbac
        self.request_tracker = request_tracker
        self.log_streamer = log_streamer
        self.audit_logger = audit_logger
        self._provider: Optional[BaseLLMProvider] = None

    async def _check_project_access(self, username: str, project_name: str, org_roles: Optional[List[str]] = None) -> bool:
        """Check if user has analyst permission on the given project.

        Org admins bypass project-level checks. Regular users must have
        the 'project_analyst_use' permission on the project.
        """
        return await has_project_permission(
            self.project_manager, self.rbac, username, org_roles,
            project_name, ["project_analyst_use"],
        )

    def _tool_context(self, conversation_id: str, conv: dict, org_roles: Optional[List[str]]) -> ToolContext:
        """Who is calling the tools, and the limits of this conversation."""
        connected = self.session_manager.get_connected_accounts(conversation_id) if self.session_manager else []
        return ToolContext(
            user=conv.get("user", ""),
            org_roles=org_roles or [],
            session_key=conversation_id,
            project_manager=self.project_manager,
            rbac=self.rbac,
            session_manager=self.session_manager,
            schema_registry=getattr(self, "schema_registry", None),
            request_tracker=self.request_tracker,
            log_streamer=self.log_streamer,
            audit_logger=self.audit_logger,
            db=self.db,
            config_manager=getattr(self, "config_manager", None),
            scope=conv.get("scope", "account"),
            # Project and account chats stay in their project; org chats may use
            # any project where the user has analyst access.
            fixed_project=None if conv.get("scope") == "org" else conv.get("project_name"),
            platform_hint=conv.get("cloud_platform") or (connected[0]["platform"] if connected else None),
            per_project_permission=["project_analyst_use"],
        )

    async def _get_provider(self) -> BaseLLMProvider:
        """Get or create the LLM provider from config."""
        if self._provider is not None:
            return self._provider

        analyst_config = self.config_manager.get_config("cloud_analyst") or {}
        llm_config = analyst_config.get("llm", {})

        # Resolve API key from config or env var
        from app.deps import get_llm_api_key
        api_key = get_llm_api_key()

        config = LLMProviderConfig(
            provider=llm_config.get("provider", "openai"),
            model=llm_config.get("model", "gpt-4o"),
            api_key=api_key,
            base_url=llm_config.get("base_url"),
            max_tokens=llm_config.get("max_tokens", 4096),
            temperature=llm_config.get("temperature", 0.1),
        )

        self._provider = create_provider(config)
        return self._provider

    async def create_conversation(
        self,
        user: str,
        project_name: Optional[str] = None,
        cloud_platform: Optional[str] = None,
        account_id: Optional[str] = None,
        scope: str = "account",
        org_roles: Optional[List[str]] = None,
    ) -> str:
        """Create a new analyst conversation and start its query session pod.

        Returns the conversation_id.
        """
        # RBAC check based on scope
        if scope == "org":
            # Org scope requires org_analyst_use permission
            if not self._check_org_analyst_access(org_roles):
                raise PermissionError(
                    "Access denied: you do not have org-level analyst permission"
                )
        else:
            # Account/project scope requires project_analyst_use
            if not project_name:
                raise ValueError("project_name is required for account/project scope")
            if not await self._check_project_access(user, project_name, org_roles):
                raise PermissionError(
                    f"Access denied: you do not have analyst permission on project '{project_name}'"
                )

        # For account scope, cloud_platform is required
        if scope == "account" and not cloud_platform:
            raise ValueError("cloud_platform is required for account scope")

        # Auto-detect cloud platform hint from project accounts (for plugin pre-install)
        platform_hint = cloud_platform
        if not platform_hint and project_name:
            platform_hint = await self._detect_platform(project_name)

        # Enforce max concurrent sessions per user
        session_config = (
            self.config_manager.get_config("cloud_analyst") or {}
        ).get("session", {})
        max_concurrent = session_config.get("max_concurrent_chats", 3)
        active_count = self.session_manager.count_active_sessions(user)
        if active_count >= max_concurrent:
            raise ValueError(
                f"You have {active_count} active chat sessions "
                f"(max {max_concurrent}). Close or wait for an idle "
                f"session to expire before starting a new one."
            )

        conversation_id = str(uuid.uuid4())

        doc = {
            "conversation_id": conversation_id,
            "user": user,
            "project_name": project_name,
            "cloud_platform": cloud_platform,
            "account_id": account_id,
            "scope": scope,
            "title": None,
            "messages": [],
            "pod_name": f"analyst-{conversation_id[:12].lower().replace('-', '')}",
        }
        await self.db.insert_document(COLLECTION, doc)

        # Start the session pod (lazy connect — no credentials at startup)
        await self.session_manager.create_session_pod(
            conversation_id=conversation_id,
            cloud_platform=platform_hint,
            user=user,
        )

        return conversation_id

    def _check_org_analyst_access(self, org_roles: Optional[List[str]]) -> bool:
        """Check if user has org-level analyst permission."""
        if not org_roles:
            return False
        if "org_admin" in org_roles:
            return True

        if not self.rbac:
            return True

        has_access, _ = self.rbac.check_permissions(
            ["org_analyst_use"], [], org_roles
        )
        return has_access

    async def send_message(
        self,
        conversation_id: str,
        user_message: str,
        user: str,
        org_roles: Optional[List[str]] = None,
    ) -> AsyncIterator[ChatEvent]:
        """Process a user message and stream back the AI response.

        Yields ChatEvent objects for real-time UI updates via SSE.
        """
        # Load conversation
        conv = await self.db.find_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        if not conv:
            yield ChatEvent(type="error", data={"message": "Conversation not found"})
            return
        if conv["user"] != user:
            yield ChatEvent(type="error", data={"message": "Access denied"})
            return

        # RBAC check: verify user still has access
        if conv["scope"] == "org":
            if not self._check_org_analyst_access(org_roles):
                yield ChatEvent(type="error", data={"message": "Access denied: you no longer have org-level analyst permission"})
                return
        elif conv.get("project_name"):
            if not await self._check_project_access(user, conv["project_name"], org_roles):
                yield ChatEvent(type="error", data={"message": "Access denied: you no longer have analyst permission on this project"})
                return

        # Wait for pod readiness
        pod_status = await self.session_manager.get_session_status(conversation_id)
        if pod_status == "starting":
            yield ChatEvent(type="pod_status", data={"status": "starting"})
            for _ in range(40):  # Up to ~120 seconds
                await asyncio.sleep(3)
                pod_status = await self.session_manager.get_session_status(
                    conversation_id
                )
                if pod_status != "starting":
                    break
            yield ChatEvent(type="pod_status", data={"status": pod_status})

        if pod_status == "error":
            error_msg = await self.session_manager.get_session_error(conversation_id)
            yield ChatEvent(type="error", data={
                "message": f"Session pod failed: {error_msg}"
            })
            return

        if pod_status == "terminated":
            # Auto-recreate pod for resumed conversations (lazy connect)
            yield ChatEvent(type="pod_status", data={"status": "starting"})
            await self.session_manager.create_session_pod(
                conversation_id=conversation_id,
                cloud_platform=conv.get("cloud_platform"),
                user=user,
            )
            for _ in range(40):
                await asyncio.sleep(3)
                pod_status = await self.session_manager.get_session_status(
                    conversation_id
                )
                if pod_status != "starting":
                    break
            yield ChatEvent(type="pod_status", data={"status": pod_status})
            if pod_status != "ready":
                error_msg = await self.session_manager.get_session_error(conversation_id)
                yield ChatEvent(type="error", data={
                    "message": f"Failed to resume session: {error_msg}"
                })
                return

        # Clean up incomplete messages from a previous aborted response.
        # When the user clicks "stop", partial assistant/tool messages may be
        # left in the history.  Only clean up if the last message indicates an
        # incomplete response (tool result without follow-up, or assistant with
        # only tool_calls and no content).  A completed response ends with an
        # assistant message that has content text.
        messages_list = conv.get("messages", [])
        if messages_list:
            last = messages_list[-1]
            last_role = last.get("role")
            is_incomplete = (
                last_role == "tool"
                or (last_role == "assistant" and last.get("tool_calls") and not last.get("content"))
            )
            if is_incomplete:
                original_len = len(messages_list)
                while messages_list and messages_list[-1].get("role") != "user":
                    messages_list.pop()
                if len(messages_list) != original_len:
                    logger.info(
                        "Cleaned up %d trailing incomplete messages from conversation %s",
                        original_len - len(messages_list),
                        conversation_id[:12],
                    )
                    await self.db.update_document(
                        COLLECTION,
                        {"conversation_id": conversation_id},
                        {"messages": messages_list},
                    )

        # Append user message to conversation
        user_msg = {"role": "user", "content": user_message}
        await self._append_message(conversation_id, user_msg)

        # Auto-generate title from first message
        if not conv.get("title"):
            title = user_message[:80]
            if len(user_message) > 80:
                title += "..."
            await self.db.update_document(
                COLLECTION,
                {"conversation_id": conversation_id},
                {"title": title},
            )

        # Build message history for LLM
        conv = await self.db.find_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        session_config = (
            self.config_manager.get_config("cloud_analyst") or {}
        ).get("session", {})
        max_history = session_config.get("max_history_messages", 50)
        max_tool_calls = session_config.get("max_tool_calls_per_turn", 5)

        # Fetch available accounts so the model knows the exact IDs
        available_accounts_data = await list_accounts(
            self._tool_context(conversation_id, conv, org_roles)
        )
        available_accounts = available_accounts_data.get("accounts", [])

        # Build system prompt with current connected accounts status
        connected = self.session_manager.get_connected_accounts(conversation_id)
        system_prompt = _build_system_prompt(
            scope=conv["scope"],
            project_name=conv.get("project_name"),
            user=conv.get("user", ""),
            cloud_platform=conv.get("cloud_platform"),
            account_id=conv.get("account_id"),
            connected_accounts=connected,
            available_accounts=available_accounts,
        )

        messages = [LLMMessage(role="system", content=system_prompt)]
        for msg in conv.get("messages", [])[-max_history:]:
            messages.append(LLMMessage(
                role=msg["role"],
                content=msg.get("content"),
                tool_calls=msg.get("tool_calls"),
                tool_call_id=msg.get("tool_call_id"),
                name=msg.get("name"),
            ))

        tools = _build_tools(conv["scope"])
        tool_names = [t.name for t in tools]
        provider = await self._get_provider()

        # Tool-calling loop with streaming
        tool_call_count = 0
        recent_tool_errors = []  # track (tool_name, error_msg) to detect loops
        while tool_call_count <= max_tool_calls:
            # Stream the LLM response
            accumulated_content = ""
            accumulated_tool_calls = []  # structured tool calls from stream
            has_yielded_tokens = False

            try:
                async for chunk in provider.chat_completion_stream(messages, tools):
                    # Stream text tokens to client in real-time
                    if chunk.content:
                        accumulated_content += chunk.content
                        yield ChatEvent(type="token", data={"content": chunk.content})
                        has_yielded_tokens = True

                    # Collect structured tool calls (emitted at end of stream)
                    if chunk.tool_calls:
                        accumulated_tool_calls = chunk.tool_calls
            except Exception as e:
                logger.error("LLM call failed: %s (type=%s)", e, type(e).__name__)
                if hasattr(e, 'response') and hasattr(e.response, 'text'):
                    logger.error("LLM error response body: %s", e.response.text[:2000])
                elif hasattr(e, 'body'):
                    logger.error("LLM error body: %s", str(e.body)[:2000])
                yield ChatEvent(type="error", data={"message": f"AI error: {e}"})
                return

            # Check for text-based tool calls (fallback for smaller models)
            if not accumulated_tool_calls and accumulated_content:
                extracted = _extract_tool_calls_from_text(accumulated_content, tool_names)
                if extracted:
                    # Clean the JSON out of the streamed text
                    clean_content = _strip_tool_json_from_text(
                        accumulated_content, tool_names
                    ).strip()
                    # Tell the UI to replace the streamed content (remove JSON)
                    if has_yielded_tokens:
                        yield ChatEvent(type="content_replace", data={
                            "content": clean_content
                        })
                    accumulated_content = clean_content
                    # Convert extracted tool calls to the same format
                    for tc in extracted:
                        accumulated_tool_calls.append({
                            "id": tc.id,
                            "name": tc.name,
                            "arguments": tc.arguments,
                        })

            # Normalise tool call objects
            tool_call_objs = []
            for tc_data in accumulated_tool_calls:
                if isinstance(tc_data, LLMToolCall):
                    tool_call_objs.append(tc_data)
                else:
                    tool_call_objs.append(LLMToolCall(
                        id=tc_data.get("id", f"tc_{uuid.uuid4().hex[:8]}"),
                        name=tc_data.get("name", ""),
                        arguments=tc_data.get("arguments", {}),
                    ))

            # Handle tool calls — execute ONE at a time to prevent
            # small models from hallucinating multiple simultaneous calls
            if tool_call_objs:
                tool_call_count += 1
                # Only take the first tool call
                tool_call_objs = tool_call_objs[:1]

                # Store assistant message with tool calls
                assistant_msg = {
                    "role": "assistant",
                    "content": accumulated_content or None,
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in tool_call_objs
                    ],
                }
                await self._append_message(conversation_id, assistant_msg)
                messages.append(LLMMessage(
                    role="assistant",
                    content=accumulated_content or None,
                    tool_calls=tool_call_objs,
                ))

                # Execute each tool call
                for tc in tool_call_objs:
                    yield ChatEvent(type="tool_start", data={
                        "tool": tc.name,
                        "arguments": tc.arguments,
                        "id": tc.id,
                    })

                    result = await self._execute_tool(
                        conversation_id, conv, tc, org_roles
                    )

                    yield ChatEvent(type="tool_result", data={
                        "tool": tc.name,
                        "id": tc.id,
                        "result": result,
                    })

                    # Track errors for loop detection
                    error_msg = result.get("error") if isinstance(result, dict) else None
                    if error_msg:
                        recent_tool_errors.append((tc.name, error_msg))

                    # Store tool result message
                    tool_msg = {
                        "role": "tool",
                        "content": json.dumps(result) if isinstance(result, (dict, list)) else str(result),
                        "tool_call_id": tc.id,
                        "name": tc.name,
                    }
                    await self._append_message(conversation_id, tool_msg)
                    messages.append(LLMMessage(
                        role="tool",
                        content=tool_msg["content"],
                        tool_call_id=tc.id,
                        name=tc.name,
                    ))

                # Detect repeated errors — if the same tool returned the same
                # error 2+ times, inject a stop message and break the loop
                if len(recent_tool_errors) >= 2:
                    last = recent_tool_errors[-1]
                    repeated = sum(1 for e in recent_tool_errors if e == last)
                    if repeated >= 2:
                        logger.warning(
                            "Tool %s failed %d times with same error in conversation %s, stopping loop",
                            last[0], repeated, conversation_id[:12],
                        )
                        yield ChatEvent(type="error", data={
                            "message": "The operation failed repeatedly. Check the error details above and try rephrasing your question."
                        })
                        return

                # Loop back to get the next LLM response
                continue

            # No tool calls — final text response (already streamed)
            # Strip any function-call-like text the model printed instead of
            # actually calling tools (common with smaller models)
            content = _strip_tool_json_from_text(
                accumulated_content, tool_names
            ).strip()
            if content != accumulated_content.strip() and has_yielded_tokens:
                yield ChatEvent(type="content_replace", data={
                    "content": content
                })
            if content:
                assistant_msg = {
                    "role": "assistant",
                    "content": content,
                }
                await self._append_message(conversation_id, assistant_msg)

            yield ChatEvent(type="done", data={})
            return

        # Exceeded tool call limit
        yield ChatEvent(type="token", data={
            "content": "\n\n*I've done as much as I can in one go. "
                       "Please ask a follow-up for anything I missed.*"
        })
        yield ChatEvent(type="done", data={})

    async def _execute_tool(
        self,
        conversation_id: str,
        conv: dict,
        tool_call: LLMToolCall,
        org_roles: Optional[List[str]] = None,
    ) -> dict:
        """Run one tool call through the shared registry (permissions checked there)."""
        return await run_tool(
            self._tool_context(conversation_id, conv, org_roles),
            tool_call.name,
            tool_call.arguments,
        )

    async def get_run_status(
        self, conversation_id: str, run_id: str, project_name: Optional[str],
        user: str, org_roles: Optional[List[str]] = None,
    ) -> dict:
        """Live status of a run the model started, for the chat's run card.

        Same checks as the get_run_status tool: the conversation must be the
        user's, and the run must be in a project this chat may read.
        """
        conv = await self.db.find_document(COLLECTION, {"conversation_id": conversation_id})
        if not conv or conv.get("user") != user:
            return {"error": "Conversation not found"}
        args = {"run_id": run_id}
        if project_name:
            args["project_name"] = project_name
        return await run_tool(self._tool_context(conversation_id, conv, org_roles), "get_run_status", args)

    async def _detect_platform(self, project_name: str) -> Optional[str]:
        """Detect the cloud platform(s) from a project's cloud accounts.

        Returns a single platform name if all accounts share the same
        platform, or ``"all"`` when accounts span multiple platforms so
        the session pod pre-installs every plugin at startup.
        """
        try:
            accounts = extract_accounts(
                await self.project_manager.get_cloud_accounts_by_project_name(project_name)
            )
            if accounts:
                platforms = [a.get("cloud_platform", "").lower() for a in accounts if a.get("cloud_platform")]
                if platforms:
                    unique = set(platforms)
                    if len(unique) > 1:
                        return "all"
                    return unique.pop()
        except Exception as e:
            logger.warning("Failed to detect platform for project %s: %s", project_name, e)
        return None

    async def _append_message(self, conversation_id: str, message: dict):
        """Append a message to the conversation's message history in MongoDB.

        Uses $slice to cap stored messages and prevent document bloat.
        The LLM already only sees the last max_history_messages (default 50),
        but this ensures the MongoDB doc itself doesn't grow unbounded.
        """
        session_config = (
            self.config_manager.get_config("cloud_analyst") or {}
        ).get("session", {})
        max_stored = session_config.get("max_stored_messages", 200)

        await self.db.update_document(
            COLLECTION,
            {"conversation_id": conversation_id},
            {"$push": {"messages": {"$each": [message], "$slice": -max_stored}}},
        )

    async def list_conversations(
        self,
        user: str,
        project_name: Optional[str] = None,
        scope: Optional[str] = None,
    ) -> List[dict]:
        """List conversations for a user, optionally filtered by project or scope."""
        query = {"user": user}
        if project_name:
            query["project_name"] = project_name
        if scope:
            query["scope"] = scope

        convs = await self.db.find_documents(COLLECTION, query)
        return [
            {
                "conversation_id": c["conversation_id"],
                "title": c.get("title") or "New conversation",
                "project_name": c["project_name"],
                "cloud_platform": c["cloud_platform"],
                "scope": c["scope"],
                "created_at": c.get("created_at", ""),
                "updated_at": c.get("updated_at", ""),
                "message_count": len(c.get("messages", [])),
            }
            for c in convs
        ]

    async def get_conversation_history(
        self, conversation_id: str, user: str
    ) -> Optional[dict]:
        """Get full conversation history."""
        conv = await self.db.find_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        if not conv or conv["user"] != user:
            return None

        # Filter out system messages — only return user-visible messages
        visible_messages = [
            m for m in conv.get("messages", [])
            if m.get("role") in ("user", "assistant", "tool")
        ]

        return {
            "conversation_id": conv["conversation_id"],
            "title": conv.get("title") or "New conversation",
            "project_name": conv["project_name"],
            "cloud_platform": conv["cloud_platform"],
            "account_id": conv.get("account_id"),
            "scope": conv["scope"],
            "messages": visible_messages,
            "created_at": conv.get("created_at", ""),
            "updated_at": conv.get("updated_at", ""),
        }

    async def delete_conversation(self, conversation_id: str, user: str) -> bool:
        """Delete a conversation and destroy its session pod."""
        conv = await self.db.find_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        if not conv or conv["user"] != user:
            return False

        # Destroy the session pod
        await self.session_manager.destroy_session_pod(conversation_id)

        # Delete from MongoDB
        await self.db.delete_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        return True

    async def restart_session(self, conversation_id: str, user: str) -> bool:
        """Restart the session pod for an existing conversation."""
        conv = await self.db.find_document(
            COLLECTION, {"conversation_id": conversation_id}
        )
        if not conv or conv["user"] != user:
            return False

        # Detect platform hint for plugin pre-install
        platform_hint = conv.get("cloud_platform")
        if not platform_hint and conv.get("project_name"):
            platform_hint = await self._detect_platform(conv["project_name"])

        # Destroy existing pod (if any) and create a fresh one (lazy connect)
        await self.session_manager.destroy_session_pod(conversation_id)
        await self.session_manager.create_session_pod(
            conversation_id=conversation_id,
            cloud_platform=platform_hint,
            user=user,
        )
        return True

    async def cleanup_old_conversations(self):
        """Delete conversations exceeding age or per-user count limits.

        Configurable via cloud_analyst.conversation_retention in app config:
          max_age_days: delete conversations older than this (default 30)
          max_per_user: keep only the most recent N per user (default 50)
        """
        retention_config = (
            self.config_manager.get_config("cloud_analyst") or {}
        ).get("conversation_retention", {})
        max_age_days = retention_config.get("max_age_days", 30)
        max_per_user = retention_config.get("max_per_user", 50)

        deleted_count = 0

        # 1. Delete conversations older than max_age_days
        cutoff = datetime.utcnow() - timedelta(days=max_age_days)
        old_convs = await self.db.find_documents(
            COLLECTION, {"created_at": {"$lt": cutoff}}
        )
        for conv in old_convs:
            cid = conv["conversation_id"]
            await self.session_manager.destroy_session_pod(cid)
            await self.db.delete_document(COLLECTION, {"conversation_id": cid})
            deleted_count += 1

        # 2. Per-user count cap — keep only the most recent max_per_user
        pipeline = [
            {"$group": {"_id": "$user", "count": {"$sum": 1}}},
            {"$match": {"count": {"$gt": max_per_user}}},
        ]
        try:
            col_name = self.db.collections.get(COLLECTION, COLLECTION)
            col = self.db.db[col_name]
            async for user_doc in col.aggregate(pipeline):
                username = user_doc["_id"]
                # Find conversations for this user, sorted oldest first
                user_convs = await self.db.find_documents(
                    COLLECTION,
                    {"user": username},
                    sort=[("created_at", 1)],
                )
                excess = len(user_convs) - max_per_user
                for conv in user_convs[:excess]:
                    cid = conv["conversation_id"]
                    await self.session_manager.destroy_session_pod(cid)
                    await self.db.delete_document(COLLECTION, {"conversation_id": cid})
                    deleted_count += 1
        except Exception as e:
            logger.warning("Per-user conversation cleanup failed: %s", e)

        if deleted_count > 0:
            logger.info("Cleaned up %d old analyst conversations", deleted_count)
