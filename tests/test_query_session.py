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


def test_aws_connections_cover_all_enabled_regions():
    m = manager({"aws": "1.38.2"})
    spc = m._build_single_connection_spc("aws", "aws_123", {"AWS_DEFAULT_REGION": "eu-west-1"})
    assert 'regions = ["*"]' in spc and "eu-west-1" not in spc


def test_azure_accounts_also_get_an_entra_id_connection():
    m = manager({"azure": "1.19.3", "azuread": "1.11.1"})
    assert m.PLATFORM_PLUGINS["azure"] == ["azure", "azuread"]
    env = {"ARM_TENANT_ID": "t-id", "ARM_CLIENT_ID": "c-id", "ARM_CLIENT_SECRET": "c-secret", "CLOUD_ACCOUNT_ID": "sub-1"}
    spc = m._build_single_connection_spc("azuread", "azuread_sub_1", env)
    assert 'plugin = "azuread@1.11.1"' in spc
    assert 'tenant_id = "t-id"' in spc and 'client_id = "c-id"' in spc and 'client_secret = "c-secret"' in spc
    assert "subscription_id" not in spc


def test_gcp_connections_get_the_service_account_key_and_project():
    # GCP auth hands the key over base64-encoded (as for discovery runs). Without
    # it the plugin falls back to the gcloud CLI, which the image doesn't have.
    import base64
    import json
    key = {"type": "service_account", "project_id": "proj-from-key",
           "private_key": "-----BEGIN PRIVATE KEY-----\nabc ${not_a_var} %{x}\n-----END PRIVATE KEY-----\n"}
    env = {"GOOGLE_APPLICATION_CREDENTIALS_B64": base64.b64encode(json.dumps(key).encode()).decode(),
           "CLOUD_ACCOUNT_ID": "my-gcp-project"}
    m = manager({"gcp": "1.16.0"})
    spc = m._build_single_connection_spc("gcp", "gcp_my_gcp_project", env)
    assert "credentials = <<-EOF" in spc and '"service_account"' in spc
    assert "$${not_a_var}" in spc and "%%{x}" in spc  # literal, not HCL interpolation
    assert 'project = "my-gcp-project"' in spc

    env.pop("CLOUD_ACCOUNT_ID")
    assert 'project = "proj-from-key"' in m._build_single_connection_spc("gcp", "gcp_x", env)


def test_unpinned_plugin_keeps_the_plain_name():
    m = manager({})
    assert m._plugin_ref("gcp") == "gcp"
