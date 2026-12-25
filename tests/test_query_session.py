"""Analyst session pods: per-pod database password and version-exact plugin references."""
from app.query_session import QuerySessionManager, SessionPod


class FakeConfig:
    def __init__(self, versions):
        self.versions = versions

    def get_config(self, *keys):
        return self.versions if keys == ("query_engine_versions",) else {}


def manager(plugin_versions):
    m = QuerySessionManager.__new__(QuerySessionManager)
    m.config_manager = FakeConfig({"query_engine_version": "v2.6.0", "plugin_versions": plugin_versions})
    m.runner_image = "runner:test"
    m.namespace = "default"
    return m


def test_each_session_gets_its_own_password():
    a, b = SessionPod("c1", "p1", "ns"), SessionPod("c2", "p2", "ns")
    assert a.db_password != b.db_password
    assert len(a.db_password) >= 24 and a.db_password != "steampipe"


def test_pod_spec_passes_the_password_and_entrypoint_uses_it():
    m = manager({"aws": "1.38.2"})
    pod = m._build_pod_spec("analyst-x", [], "s3cret-value")
    env = {e.name: e.value for e in pod.spec.containers[0].env}
    assert env["QUERY_ENGINE_DB_PASSWORD"] == "s3cret-value"
    script = pod.spec.containers[0].args[0]
    assert '--database-password "$QUERY_ENGINE_DB_PASSWORD"' in script
    assert "--database-password steampipe" not in script


def test_connections_name_the_pinned_plugin_version():
    m = manager({"aws": "1.38.2", "azure": "1.8.0"})
    assert m._plugin_ref("aws") == "aws@1.38.2"
    spc = m._build_single_connection_spc("aws", "aws_123", {"AWS_DEFAULT_REGION": "eu-west-1"})
    assert 'plugin = "aws@1.38.2"' in spc


def test_unpinned_plugin_keeps_the_plain_name():
    m = manager({})
    assert m._plugin_ref("gcp") == "gcp"
