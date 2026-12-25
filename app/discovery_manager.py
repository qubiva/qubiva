"""
Discovery Manager
Uses to_jsonb() to safely extract columns from cloud resource tables,
handling cases where columns may not exist (e.g., aws_ecs_task has no 'title')
"""

from typing import Dict, List, Tuple, Optional
from datetime import datetime
import json
import logging
import os

from app import discovery_query

logger = logging.getLogger('uvicorn.error')
logger.setLevel(logging.DEBUG)


class DiscoveryManager:
    """
    Manages cloud resource discovery operations.
    Builds queries, fetches results from local filesystem, parses and structures data.
    """

    def __init__(self, db_manager, config_manager):
        self.db_manager = db_manager
        self.config_manager = config_manager
        self.artifacts_base = os.getenv('ARTIFACTS_STORAGE_PATH', '/app/data/artifacts')
        self.artifacts_prefix = os.getenv('ARTIFACTS_PREFIX', 'query-results')
        self.collection_name = 'discovery_configs'

    # ==================== Resource Type Management ====================

    _resource_types_cache: Dict[str, Dict[str, str]] = {}

    def get_available_resource_types(self, cloud_platform: str) -> Dict[str, str]:
        """
        Resource types offered for discovery: {table_name: description}.

        Generated from the query engine plugins in this release's runner image
        (app/schemas/<platform>_resource_types.json, written by `compat.py resource-types`
        at release), so new plugin tables appear without editing any list.
        """
        platform = cloud_platform.lower()
        if platform not in self._resource_types_cache:
            path = os.path.join(os.path.dirname(__file__), "schemas", f"{platform}_resource_types.json")
            try:
                with open(path, encoding="utf-8") as f:
                    self._resource_types_cache[platform] = json.load(f).get("resource_types", {})
            except FileNotFoundError:
                logger.warning(f"No resource types file for platform: {cloud_platform} ({path})")
                return {}
        return self._resource_types_cache[platform]

    async def get_selected_resource_types(
        self,
        project_name: str,
        cloud_platform: str,
        account_id: str
    ) -> Optional[List[str]]:
        """
        Get user's selected resource types from MongoDB.
        Returns None if not configured yet.
        """
        try:
            config = await self.db_manager.find_document(
                self.collection_name,
                {
                    'project_name': project_name,
                    'cloud_platform': cloud_platform.lower(),
                    'account_id': account_id
                }
            )

            if config:
                return config.get('selected_resource_types', [])

            return None

        except Exception as e:
            logger.error(f"Failed to get selected resource types: {str(e)}")
            return None

    async def save_selected_resource_types(
        self,
        project_name: str,
        cloud_platform: str,
        account_id: str,
        selected_resource_types: List[str]
    ) -> Tuple[bool, str]:
        """
        Save user's selected resource types to MongoDB.
        """
        try:
            available_types = self.get_available_resource_types(cloud_platform)

            if not available_types:
                return False, f"No resource types available for platform: {cloud_platform}"

            invalid_types = [rt for rt in selected_resource_types if rt not in available_types]
            if invalid_types:
                return False, f"Invalid resource types: {', '.join(invalid_types)}"

            filter_query = {
                'project_name': project_name,
                'cloud_platform': cloud_platform.lower(),
                'account_id': account_id
            }

            update_data = {
                'project_name': project_name,
                'cloud_platform': cloud_platform.lower(),
                'account_id': account_id,
                'selected_resource_types': selected_resource_types,
                'updated_at': datetime.utcnow().isoformat()
            }

            existing = await self.db_manager.find_document(self.collection_name, filter_query)

            if existing:
                await self.db_manager.update_document(
                    self.collection_name,
                    filter_query,
                    update_data
                )
            else:
                update_data['created_at'] = datetime.utcnow().isoformat()
                await self.db_manager.insert_document(self.collection_name, update_data)

            logger.info(f"Saved discovery config for {project_name}/{cloud_platform}/{account_id}")
            return True, "Discovery configuration saved successfully"

        except Exception as e:
            logger.error(f"Failed to save selected resource types: {str(e)}")
            return False, f"Failed to save configuration: {str(e)}"

    # ==================== Query Building ====================

    async def build_discovery_query(
        self,
        cloud_platform: str,
        project_name: str = None,
        account_id: str = None
    ) -> str:
        """
        Build discovery query for a cloud platform.

        Rules:
        - Use real columns for region/tags/account_id to preserve plugin-provided values.
        - Use to_jsonb(table)->>'title' ONLY for title (and as a fallback id/name),
        because some tables (e.g., aws_ecs_task) don't have a 'title' column.
        - Filter out NULL/empty resource_id at the end.
        """
        resource_types = await self.resolve_resource_types(cloud_platform, project_name, account_id)

        # SQL lives in app/discovery_query.py so the compatibility check runs the same queries.
        full_query = discovery_query.build_discovery_query(cloud_platform, list(resource_types))
        logger.debug(f"Built discovery query for {cloud_platform} with {len(resource_types)} resource types")
        return full_query

    async def build_table_queries(
        self,
        cloud_platform: str,
        project_name: str = None,
        account_id: str = None
    ) -> list:
        """One query per resource type, so the runner can run them separately
        and a single failing type does not fail the whole discovery."""
        resource_types = await self.resolve_resource_types(cloud_platform, project_name, account_id)
        return discovery_query.build_table_queries(cloud_platform, list(resource_types))

    async def resolve_resource_types(
        self,
        cloud_platform: str,
        project_name: str = None,
        account_id: str = None
    ) -> list:
        """Selected resource types for the account, or all available ones when no account is given."""
        if project_name and account_id:
            resource_types = await self.get_selected_resource_types(
                project_name, cloud_platform, account_id
            )
            if not resource_types:
                raise ValueError(
                    "No resource types configured for discovery. "
                    "Please configure resource types before running discovery."
                )
            # Saved selections can include types a later release no longer offers
            # (removed from the plugin, or not listable); skip those.
            available = self.get_available_resource_types(cloud_platform)
            dropped = [rt for rt in resource_types if rt not in available]
            if dropped:
                logger.warning(
                    f"Skipping {len(dropped)} saved resource types no longer offered for "
                    f"{cloud_platform}: {', '.join(dropped)}"
                )
                resource_types = [rt for rt in resource_types if rt in available]
                if not resource_types:
                    raise ValueError(
                        "None of the selected resource types are available in this version. "
                        "Please update the resource type selection before running discovery."
                    )
        else:
            available = self.get_available_resource_types(cloud_platform)
            resource_types = list(available.keys())

        if not resource_types:
            raise ValueError(f"No resource types available for platform: {cloud_platform}")
        return list(resource_types)

    def build_cost_query(self, cloud_platform: str) -> str:
        """
        Build cost discovery query for a cloud platform.
        Returns SQL string directly (no JSON encoding needed).
        """
        return discovery_query.build_cost_query(cloud_platform)
