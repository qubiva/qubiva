"""Org and project roles come from the config (roles_and_permissions), served by the
API. A page that keeps its own copy goes stale when the config changes, and can drop
a role it doesn't list when a user is saved."""
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
ROLES = json.loads((ROOT / "app_config.default.json").read_text(encoding="utf-8"))["roles_and_permissions"]


def test_no_page_script_lists_roles_itself():
    names = set(ROLES["organization"]) | set(ROLES["project"])
    offenders = []
    for path in (ROOT / "static" / "custom" / "js").rglob("*.js"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        for m in re.finditer(r"\[([^\[\]]*)\]", text):
            listed = set(re.findall(r"['\"]([a-z_]+)['\"]", m.group(1)))
            if len(listed & names) >= 2:
                offenders.append(f"{path.relative_to(ROOT)}: {sorted(listed & names)}")
    assert not offenders, offenders
