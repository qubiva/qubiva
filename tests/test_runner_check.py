"""app/runner_check.py: only "no Kubernetes configuration at all" counts as not connected;
any other error is raised as itself, so a real deployment never gets the wrong message."""
import pytest


def _check(monkeypatch, incluster, kubeconfig):
    from kubernetes import config
    from app import runner_check
    runner_check.kubernetes_connected.cache_clear()
    monkeypatch.setattr(config, "load_incluster_config", incluster)
    monkeypatch.setattr(config, "load_kube_config", kubeconfig)
    try:
        return runner_check.kubernetes_connected()
    finally:
        runner_check.kubernetes_connected.cache_clear()


def test_no_configuration_means_not_connected(monkeypatch):
    from kubernetes.config.config_exception import ConfigException

    def none(*a, **k):
        raise ConfigException("No configuration found.")
    assert _check(monkeypatch, none, none) is False
    assert _check(monkeypatch, lambda: None, none) is True          # a pod's service account (every Helm install)


def test_any_other_error_is_raised_as_itself(monkeypatch):
    # a real deployment with a different problem must see that problem, not "no Kubernetes"
    def broken(*a, **k):
        raise PermissionError("token file not readable")
    with pytest.raises(PermissionError):
        _check(monkeypatch, broken, broken)
