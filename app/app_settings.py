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
import os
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
    kind: str            # "int" | "bool" | "text" | "secret" (stored encrypted, never shown or logged)
    default: Any         # when neither the built-in config nor Helm sets it
    help: str
    min: Optional[int] = None
    max: Optional[int] = None
    unit: str = ""
    helm: str = ""       # the Helm value that sets it, if any
    max_length: int = 200
    keywords: Tuple[str, ...] = field(default=())
    env_from: str = ""   # secret: config path naming an environment variable that, when set, wins (Helm's secret)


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
    Setting("runs.finished_job_cleanup_minutes", "Finished runner jobs removed after", "Runs", "int", 60,
            "How long a finished run's Kubernetes job and pod are kept before Kubernetes removes them. The run, "
            "its log and its results stay in Qubiva either way.", min=1, max=10080, unit="minutes",
            helm="env.JOB_TTL_SECONDS_AFTER_FINISHED (seconds)"),
    Setting("cloud_analyst.enabled", "Cloud Analyst", "Cloud Analyst", "bool", False,
            "Lets people ask questions about their cloud in plain language. It only works once a model and an API "
            "key are set below (or in Helm); until then nobody sees it.", helm="cloudAnalyst.enabled"),
    Setting("cloud_analyst.llm.provider", "Model provider", "Cloud Analyst", "text", "",
            "For example openai, azure or groq: any OpenAI-compatible API.", max_length=60, helm="cloudAnalyst.llm.provider"),
    Setting("cloud_analyst.llm.model", "Model", "Cloud Analyst", "text", "",
            "The model's name at that provider.", max_length=120, helm="cloudAnalyst.llm.model"),
    Setting("cloud_analyst.llm.base_url", "API address", "Cloud Analyst", "text", "",
            "Only for providers other than OpenAI, or a gateway. Leave empty for the provider's own address.",
            max_length=300, helm="cloudAnalyst.llm.baseUrl"),
    Setting("cloud_analyst.llm.api_key", "API key", "Cloud Analyst", "secret", "",
            "Stored encrypted; it is never shown again or written to the audit log.", max_length=500,
            helm="secrets.llmApiKey", env_from="cloud_analyst.llm.api_key_env"),
    Setting("cloud_analyst.conversation_retention.max_age_days", "Conversations kept for", "Cloud Analyst", "int", 30,
            "Cloud Analyst conversations older than this are deleted.", min=1, max=3650, unit="days"),
    Setting("cloud_analyst.conversation_retention.max_per_user", "Conversations kept per person", "Cloud Analyst", "int",
            50, "Beyond this, a person's oldest conversations are deleted.", min=1, max=1000, unit="conversations"),
    Setting("ai_governance.spend_logs_retention_days", "AI spend records kept for", "History", "int", 90,
            "AI gateway usage and spend records older than this are deleted, once a day. Only used when AI "
            "governance is on.", min=7, max=3650, unit="days"),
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
    if setting.kind == "secret":
        text = str(value or "").strip()
        if not text:
            raise InvalidValue(f"Enter the {setting.label.lower()}, or use Remove")
        if len(text) > setting.max_length or any(not c.isprintable() or c.isspace() for c in text):
            raise InvalidValue(f"{setting.label} looks wrong: no spaces, at most {setting.max_length} characters")
        return text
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
            value = (entry or {}).get("value")
            if setting.kind == "secret":
                value = _decrypt(value)
            set_path(config, key, clean(setting, value))
        except InvalidValue as e:
            logger.warning("Ignoring saved setting %s: %s", key, e)
        except Exception as e:
            logger.warning("Could not use saved setting %s: %s", key, type(e).__name__)
    return config


def _encrypt(text: str) -> str:
    from app.deps import project_manager
    return project_manager.encrypt_data(text)


def _decrypt(stored: str) -> str:
    from app.deps import project_manager
    value = project_manager.decrypt_data(stored)
    if not value or value == "DECRYPTION_FAILED":
        raise InvalidValue("could not be decrypted")
    return value


def env_wins(setting: Setting, config: dict) -> str:
    """For a secret: the environment variable (Helm's secret) that is set and used instead, else ""."""
    name = get_path(config, setting.env_from, "") if setting.env_from else ""
    return name if isinstance(name, str) and name and os.environ.get(name) else ""


def finished_job_ttl_seconds(fallback: int) -> int:
    """How long Kubernetes keeps a finished runner job: App Settings, else Helm's
    JOB_TTL_SECONDS_AFTER_FINISHED (the executors' fallback). Read for each job."""
    try:
        from app.app_config_manager import ConfigManager
        minutes = ConfigManager.get_config("runs", "finished_job_cleanup_minutes")
        if isinstance(minutes, int) and not isinstance(minutes, bool) and minutes > 0:
            return minutes * 60
    except Exception:
        pass
    return fallback


async def load_saved(db) -> Dict[str, dict]:
    doc = await db["org_settings"].find_one({"setting_type": SETTING_TYPE}, {"_id": 0, "values": 1}) or {}
    return decode(doc.get("values") or {})


async def save(db, key: str, value: Any, username: str) -> None:
    if BY_KEY.get(key) and BY_KEY[key].kind == "secret":
        value = _encrypt(value)   # never stored in the clear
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
        extra = {}
        if s.kind == "secret":
            # never the value: only whether one is set, and whether Helm's secret is used instead
            env = env_wins(s, effective)
            extra = {"is_set": bool(value) or bool(env), "env": env}
            value = base = None
            if env:
                source = "env"
        if s.key == "runs.finished_job_cleanup_minutes" and source == "default":
            # Helm sets it in seconds, as an environment variable
            try:
                value = base = max(1, int(os.environ.get("JOB_TTL_SECONDS_AFTER_FINISHED", "3600")) // 60)
                if "JOB_TTL_SECONDS_AFTER_FINISHED" in os.environ:
                    source = "helm"
            except ValueError:
                pass
        out.append({"key": s.key, "label": s.label, "group": s.group, "kind": s.kind, "help": s.help,
                    "min": s.min, "max": s.max, "unit": s.unit, "max_length": s.max_length, "helm": s.helm,
                    **extra,
                    "value": value, "without_override": base, "source": source,
                    "by": (entry or {}).get("by") if source == "qubiva" else None,
                    "at": (entry or {}).get("at") if source == "qubiva" else None})
    return out


_MISSING = object()
