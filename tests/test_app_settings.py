"""App settings (app/app_settings.py): limits, Helm locks, where each value comes from,
saving with dotted names, and the settings that used to be read only at start."""
import os

import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

from app import app_settings as s


def test_values_are_checked_against_their_limits():
    pool = s.BY_KEY["runner_pools.iac.pool_size"]
    assert s.clean(pool, "3") == 3
    for bad in (11, -1, "two", True, None, 1.5j):
        with pytest.raises(s.InvalidValue):
            s.clean(pool, bad)
    flag = s.BY_KEY["runner_pools.iac.enabled"]
    assert s.clean(flag, True) is True
    with pytest.raises(s.InvalidValue):
        s.clean(flag, "yes")
    banner = s.BY_KEY["system.banner_message"]
    assert s.clean(banner, "  Maintenance\n tonight \x00") == "Maintenance tonight"   # one line, nothing hidden
    with pytest.raises(s.InvalidValue):
        s.clean(banner, "x" * 201)


def test_saved_values_override_helm_unless_locked():
    config = {"runner_pools": {"iac": {"enabled": False, "pool_size": 1}}, "settings": {"locked": []}}
    saved = {"runner_pools.iac.pool_size": {"value": 3}, "approval_gate.timeout_hours": {"value": 12},
             "nonsense.key": {"value": 1}, "inventory.fresh_days": {"value": 9999}}
    got = s.apply(config, saved)
    assert got["runner_pools"]["iac"]["pool_size"] == 3
    assert got["approval_gate"]["timeout_hours"] == 12      # a setting Helm doesn't set
    assert "nonsense" not in got                               # not a declared setting
    assert "inventory" not in got                              # out of its limits: ignored
    locked = s.apply({"runner_pools": {"iac": {"pool_size": 1}},
                      "settings": {"locked": ["runner_pools.iac.pool_size"]}}, saved)
    assert locked["runner_pools"]["iac"]["pool_size"] == 1     # Helm's value stands


def test_each_value_says_where_it_comes_from():
    defaults = {"runner_pools": {"iac": {"enabled": False, "pool_size": 1}}}
    helm = {"runner_pools": {"iac": {"enabled": True}}, "settings": {"locked": ["inventory.fresh_days"]}}
    saved = {"runner_pools.iac.pool_size": {"value": 4, "by": "admin", "at": "2026-12-29T10:00:00+00:00"}}
    effective = s.apply({"runner_pools": {"iac": {"enabled": True, "pool_size": 1}},
                         "settings": {"locked": ["inventory.fresh_days"]}}, saved)
    rows = {r["key"]: r for r in s.describe(defaults, helm, effective, saved)}
    assert rows["runner_pools.iac.enabled"]["source"] == "helm" and rows["runner_pools.iac.enabled"]["value"] is True
    assert rows["runner_pools.iac.pool_size"]["source"] == "qubiva" and rows["runner_pools.iac.pool_size"]["value"] == 4
    assert rows["runner_pools.iac.pool_size"]["without_override"] == 1 and rows["runner_pools.iac.pool_size"]["by"] == "admin"
    assert rows["approval_gate.timeout_hours"]["source"] == "default" and rows["approval_gate.timeout_hours"]["value"] == 48
    assert rows["inventory.fresh_days"]["source"] == "locked"


@pytest_asyncio.fixture
async def db():
    client = AsyncIOMotorClient(os.environ["DATABASE_URL"], serverSelectionTimeoutMS=3000)
    try:
        await client.admin.command("ping")
    except Exception:
        pytest.skip("MongoDB not available")
    await client.drop_database("qubiva_settings_test")
    yield client["qubiva_settings_test"]
    await client.drop_database("qubiva_settings_test")
    client.close()


async def test_saved_values_keep_their_dotted_names(db):
    await s.save(db, "runner_pools.iac.pool_size", 3, "admin")
    await s.save(db, "system.banner_message", "Maintenance tonight", "admin")
    saved = await s.load_saved(db)
    assert saved["runner_pools.iac.pool_size"]["value"] == 3 and saved["runner_pools.iac.pool_size"]["by"] == "admin"
    await s.reset(db, "runner_pools.iac.pool_size")
    assert set(await s.load_saved(db)) == {"system.banner_message"}


def test_banner_and_run_history_follow_the_settings(monkeypatch):
    from app.app_config_manager import ConfigManager
    from app.deps import app_banner, get_request_tracker
    monkeypatch.setattr(ConfigManager, "_config", {"system": {"banner_message": "Upgrade at 6pm"},
                                                   "requests": {"retention_days": 30}})
    assert app_banner() == "Upgrade at 6pm"
    assert get_request_tracker().retention_days == 30
    monkeypatch.setattr(ConfigManager, "_config", {})
    monkeypatch.setenv("APP_BANNER_MESSAGE", "from the environment")
    assert app_banner() == "from the environment"


# --- secrets, job cleanup, the Cloud Analyst switch -------------------------------------------

class _FakeCrypt:
    @staticmethod
    def encrypt_data(text):
        return "ENC(" + text[::-1] + ")"

    @staticmethod
    def decrypt_data(stored):
        return stored[4:-1][::-1] if stored and stored.startswith("ENC(") else "DECRYPTION_FAILED"


def test_a_secret_is_stored_encrypted_applied_decrypted_and_never_described(monkeypatch):
    import app.deps as deps
    monkeypatch.setattr(deps, "project_manager", _FakeCrypt)
    key = s.BY_KEY["cloud_analyst.llm.api_key"]
    assert s.clean(key, " sk-abc123 ") == "sk-abc123"
    for bad in ("", "has space", "x" * 501):
        with pytest.raises(s.InvalidValue):
            s.clean(key, bad)
    stored = s._encrypt("sk-abc123")
    assert "sk-abc123" not in stored
    config = s.apply({"cloud_analyst": {"llm": {"api_key_env": "QUBIVA_TEST_NO_SUCH_ENV"}}},
                     {"cloud_analyst.llm.api_key": {"value": stored, "by": "root", "at": "2026-12-29T00:00:00+00:00"}})
    assert config["cloud_analyst"]["llm"]["api_key"] == "sk-abc123"        # the app can use it
    row = next(r for r in s.describe({}, {}, config, {"cloud_analyst.llm.api_key": {"value": stored}})
               if r["key"] == "cloud_analyst.llm.api_key")
    assert row["value"] is None and row["without_override"] is None and row["is_set"] is True
    assert "sk-abc123" not in repr(row) and stored not in repr(row)
    # a value that can't be decrypted is left out, not used
    assert "api_key" not in s.apply({"cloud_analyst": {"llm": {}}}, {"cloud_analyst.llm.api_key": {"value": "garbage"}})["cloud_analyst"]["llm"]


def test_helms_key_wins_and_the_page_says_so(monkeypatch):
    monkeypatch.setenv("QUBIVA_TEST_LLM_KEY", "from-helm")
    config = {"cloud_analyst": {"llm": {"api_key_env": "QUBIVA_TEST_LLM_KEY"}}}
    key = s.BY_KEY["cloud_analyst.llm.api_key"]
    assert s.env_wins(key, config) == "QUBIVA_TEST_LLM_KEY"
    row = next(r for r in s.describe({}, {}, config, {}) if r["key"] == key.key)
    assert row["source"] == "env" and row["is_set"] is True and row["value"] is None


def test_finished_job_cleanup_comes_from_app_settings_else_helm(monkeypatch):
    from app.app_config_manager import ConfigManager
    monkeypatch.setattr(ConfigManager, "get_config", classmethod(lambda cls, *keys: None))
    assert s.finished_job_ttl_seconds(3600) == 3600                          # Helm's env value, via the executor
    monkeypatch.setattr(ConfigManager, "get_config", classmethod(lambda cls, *keys: 15))
    assert s.finished_job_ttl_seconds(3600) == 900


def test_the_cloud_analyst_needs_switching_on_not_just_a_model(monkeypatch):
    import app.deps as deps
    from app.app_config_manager import ConfigManager
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    conf = {"cloud_analyst": {"enabled": False, "llm": {"provider": "openai", "model": "m", "api_key": "k"}}}
    monkeypatch.setattr(ConfigManager, "get_config", classmethod(lambda cls, *keys: conf.get(keys[0]) if keys else conf))
    assert deps.analyst_missing() == [] and not deps.is_analyst_ready()        # a model alone: still off
    conf["cloud_analyst"]["enabled"] = True
    assert deps.is_analyst_ready()
    conf["cloud_analyst"]["llm"] = {"provider": "openai"}
    assert deps.analyst_missing() == ["a model", "an API key"] and not deps.is_analyst_ready()
