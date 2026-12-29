"""
Database indexes, declared in one place and created at startup.

Home and search filter by project first and sort by time, so they stay fast with
thousands of projects and a long run history. Creating an index that already
exists does nothing, so this is safe on every start and on every replica.
"""

import logging

from pymongo import ASCENDING, DESCENDING

logger = logging.getLogger("uvicorn.error")

# collection -> [(keys, options)]
INDEXES = {
    "projects": [
        ([("project_name", ASCENDING)], {}),
        ([("members.username", ASCENDING)], {}),
    ],
    "requests": [
        ([("request_id", ASCENDING)], {}),
        ([("project_name", ASCENDING), ("requested_on", DESCENDING)], {}),
        ([("state", ASCENDING), ("project_name", ASCENDING)], {}),
        ([("request_type", ASCENDING), ("project_name", ASCENDING), ("cloud_account", ASCENDING),
          ("requested_on", DESCENDING)], {}),
        ([("request_type", ASCENDING), ("project_name", ASCENDING), ("workspace_name", ASCENDING),
          ("requested_on", DESCENDING)], {}),
    ],
    "alerts": [([("status", ASCENDING), ("project_name", ASCENDING)], {})],
    "cloud_accounts": [([("project_name", ASCENDING), ("account_id", ASCENDING)], {})],
    "workspaces": [([("project_name", ASCENDING), ("name", ASCENDING)], {})],
    "github_repos": [([("project_name", ASCENDING)], {})],
    "tasks": [([("assignedTo", ASCENDING), ("status", ASCENDING)], {})],
    "schedules": [([("status", ASCENDING), ("project_name", ASCENDING)], {})],
    "user_home": [([("username", ASCENDING)], {"unique": True})],
}


async def ensure_indexes(db) -> None:
    for collection, indexes in INDEXES.items():
        for keys, options in indexes:
            try:
                await db[collection].create_index(keys, **options)
            except Exception as e:  # never stop the app over an index
                logger.warning("Could not create index %s on %s: %s", keys, collection, e)
