"""Cloud tools: accounts and live SQL against connected accounts.

Benchmarks run through the normal runner (action_tools.start_benchmark); the
old in-pod benchmark commands no longer exist in the query engine."""

import logging
from typing import Optional

from app.tools.registry import ToolContext, tool

logger = logging.getLogger("uvicorn.error")


def extract_accounts(result) -> list:
    """Account list from get_cloud_accounts_by_project_name, which returns a
    list or (ok, list | error message)."""
    if isinstance(result, list):
        return result
    if isinstance(result, tuple):
        ok, data = result
        if ok and isinstance(data, list):
            return data
    return []


def _platform(ctx: ToolContext, args: Optional[dict] = None) -> Optional[str]:
    """Platform for schema lookups: as asked, the chat's own, else the first connected account's."""
    if args and args.get("platform"):
        return str(args["platform"]).lower()
    if ctx.platform_hint:
        return ctx.platform_hint
    connected = ctx.session_manager.get_connected_accounts(ctx.session_key) if ctx.session_manager else []
    return connected[0]["platform"] if connected else None


async def list_accounts(ctx: ToolContext) -> dict:
    """Cloud accounts the caller may use (also used to brief the model)."""
    try:
        if not ctx.fixed_project:
            all_accounts = []
            projects = await ctx.accessible_projects()
            for proj_name in projects:
                for a in extract_accounts(await ctx.project_manager.get_cloud_accounts_by_project_name(proj_name)):
                    all_accounts.append({
                        "account_id": a.get("account_id"),
                        "cloud_platform": a.get("cloud_platform"),
                        "alias": a.get("alias", ""),
                        "project_name": proj_name,
                    })
            return {"accounts": all_accounts, "projects": projects, "scope": ctx.scope}

        project_name = ctx.fixed_project
        accounts = extract_accounts(await ctx.project_manager.get_cloud_accounts_by_project_name(project_name))
        return {
            "accounts": [
                {
                    "account_id": a.get("account_id"),
                    "cloud_platform": a.get("cloud_platform"),
                    "alias": a.get("alias", ""),
                    "project_name": project_name,
                }
                for a in accounts
            ],
            "projects": [project_name],
            "scope": ctx.scope,
        }
    except Exception as e:
        return {"error": f"Failed to list accounts: {e}"}


async def find_project_for_account(ctx: ToolContext, platform: str, account_id: str) -> Optional[str]:
    """Which of the user's projects holds this account (org chats)."""
    try:
        for proj_name in await ctx.accessible_projects():
            for a in extract_accounts(await ctx.project_manager.get_cloud_accounts_by_project_name(proj_name)):
                if a.get("account_id") == account_id and (a.get("cloud_platform") or "").lower() == platform:
                    return proj_name
    except Exception as e:
        logger.warning("Failed to find project for account %s: %s", account_id, e)
    return None


@tool(
    "list_available_accounts",
    "List cloud accounts the user can access. Returns account IDs, "
    "cloud platforms, project names, and aliases. Use this to show "
    "the user what accounts are available before connecting to them. "
    "This reads metadata from the database — no live cloud connection needed.",
)
async def _list_available_accounts(ctx: ToolContext, args: dict):
    return await list_accounts(ctx)


@tool("list_cloud_accounts", "Legacy alias of list_available_accounts.", listed=False)
async def _list_cloud_accounts(ctx: ToolContext, args: dict):
    return await list_accounts(ctx)


@tool(
    "connect_account",
    "Connect a cloud account to this session so you can run queries "
    "against it. You MUST call this before running any SQL query. "
    "Pass the platform (aws/gcp/azure) and account_id. After connecting, "
    "use bare table names in queries (e.g. aws_s3_bucket, NOT "
    "aws_123456789.aws_s3_bucket). Do NOT use schema prefixes.",
    {
        "type": "object",
        "properties": {
            "platform": {"type": "string", "description": "Cloud platform: aws, gcp, or azure"},
            "account_id": {"type": "string", "description": "The cloud account ID to connect"},
        },
        "required": ["platform", "account_id"],
    },
)
async def _connect_account(ctx: ToolContext, args: dict):
    platform = (args.get("platform") or "").lower()
    account_id = args.get("account_id") or ""
    if not platform or not account_id:
        return {"error": "Both platform and account_id are required"}
    if platform not in ("aws", "gcp", "azure"):
        return {"error": f"Unsupported platform: {platform}. Use aws, gcp, or azure."}

    project_name = ctx.fixed_project
    if not project_name:
        project_name = await find_project_for_account(ctx, platform, account_id)
        if not project_name:
            return {"error": f"Account {account_id} not found in any accessible project"}
    # Live queries use the account's cloud credentials: Cloud Analyst permission
    # on its project (already checked per message in Analyst chats; MCP relies on this).
    if not await ctx.can(project_name, ["project_analyst_use"]):
        return {"error": f"You do not have analyst permission on project '{project_name}'."}

    return await ctx.session_manager.connect_account(
        conversation_id=ctx.session_key,
        platform=platform,
        account_id=account_id,
        project_name=project_name,
    )


@tool(
    "search_tables",
    "Search for cloud resource tables matching keywords. Use this to "
    "find which tables are available for querying cloud resources. "
    "Returns table names, descriptions, and column counts. "
    "This searches the static schema registry — no connection needed.",
    {
        "type": "object",
        "properties": {
            "keywords": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Keywords to search for (e.g. ['s3', 'bucket'] or ['ec2', 'instance', 'public'])",
            },
            "platform": {"type": "string", "description": "aws, gcp or azure (optional; default: the connected account's)."},
        },
        "required": ["keywords"],
    },
)
async def _search_tables(ctx: ToolContext, args: dict):
    return {"tables": ctx.schema_registry.search_tables(_platform(ctx, args), args.get("keywords", []), limit=15)}


@tool(
    "get_table_schema",
    "Get the full column schema for a specific cloud resource table. "
    "Returns column names, types, and descriptions. Use this "
    "after search_tables to understand the available columns "
    "before writing a query.",
    {
        "type": "object",
        "properties": {
            "table_name": {"type": "string", "description": "The exact table name (e.g. 'aws_s3_bucket')"},
            "platform": {"type": "string", "description": "aws, gcp or azure (optional; default: from the table name)."},
        },
        "required": ["table_name"],
    },
)
async def _get_table_schema(ctx: ToolContext, args: dict):
    table_name = args.get("table_name", "")
    platform = _platform(ctx, args) or (table_name.split("_", 1)[0] if "_" in table_name else None)
    schema = ctx.schema_registry.get_table_schema(platform, table_name)
    if schema:
        return schema
    return {"error": f"Table '{table_name}' not found in schema registry"}


@tool(
    "run_query",
    "Execute a SQL query against connected cloud accounts. "
    "You must connect_account first. Use PostgreSQL-compatible "
    "syntax. Always include a LIMIT clause (max 200 rows) and select "
    "only needed columns. Provide a brief explanation of what the query does.",
    {
        "type": "object",
        "properties": {
            "sql": {"type": "string", "description": "The SQL query to execute"},
            "explanation": {"type": "string", "description": "Brief explanation of what this query does"},
        },
        "required": ["sql", "explanation"],
    },
)
async def _run_query(ctx: ToolContext, args: dict):
    sql = args.get("sql", "")
    result = await ctx.session_manager.execute_query(ctx.session_key, sql)
    if result.error:
        return {"error": result.error, "sql": sql}
    return {
        "columns": result.columns,
        "rows": result.rows,
        "row_count": result.row_count,
        "truncated": result.truncated,
        "sql": sql,
        "explanation": args.get("explanation", ""),
    }
