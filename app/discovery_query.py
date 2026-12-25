"""
Discovery and cost SQL builders.

Pure functions with no app dependencies, so the same SQL the app sends to the
discovery runner can be exercised by the compatibility check (compat/compat.py).

Discovery reads columns through ``to_jsonb(<table>)->>'<col>'`` so that a
column missing from a table (e.g. aws_ecs_task has no 'title') does not make
the query fail.
"""
from typing import Callable, Dict, List

SUPPORTED_PLATFORMS = ("aws", "azure", "gcp")


def _exprs(cloud: str) -> Dict[str, Callable[[str], str]]:
    if cloud == "aws":
        return {
            "title": lambda rt: (
                f"COALESCE(  to_jsonb({rt})->>'title',  to_jsonb({rt})->>'name',"
                f"  to_jsonb({rt})->>'arn',  to_jsonb({rt})->>'id')"
            ),
            "region": lambda rt: f"COALESCE(to_jsonb({rt})->>'region', 'global') AS region",
            "tags": lambda rt: f"COALESCE(to_jsonb({rt})->>'tags', '{{}}')",
            "account": lambda rt: f"COALESCE(to_jsonb({rt})->>'account_id', '') AS account_id",
        }
    if cloud == "azure":
        return {
            "title": lambda rt: (
                f"COALESCE(  to_jsonb({rt})->>'title',  to_jsonb({rt})->>'name',  to_jsonb({rt})->>'id')"
            ),
            "region": lambda rt: (
                f"COALESCE(to_jsonb({rt})->>'region', to_jsonb({rt})->>'location', 'global') AS region"
            ),
            "tags": lambda rt: f"COALESCE(to_jsonb({rt})->>'tags', '{{}}')",
            "account": lambda rt: f"COALESCE(to_jsonb({rt})->>'subscription_id', '') AS account_id",
        }
    if cloud == "gcp":
        return {
            "title": lambda rt: (
                f"COALESCE(  to_jsonb({rt})->>'title',  to_jsonb({rt})->>'name',  to_jsonb({rt})->>'id')"
            ),
            "region": lambda rt: (
                f"COALESCE(to_jsonb({rt})->>'location', to_jsonb({rt})->>'region', 'global') AS region"
            ),
            # GCP uses 'labels' for resource metadata; fall back to 'tags' then empty
            "tags": lambda rt: f"COALESCE(to_jsonb({rt})->>'labels', to_jsonb({rt})->>'tags', '{{}}')",
            "account": lambda rt: f"COALESCE(to_jsonb({rt})->>'project', '') AS account_id",
        }
    raise ValueError(f"Unsupported cloud platform: {cloud}")


def build_table_select(cloud_platform: str, table: str) -> str:
    """SELECT for one resource type, as used inside the discovery UNION."""
    e = _exprs(cloud_platform.lower())
    return f"""
            (
            SELECT
                '{table}' AS resource_type,
                {e['title'](table)} AS resource_id,
                {e['title'](table)} AS resource_name,
                {e['region'](table)},
                {e['tags'](table)} AS tags,
                {e['account'](table)}
            FROM {table}
            )
            """.strip()


def build_discovery_query(cloud_platform: str, resource_types: List[str]) -> str:
    """Full discovery query: one SELECT per resource type, UNION ALL'd."""
    if not resource_types:
        raise ValueError(f"No resource types available for platform: {cloud_platform}")
    parts = [build_table_select(cloud_platform, rt) for rt in resource_types]
    return (
        "SELECT resource_type, resource_id, resource_name, region, tags, account_id\n"
        "FROM (\n  " + "\n  UNION ALL\n  ".join(parts) + "\n) q\n"
        "WHERE resource_id IS NOT NULL AND resource_id <> ''"
    )


def build_table_queries(cloud_platform: str, resource_types: List[str]) -> List[Dict[str, str]]:
    """One standalone query per resource type (same columns and filter as the UNION),
    for runners that execute them separately: [{"resource_type", "sql"}]."""
    if not resource_types:
        raise ValueError(f"No resource types available for platform: {cloud_platform}")
    return [
        {
            "resource_type": rt,
            "sql": (
                "SELECT resource_type, resource_id, resource_name, region, tags, account_id\n"
                f"FROM {build_table_select(cloud_platform, rt)} q\n"
                "WHERE resource_id IS NOT NULL AND resource_id <> ''"
            ),
        }
        for rt in resource_types
    ]


_COST_QUERIES = {
    "aws": """
            SELECT
                service,
                SUM(unblended_cost_amount) as total_cost,
                period_start,
                period_end
            FROM aws_cost_by_service_monthly
            WHERE period_start >= CURRENT_DATE - INTERVAL '30 days'
            GROUP BY service, period_start, period_end
            ORDER BY total_cost DESC
            """,
    "azure": """
            SELECT
                service_name as service,
                SUM(cost) as total_cost,
                usage_start as period_start,
                usage_end as period_end
            FROM azure_consumption_usage
            WHERE usage_start >= CURRENT_DATE - INTERVAL '30 days'
            GROUP BY service_name, usage_start, usage_end
            ORDER BY total_cost DESC
            """,
    "gcp": """
            SELECT
                service_description as service,
                SUM(cost) as total_cost,
                usage_start_time as period_start,
                usage_end_time as period_end
            FROM gcp_billing_budget
            WHERE usage_start_time >= CURRENT_TIMESTAMP - INTERVAL '30 days'
            GROUP BY service_description, usage_start_time, usage_end_time
            ORDER BY total_cost DESC
            """,
}


def build_cost_query(cloud_platform: str) -> str:
    query = _COST_QUERIES.get(cloud_platform.lower())
    if query is None:
        raise ValueError(f"Cost query not supported for: {cloud_platform}")
    return query
