"""Pages are declared on their routes (app/pages.py). Search offers them from there, so
the sidebar must agree: each sidebar link to a declared page sits in that page's
section and is hidden by the same permission."""
import json
import pathlib
import re

from app.app import app
from app.pages import NavGroup, pages

BASE = pathlib.Path(__file__).resolve().parents[1] / "pages" / "jinja2templates" / "dashboard_base.html"
HEADERS = {f"{{{{ nav_groups.{g.key}|upper }}}}": g for g in NavGroup if g.label}


def sidebar_links():
    """(path, permission attribute, required list, top-level section) per sidebar link."""
    html = BASE.read_text(encoding="utf-8")
    nav = html[html.index('<ul class="nav nav-pills nav-sidebar'):html.index("</nav>", html.index("nav-sidebar"))]
    section, li, found = NavGroup.MAIN, None, []
    for line in nav.splitlines():
        header = re.search(r'<li class="nav-header">(.*?)</li>', line)
        if header and header.group(1) in HEADERS:
            section = HEADERS[header.group(1)]
        m = re.search(r"<li class=\"nav-item[^\"]*\"(?: (data-permission(?:-anywhere)?)='([^']*)')?", line)
        if m:
            li = (m.group(1), json.loads(m.group(2)) if m.group(2) else [])
        a = re.search(r'<a href="(/dashboard[^"]*)"', line)
        if a and li is not None:
            path = re.sub(r"\{\{\s*(\w+)\s*\}\}", r"{\1}", a.group(1))
            found.append((path, li[0], li[1], section))
            li = None
    return found


def test_sidebar_links_match_their_page_declarations():
    declared = {p.path: p for p in pages(app)}
    checked = 0
    for path, attr, required, section in sidebar_links():
        page = declared.get(path)
        if not page:
            continue
        checked += 1
        if page.anywhere:
            assert (attr, required) == ("data-permission-anywhere", list(page.anywhere)), path
        else:
            wanted = [n for n in page.needs if n != "project_get"]
            assert required == wanted, f"{path}: sidebar hides on {required}, page declares {wanted}"
        if not page.per_project:
            assert section == page.group, f"{path}: in sidebar section {section.key}, declared {page.group.key}"
    assert checked >= 20


def test_every_page_without_parameters_is_in_the_sidebar():
    linked = {path for path, *_ in sidebar_links()}
    missing = [p.path for p in pages(app) if p.path not in linked]
    assert not missing, missing
