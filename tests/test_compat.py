"""Unit tests for compat/compat.py and app/discovery_query.py (offline)."""
import importlib.util
import sys
from pathlib import Path

import pytest

from app import discovery_query

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("compat", ROOT / "compat" / "compat.py")
compat = importlib.util.module_from_spec(_spec)
sys.modules["compat"] = compat  # dataclasses look the module up while defining classes
_spec.loader.exec_module(compat)


# ─── error classification ────────────────────────────────────────────────────

@pytest.mark.parametrize("msg, kind", [
    ("", "ok"),
    ('column "region" does not exist', "schema"),
    ('relation "aws_foo" does not exist', "schema"),
    ("please provide either 'name' or 'arn' quals", "quals"),
    ("operation error STS: GetCallerIdentity, https response error StatusCode: 403, InvalidClientTokenId", "auth"),
    ("AADSTS700016: Application with identifier was not found in the directory", "auth"),
    ("failed to parse private key", "auth"),
    ("something completely new happened", "other"),
    # A cloud API error that merely says "does not exist" is not schema drift.
    ("aws: operation error S3: ListBuckets, https response error StatusCode: 403, NoSuchBucket: does not exist", "auth"),
    ('column "managed_query_results_enabled" does not exist', "schema"),
])
def test_classify(msg, kind):
    assert compat.classify(msg) == kind


def test_versions():
    assert compat.vkey("v1.28.0") > compat.vkey("1.23.0")
    assert compat.vkey("0.52.0") < compat.vkey("v1.16.0")
    assert compat.vnorm("1.2.3") == "v1.2.3" and compat.vnorm("v1.2.3") == "v1.2.3"


# ─── static check (network calls stubbed) ────────────────────────────────────

CFG = {
    "query_engine_versions": {
        "query_engine_version": "v2.1.0",
        "compliance_engine_version": "v1.3.0",
        "plugin_versions": {"aws": "1.23.0", "azure": "1.8.0", "gcp": "0.52.0"},
    },
    "compliance_mods": {
        "aws": {
            "compliance": {"github_url": "github.com/turbot/steampipe-mod-aws-compliance", "mod_name": "aws_compliance",
                           "version": "v1.14.0", "benchmarks": [{"id": "cis_v300"}, {"id": "gone"}]},
            "resource_types": {"aws_s3_bucket": "S3", "azure_vm": "wrong cloud"},
        },
        "azure": {
            "public_access_risks": {"github_url": "github.com/turbot/steampipe-mod-aws-perimeter", "mod_name": "aws_perimeter",
                                    "version": "v1.0.1", "benchmarks": [{"id": "public_access"}]},
        },
    },
}


@pytest.fixture
def stubbed(monkeypatch):
    mods = {
        "turbot/steampipe-mod-aws-compliance": compat.ModInfo("r", "v1.14.0", {"cis_v300", "cis_v400"}, {"plugin:aws": "1.28.0"}),
        "turbot/steampipe-mod-aws-perimeter": compat.ModInfo("r", "v1.0.1", {"public_access"}, {"plugin:aws": "0.70.0"}),
    }
    monkeypatch.setattr(compat, "load_mod", lambda repo, tag: mods[repo])
    monkeypatch.setattr(compat, "latest_stable_tag", lambda repo: "v9.9.9")
    monkeypatch.setattr(compat, "repo_exists", lambda repo: True)
    monkeypatch.setattr(compat, "load_bundle", lambda *a: CONSISTENT_BUNDLE)
    monkeypatch.setattr(compat, "load_resource_types", lambda plat, *a: RESOURCE_TYPES.get(plat, {}))


RESOURCE_TYPES = {
    "aws": {"aws_s3_bucket": "S3", "azure_vm": "wrong cloud"},
    "azure": {"azure_storage_account": "Storage"},
    "gcp": {"gcp_storage_bucket": "Buckets"},
}


CONSISTENT_BUNDLE = {
    "steampipe": "v2.6.0", "powerpipe": "v1.9.4",
    "plugins": {"aws": "1.38.2", "azure": "1.19.3", "azuread": "1.11.1", "gcp": "1.16.0"},
    "mods": {"github.com/turbot/steampipe-mod-aws-compliance": "v1.14.0",
             "github.com/turbot/steampipe-mod-aws-perimeter": "v1.0.1"},
}


def messages(res, level):
    return [f"{f.item}: {f.message}" for f in res.findings if f.level == level]


def test_static_reports_the_known_failure_modes(stubbed):
    res = compat.run_static(CFG, upstream=False)
    errors = messages(res, "error")
    assert any("needs plugin aws >= 1.28.0; pinned 1.23.0" in e for e in errors)
    assert any("aws_compliance.benchmark.gone: does not exist" in e for e in errors)
    assert any("different cloud than 'azure'" in e for e in errors)
    assert any(e.startswith("azure_vm:") for e in errors)
    assert not any("cis_v300" in e for e in errors)
    assert res.errors == len(errors)
    assert any("plugin azuread" in w for w in messages(res, "warn"))


def test_static_passes_a_consistent_config(stubbed, monkeypatch):
    clean = {k: {t: d for t, d in v.items() if t.startswith(f"{k}_")} for k, v in RESOURCE_TYPES.items()}
    monkeypatch.setattr(compat, "load_resource_types", lambda plat, *a: clean.get(plat, {}))
    cfg = {
        "query_engine_versions": {"query_engine_version": "v2.6.0", "compliance_engine_version": "v1.9.4",
                                  "plugin_versions": {"aws": "1.38.2", "azure": "1.19.3", "azuread": "1.11.1", "gcp": "1.16.0"}},
        "compliance_mods": {"aws": {
            "compliance": {"github_url": "github.com/turbot/steampipe-mod-aws-compliance", "mod_name": "aws_compliance",
                           "version": "v1.14.0", "benchmarks": [{"id": "cis_v300"}]},
            "resource_types": {"aws_s3_bucket": "S3"},
        }},
    }
    res = compat.run_static(cfg, upstream=False)
    assert res.errors == 0, messages(res, "error")


def test_bundle_mismatch_is_an_error(stubbed):
    res = compat.Result("static")
    compat.check_bundle_matches_config(CFG, CONSISTENT_BUNDLE, res)
    errors = messages(res, "error")
    assert any(e.startswith("steampipe:") and "v2.1.0" in e for e in errors)
    assert any(e.startswith("plugin aws:") and "1.23.0" in e for e in errors)
    assert any(e.startswith("plugin azuread:") and "nothing" in e for e in errors)  # CFG doesn't pin azuread


def test_mod_missing_from_bundle_is_an_error():
    res = compat.Result("static")
    bundle = dict(CONSISTENT_BUNDLE, mods={})
    compat.check_bundle_matches_config(CFG, bundle, res)
    assert any("no pinned version in bundle.json" in e for e in messages(res, "error"))


def test_repo_bundle_matches_repo_config():
    import json
    cfg = json.loads(compat.DEFAULT_CONFIG.read_text(encoding="utf-8"))
    bundle = compat.load_bundle(compat.BUNDLE_REPO_FILE)
    assert bundle, "discovery_runner/bundle.json is missing"
    res = compat.Result("static")
    compat.check_bundle_matches_config(cfg, bundle, res)
    assert res.errors == 0, messages(res, "error")


def test_resource_type_overrides_exclude_non_resources():
    import json
    overrides = json.loads(compat.RESOURCE_TYPE_OVERRIDES.read_text(encoding="utf-8"))
    assert compat.override_reason("gcp_compute_disk_metric_read_ops", overrides)
    assert compat.override_reason("aws_cost_by_service_monthly", overrides)
    assert compat.override_reason("azure_cost_forecast_daily", overrides)
    assert compat.override_reason("aws_iam_policy_simulator", overrides)
    assert compat.override_reason("aws_s3_bucket", overrides) is None
    assert compat.override_reason("aws_ce_anomaly_monitor", overrides) is None


def test_resource_types_format_round_trips():
    import json
    text = compat.format_resource_types("aws", {"aws": "1.38.2"}, {"aws_b": "B", "aws_a": "A"}, {"aws_x": "why"})
    data = json.loads(text)
    assert data["resource_types"] == {"aws_a": "A", "aws_b": "B"} and data["excluded"] == {"aws_x": "why"}


def test_report_fails_only_on_non_canary_errors():
    ok = {"mode": "static", "started": "t", "versions": {}, "stats": {}, "findings": []}
    canary = {"mode": "runtime-canary", "started": "t", "versions": {}, "stats": {},
              "findings": [{"level": "error", "area": "mods", "platform": "aws", "item": "x", "message": "m"}]}
    md = compat.to_markdown([ok, canary])
    assert "static — ✅ PASS" in md and "runtime-canary — ❌ FAIL" in md


# ─── discovery SQL ───────────────────────────────────────────────────────────

def test_discovery_select_reads_columns_safely():
    sql = discovery_query.build_table_select("aws", "aws_ecs_task")
    assert "to_jsonb(aws_ecs_task)->>'title'" in sql and "FROM aws_ecs_task" in sql
    full = discovery_query.build_discovery_query("gcp", ["gcp_compute_instance", "gcp_storage_bucket"])
    assert full.count("UNION ALL") == 1 and "to_jsonb(gcp_storage_bucket)->>'labels'" in full


def test_table_queries_one_per_type():
    qs = discovery_query.build_table_queries("aws", ["aws_s3_bucket", "aws_ec2_instance"])
    assert [q["resource_type"] for q in qs] == ["aws_s3_bucket", "aws_ec2_instance"]
    for q in qs:
        assert "UNION" not in q["sql"]
        assert f"FROM {q['resource_type']}" in q["sql"]
        assert "WHERE resource_id IS NOT NULL" in q["sql"]
    with pytest.raises(ValueError):
        discovery_query.build_table_queries("aws", [])


def test_catalog_format_round_trips():
    import json
    tables = {"aws_b": {"description": "B", "columns": {"id": {"type": "text", "description": "x"}}},
              "aws_a": {"description": "A — ünïcode", "columns": {}}}
    text = compat.format_catalog("aws", {"aws": "1.38.2"}, tables)
    data = json.loads(text)
    assert data["plugin"] == "aws" and data["tables"] == tables
    assert text.index('"aws_a"') < text.index('"aws_b"')  # sorted, stable diffs


def test_discovery_rejects_unknown_platform():
    with pytest.raises(ValueError):
        discovery_query.build_table_select("oracle", "oci_x")
    with pytest.raises(ValueError):
        discovery_query.build_cost_query("oracle")
