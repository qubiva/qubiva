"""
Dashboard pages, declared on their routes.

    @router.get("/dashboard/audit-log")
    @page("Audit Log", NavGroup.GOVERNANCE, "fa-clipboard-list", anywhere=["project_audit_view"])
    @permissions([])
    async def dashboard_audit_log(...): ...

The declaration says what the page is called, where it sits in the sidebar and who
may see a link to it. Global search offers pages from here, and a test checks the
sidebar links agree (tests/test_pages.py). Who may see the link: `needs` if given,
else the route's own @permissions; `anywhere` = held org-wide or in any project
(for org-level pages about projects, like the Audit Log). Pages under
/dashboard/projects/{project_name}/ are offered for a project.
"""

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Sequence, Tuple


class NavGroup(Enum):
    """Sidebar sections. The label is the section header (none for the top items)."""
    MAIN = ("main", "")
    PROJECT = ("project", "Project")
    GOVERNANCE = ("governance", "Governance")
    ADMINISTRATION = ("administration", "Administration")

    def __init__(self, key: str, label: str):
        self.key = key
        self.label = label


@dataclass(frozen=True)
class Page:
    path: str
    title: str
    group: NavGroup
    icon: str
    needs: Tuple[str, ...]
    anywhere: Tuple[str, ...]
    keywords: Tuple[str, ...] = field(default=())

    @property
    def per_project(self) -> bool:
        return "{project_name}" in self.path


def page(title: str, group: NavGroup, icon: str, *, needs: Optional[Sequence[str]] = None,
         anywhere: Optional[Sequence[str]] = None, keywords: Sequence[str] = ()):
    """Declare a dashboard page. Put it directly under @router.get(...)."""
    def decorator(func):
        func.qubiva_page = {"title": title, "group": group, "icon": icon,
                            "needs": None if needs is None else tuple(needs),
                            "anywhere": tuple(anywhere or ()), "keywords": tuple(keywords)}
        return func
    return decorator


_PARAM = re.compile(r"\{(\w+)\}")


def pages(app) -> List[Page]:
    """Every declared page with no path parameters other than the project."""
    found = []
    for route in getattr(app, "routes", []):
        endpoint = getattr(route, "endpoint", None)
        mark = getattr(endpoint, "qubiva_page", None)
        if not mark or "GET" not in (getattr(route, "methods", None) or ()):
            continue
        params = set(_PARAM.findall(route.path))
        if params - {"project_name"}:
            continue
        needs = mark["needs"]
        if needs is None:
            needs = tuple(getattr(endpoint, "qubiva_permissions", ()) or ())
        found.append(Page(route.path, mark["title"], mark["group"], mark["icon"], needs,
                          mark["anywhere"], mark["keywords"]))
    return found
