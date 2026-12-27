"""Shared AI tools (Cloud Analyst now, MCP next). Importing this package
registers every tool."""

from app.tools.registry import REGISTRY, ToolContext, ToolSpec, listed_tools, run_tool
from app.tools import cloud_tools, platform_tools, data_tools, action_tools  # noqa: F401  (registers the tools)
from app.tools.cloud_tools import list_accounts

# Order the tools are offered to the Cloud Analyst model in (the first eleven
# are its original tools, unchanged).
ANALYST_TOOL_ORDER = [
    "list_available_accounts",
    "connect_account",
    "search_tables",
    "get_table_schema",
    "run_query",
    "list_project_workspaces",
    "get_request_history",
    "get_request_details",
    "get_request_logs",
    "get_project_members",
    "get_audit_log",
    # Stored data (instant)
    "get_inventory_summary",
    "find_resources",
    "get_costs",
    "get_compliance_results",
    "list_open_alerts",
    # Runs
    "get_run_status",
    "get_plan",
    "list_benchmarks",
    "start_benchmark",
    "start_plan",
]

__all__ = ["REGISTRY", "ToolContext", "ToolSpec", "listed_tools", "run_tool", "list_accounts", "ANALYST_TOOL_ORDER"]
