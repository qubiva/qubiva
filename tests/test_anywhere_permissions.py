"""Permissions held anywhere (org-wide or in any project): what pages use to hide
links to what a user can't use anywhere, such as the Audit Log."""
import json
import pathlib
from unittest.mock import AsyncMock, patch

import pytest

from app.access import anywhere_permissions

ROLES = json.loads((pathlib.Path(__file__).resolve().parents[1] / "app_config.default.json")
                   .read_text(encoding="utf-8"))["roles_and_permissions"]
PROJECTS = [
    {"members": [{"username": "pa@x.io", "roles": ["project_admin"]}, {"username": "v@x.io", "roles": ["project_viewer"]}]},
    {"members": [{"username": "v@x.io", "roles": ["project_viewer"]}]},
]


@pytest.fixture(autouse=True)
def env():
    with patch("app.deps.rbac._get_permissions", lambda: ROLES), \
            patch("app.deps.db_manager.find_documents_with_projection",
                  AsyncMock(side_effect=lambda c, q, p: [x for x in PROJECTS
                                                          if any(m["username"] == q["members.username"] for m in x["members"])])):
        yield


async def test_org_admin_holds_everything():
    assert await anywhere_permissions({"username": "root", "org_roles": ["org_admin"]}) == ["*"]


async def test_a_project_admin_somewhere_may_audit():
    perms = await anywhere_permissions({"username": "pa@x.io", "org_roles": []})
    assert "project_*" in perms  # matches project_audit_view


async def test_a_viewer_everywhere_may_not():
    perms = await anywhere_permissions({"username": "v@x.io", "org_roles": []})
    assert perms == ["project_get"]


async def test_org_roles_count_everywhere():
    perms = await anywhere_permissions({"username": "nobody", "org_roles": ["org_viewer"]})
    assert "project_get" in perms and "project_cloud_account_get" in perms
