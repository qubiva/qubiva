"""
App Settings page and API (org admins): everyday configuration changed in the app
instead of in Helm. The settings and their limits are declared in app/app_settings.py.
"""

import logging
from typing import Any, List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import app_settings
from app.app_config_manager import ConfigManager
from app.audit_events import Category, Severity
from app.auditing import audit, audited
from app.auth_helpers import authenticate_http_user
from app.decorators import permissions
from app.deps import db_manager, templates
from app.pages import NavGroup, page

logger = logging.getLogger("uvicorn.error")

router = APIRouter()


def _settings() -> List[dict]:
    return app_settings.describe(ConfigManager._defaults, ConfigManager._helm, ConfigManager._config,
                                 ConfigManager._saved_settings)


def _setting(key: str) -> app_settings.Setting:
    setting = app_settings.BY_KEY.get(key)
    if not setting:
        raise HTTPException(status_code=404, detail=f"No setting called {key}")
    if key in app_settings.locked_keys(ConfigManager._config):
        raise HTTPException(status_code=409, detail="This setting is locked in Helm (settings.locked)")
    return setting


@router.get("/dashboard/app-settings")
@page("App Settings", NavGroup.ADMINISTRATION, "fas fa-sliders-h",
      keywords=("settings", "config", "configuration", "warm", "runners", "pool", "banner", "retention", "timeout",
                "cloud analyst", "llm", "model", "api key", "ai"))
@permissions(["org_admin"])
async def dashboard_app_settings(request: Request, user: dict = Depends(authenticate_http_user),
                                 user_permissions: List[str] = Depends(lambda: [])):
    return templates.TemplateResponse(
        "dashboard_app_settings.html", {"request": request, "user": user["username"], "permissions": user_permissions})


@router.get("/api/v1/org/settings")
@permissions(["org_admin"])
async def list_settings(user: dict = Depends(authenticate_http_user),
                        user_permissions: List[str] = Depends(lambda: [])):
    """Every app setting: its value now, where it comes from, its limits."""
    return {"settings": _settings()}


class SettingValue(BaseModel):
    value: Any


@router.put("/api/v1/org/settings/{key}")
@permissions(["org_admin"])
@audited("change_setting", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="setting",
         org_level=True, target="key")
async def change_setting(key: str, body: SettingValue, user: dict = Depends(authenticate_http_user),
                         user_permissions: List[str] = Depends(lambda: [])):
    setting = _setting(key)
    try:
        value = app_settings.clean(setting, body.value)
    except app_settings.InvalidValue as e:
        raise HTTPException(status_code=400, detail=str(e))
    if setting.kind == "secret" and app_settings.env_wins(setting, ConfigManager._config):
        raise HTTPException(status_code=409, detail="Helm sets this key (an environment variable), and that one is used")
    before = app_settings.get_path(ConfigManager._config, key, setting.default)
    await app_settings.save(db_manager.db, key, value, user.get("username", ""))
    await ConfigManager().sync_config()  # this replica at once; the others within a minute
    if setting.kind == "secret":
        audit.note(setting=setting.label, changes=["set (value not recorded)"])
    else:
        audit.note(setting=setting.label, changes=[f"{before!r} → {value!r}"])
    return {"setting": next(s for s in _settings() if s["key"] == key)}


@router.delete("/api/v1/org/settings/{key}")
@permissions(["org_admin"])
@audited("reset_setting", category=Category.CONFIGURATION, severity=Severity.INFO, target_type="setting",
         org_level=True, target="key")
async def reset_setting(key: str, user: dict = Depends(authenticate_http_user),
                        user_permissions: List[str] = Depends(lambda: [])):
    """Back to the value Helm (or Qubiva's default) gives."""
    setting = _setting(key)
    before = app_settings.get_path(ConfigManager._config, key, setting.default)
    await app_settings.reset(db_manager.db, key)
    await ConfigManager().sync_config()
    after = app_settings.get_path(ConfigManager._config, key, setting.default)
    if setting.kind == "secret":
        audit.note(setting=setting.label, changes=["removed (value not recorded)"])
    else:
        audit.note(setting=setting.label, changes=[f"{before!r} → {after!r} (reset)"])
    return {"setting": next(s for s in _settings() if s["key"] == key)}
