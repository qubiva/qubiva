"""
App settings: everyday configuration org admins change in the app (Settings > App
Settings) instead of in Helm.

Values come in three layers, the later winning:
  1. Qubiva's built-in defaults (app_config.default.json, or the code's default here),
  2. Helm (the ConfigMap Helm renders),
  3. what an org admin saved in the app (org_settings, setting_type "app_settings").
A saved value must be within the setting's limits. Helm can lock settings
(values: settings.locked), so GitOps installs keep them as Helm says: the app then
shows them read-only. Every replica applies saved values within a minute (each config
sync); the replica that saved one applies it at once. Changes are audited.

Declare a setting here (and nowhere else): the page and the API are built from this list.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("uvicorn.error")

SETTING_TYPE = "app_settings"


@dataclass(frozen=True)
class Setting:
    key: str             # dotted path in the app config, e.g. "runner_pools.iac.pool_size"
    label: str
    group: str
    kind: str            # "int" | "bool" | "text"
    default: Any         # when neither the built-in config nor Helm sets it
    help: str
    min: Optional[int] = None
    max: Optional[int] = None
    unit: str = ""
    helm: str = ""       # the Helm value that sets it, if any
    max_length: int = 200
    keywords: Tuple[str, ...] = field(default=())


SETTINGS: Tuple[Setting, ...] = (
    Setting("runner_pools.iac.enabled", "Keep IaC runners warm", "Warm runners", "bool", False,
            "Runners started ahead of time, so OpenTofu or Terraform runs start at once instead of waiting "
            "for a new runner.", helm="runnerPools.iac.enabled"),
    Setting("runner_pools.iac.pool_size", "Warm IaC runners", "Warm runners", "int", 1,
            "How many IaC runners to keep ready while warm runners are on.", min=0, max=10, unit="runners",
            helm="runnerPools.iac.poolSize"),
    Setting("runner_pools.discovery.enabled", "Keep discovery runners warm", "Warm runners", "bool", False,
            "Runners started ahead of time, so discovery and benchmark runs start at once.",
            helm="runnerPools.discovery.enabled"),
    Setting("runner_pools.discovery.pool_size", "Warm discovery runners", "Warm runners", "int", 1,
            "How many discovery runners to keep ready while warm runners are on.", min=0, max=10, unit="runners",
            helm="runnerPools.discovery.poolSize"),
    Setting("cloud_analyst.session.pool_size", "Warm query sessions", "Warm runners", "int", 1,
            "Query sessions kept ready for the Cloud Analyst and MCP, so the first question does not wait. "
            "Only used when the Cloud Analyst or MCP is on.", min=0, max=10, unit="sessions"),
    Setting("runner_pools.quotas.max_concurrent_per_project", "Runs at once per project", "Runs", "int", 0,
            "How many runs one project can have going at the same time. 0 means no limit.", min=0, max=100,
            unit="runs", helm="runnerPools.quotas.maxConcurrentPerProject"),
    Setting("approval_gate.timeout_hours", "Plan approval timeout", "Runs", "int", 48,
            "A plan waiting for approval longer than this is rejected automatically.", min=1, max=720,
            unit="hours"),
    Setting("inventory.fresh_days", "Inventory out of date after", "Dashboard", "int", 7,
            "A cloud account without a discovery schedule counts as out of date when its last good discovery "
            "is older than this. Accounts with a schedule are judged by their schedule.", min=1, max=90,
            unit="days", helm="inventory.freshDays"),
    Setting("requests.retention_days", "Run history kept for", "History", "int", 90,
            "Runs older than this are deleted, once a day.", min=7, max=3650, unit="days"),
    Setting("system.banner_message", "Banner message", "Appearance", "text", "",
            "Shown across the top of every page, for example a maintenance notice. Leave empty for none.",
            max_length=200),
)
BY_KEY = {s.key: s for s in SETTINGS}


# --------------------------------------------------------------------------- dotted paths

def get_path(config: dict, key: str, missing: Any = None) -> Any:
    current: Any = config
    for part in key.split("."):
        if not isinstance(current, dict) or part not in current:
            return missing
        current = current[part]
    return current


def set_path(config: dict, key: str, value: Any) -> None:
    parts = key.split(".")
    current = config
    for part in parts[:-1]:
        if not isinstance(current.get(part), dict):
            current[part] = {}
        current = current[part]
    current[parts[-1]] = value


# --------------------------------------------------------------------------- values

class InvalidValue(ValueError):
    pass


def clean(setting: Setting, value: Any) -> Any:
    """The value as the setting stores it, or InvalidValue saying why not."""
    if setting.kind == "bool":
        if isinstance(value, bool):
            return value
        raise InvalidValue(f"{setting.label} must be on or off")
    if setting.kind == "int":
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise InvalidValue(f"{setting.label} must be a whole number")
        try:
            number = int(str(value).strip())
        except ValueError:
            raise InvalidValue(f"{setting.label} must be a whole number")
        if setting.min is not None and number < setting.min or setting.max is not None and number > setting.max:
            raise InvalidValue(f"{setting.label} must be between {setting.min} and {setting.max}")
        return number
    text = "".join(c if c.isprintable() else " " for c in str(value or ""))
    text = " ".join(text.split())
    if len(text) > setting.max_length:
        raise InvalidValue(f"{setting.label} can be at most {setting.max_length} characters")
    return text


def locked_keys(config: dict) -> List[str]:
    locked = get_path(config, "settings.locked", []) or []
    return [k for k in locked if isinstance(k, str)]


def apply(config: dict, saved: Dict[str, dict]) -> dict:
    """The config with saved values put in, except locked or no longer valid ones."""
    locked = set(locked_keys(config))
    for key, entry in (saved or {}).items():
        setting = BY_KEY.get(key)
        if not setting or key in locked:
            continue
        try:
            set_path(config, key, clean(setting, (entry or {}).get("value")))
        except InvalidValue as e:
            logger.warning("Ignoring saved setting %s: %s", key, e)
    return config


async def load_saved(db) -> Dict[str, dict]:
    doc = await db["org_settings"].find_one({"setting_type": SETTING_TYPE}, {"_id": 0, "values": 1}) or {}
    return decode(doc.get("values") or {})


async def save(db, key: str, value: Any, username: str) -> None:
    entry = {"value": value, "by": username, "at": datetime.now(timezone.utc).isoformat()}
    await db["org_settings"].update_one({"setting_type": SETTING_TYPE}, {"$set": {f"values.{_field(key)}": entry}},
                                        upsert=True)


async def reset(db, key: str) -> None:
    await db["org_settings"].update_one({"setting_type": SETTING_TYPE}, {"$unset": {f"values.{_field(key)}": ""}})


def _field(key: str) -> str:
    # keys hold dots; stored as one field name each
    return key.replace(".", "．")


def _unfield(name: str) -> str:
    return name.replace("．", ".")


def decode(values: Dict[str, dict]) -> Dict[str, dict]:
    return {_unfield(k): v for k, v in (values or {}).items()}


def describe(defaults: dict, helm: dict, effective: dict, saved: Dict[str, dict]) -> List[dict]:
    """Each setting for the page: its value now, where it comes from, and whether it can change."""
    locked = set(locked_keys(effective))
    out = []
    for s in SETTINGS:
        entry = saved.get(s.key)
        if s.key in locked:
            source = "locked"
        elif entry is not None:
            source = "qubiva"
        elif get_path(helm, s.key, missing=_MISSING) is not _MISSING:
            source = "helm"
        else:
            source = "default"
        base = get_path(helm, s.key, missing=_MISSING)
        if base is _MISSING:
            base = get_path(defaults, s.key, missing=s.default)
        value = get_path(effective, s.key, missing=s.default)
        out.append({"key": s.key, "label": s.label, "group": s.group, "kind": s.kind, "help": s.help,
                    "min": s.min, "max": s.max, "unit": s.unit, "max_length": s.max_length, "helm": s.helm,
                    "value": value, "without_override": base, "source": source,
                    "by": (entry or {}).get("by") if source == "qubiva" else None,
                    "at": (entry or {}).get("at") if source == "qubiva" else None})
    return out


_MISSING = object()
