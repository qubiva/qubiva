"""
What an edit actually changed, for the audit log.

Edit forms send the whole object (every field, every member, every variable), so
"what was sent" says nothing. These helpers compare the stored object with the
new one and return only the differences, as short readable lines for the
`changes` detail the Audit Log page shows under each entry.

Secret values are compared in memory only; only their names are ever returned.
"""

from typing import Dict, Iterable, List, Optional, Tuple

ARROW = " → "


def _roles(member) -> List[str]:
    return sorted((member or {}).get("roles") or [])


def member_changes(before: Optional[Iterable[dict]], after: Optional[Iterable[dict]]) -> List[Tuple[str, str, dict]]:
    """Project member differences as (event, username, details)."""
    old = {m["username"]: _roles(m) for m in before or [] if m.get("username")}
    new = {m["username"]: _roles(m) for m in after or [] if m.get("username")}
    out = []
    for user in sorted(new.keys() - old.keys()):
        out.append(("add_project_member", user, {"roles": new[user], "changes": ["as " + ", ".join(new[user])]}))
    for user in sorted(old.keys() - new.keys()):
        out.append(("remove_project_member", user, {"roles": old[user], "changes": ["had " + ", ".join(old[user])]}))
    for user in sorted(old.keys() & new.keys()):
        if old[user] != new[user]:
            out.append(("change_project_member_roles", user, {
                "from": old[user], "to": new[user],
                "changes": [", ".join(old[user]) + ARROW + ", ".join(new[user])]}))
    return out


def value_changes(before: Optional[Dict[str, str]], after: Optional[Dict[str, str]]) -> List[Tuple[str, str]]:
    """(name, 'added' | 'changed' | 'removed') for variables or secrets. Values are never returned."""
    old, new = dict(before or {}), dict(after or {})
    out = [(k, "added") for k in sorted(new.keys() - old.keys())]
    out += [(k, "removed") for k in sorted(old.keys() - new.keys())]
    out += [(k, "changed") for k in sorted(old.keys() & new.keys()) if str(old[k]) != str(new[k])]
    return out


def field_changes(before: Optional[dict], after: dict, fields: Dict[str, str],
                  secret_fields: Iterable[str] = ()) -> List[str]:
    """Readable lines for changed settings: {"branch": "branch"} -> ["branch: main → release"].
    Fields in secret_fields say only that they changed. Fields not sent (None) are skipped."""
    before = before or {}
    secrets = set(secret_fields)
    out = []
    for key, label in fields.items():
        if key not in after or after[key] is None:
            continue
        old, new = before.get(key), after[key]
        if (old or "") == (new or ""):
            continue
        if key in secrets:
            out.append(f"{label} changed")
        else:
            out.append(f"{label}: {old if old not in (None, '') else '(none)'}{ARROW}{new if new != '' else '(none)'}")
    return out


def dict_changes(label: str, before: Optional[Dict[str, str]], after: Optional[Dict[str, str]]) -> List[str]:
    """['variable REGION added', 'variable TIER changed'] (values never included)."""
    if after is None:
        return []
    return [f"{label} {name} {change}" for name, change in value_changes(before, after)]
