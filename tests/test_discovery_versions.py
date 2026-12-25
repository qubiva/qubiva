"""Release upgrades must not break saved selections or saved benchmark IDs."""
import asyncio
import json
from pathlib import Path

import pytest

from app.discovery_manager import DiscoveryManager

DEFAULT_CONFIG = json.loads((Path(__file__).resolve().parents[1] / "app_config.default.json").read_text(encoding="utf-8"))


class FakeConfig:
    def __init__(self, types):
        self.types = types

    def get_config(self, *keys):
        return self.types


def manager(available, selected):
    m = DiscoveryManager(db_manager=None, config_manager=FakeConfig(available))
    m._resource_types_cache = {"aws": available}  # instead of app/schemas/aws_resource_types.json

    async def fake_selected(*_):
        return selected
    m.get_selected_resource_types = fake_selected
    return m


def test_saved_types_no_longer_offered_are_skipped():
    m = manager({"aws_s3_bucket": "", "aws_ec2_instance": ""}, ["aws_s3_bucket", "aws_s3_object", "aws_ec2_instance"])
    got = asyncio.run(m.resolve_resource_types("aws", "proj", "123"))
    assert got == ["aws_s3_bucket", "aws_ec2_instance"]


def test_only_removed_types_selected_gives_clear_error():
    m = manager({"aws_s3_bucket": ""}, ["aws_s3_object"])
    with pytest.raises(ValueError, match="update the resource type selection"):
        asyncio.run(m.resolve_resource_types("aws", "proj", "123"))


def test_saved_selection_shown_without_types_no_longer_offered(monkeypatch):
    import asyncio as aio
    from app.routes import discovery as routes

    m = manager({"aws_s3_bucket": "S3 buckets"}, ["aws_s3_bucket", "aws_ec2_instance_metric_cpu_utilization"])
    monkeypatch.setattr(routes, "discovery_manager", m)
    fn = getattr(routes.get_discovery_config, "__wrapped__", routes.get_discovery_config)
    out = aio.run(fn(project_name="p", cloud_platform="aws", account_id="123", user={}, user_permissions=[]))
    assert out["selected_resource_types"] == [{"table_name": "aws_s3_bucket", "description": "S3 buckets"}]


def test_offered_resource_types_come_from_the_generated_files():
    m = DiscoveryManager(db_manager=None, config_manager=FakeConfig({}))
    for cloud in ("aws", "azure", "gcp"):
        types = m.get_available_resource_types(cloud)
        assert len(types) > 50, f"{cloud}: generated list is missing or nearly empty"
        assert all(t.startswith(f"{cloud}_") for t in types)
        assert not any("_metric_" in t or t.startswith(f"{cloud}_cost_") for t in types), "non-resource tables offered"
    assert "resource_types" not in DEFAULT_CONFIG["compliance_mods"]["aws"], "the config must not carry its own list"


def test_renamed_benchmarks_keep_old_ids_as_aliases():
    aws = DEFAULT_CONFIG["compliance_mods"]["aws"]
    benchmarks = [b for mod in aws.values() if isinstance(mod, dict) for b in mod.get("benchmarks", [])]
    by_alias = {a: b["id"] for b in benchmarks for a in b.get("aliases", [])}
    assert by_alias == {"api_gateway": "apigateway", "networking": "network"}
    ids = {b["id"] for b in benchmarks}
    assert not set(by_alias) & ids, "an alias must not shadow a real benchmark ID"
