"""Whether this Qubiva can start runner jobs: a Kubernetes client can be configured, from the
pod's service account (every Helm install) or a kubeconfig.

Only the Kubernetes library's own "no configuration found" (ConfigException: no in-cluster
token or environment, no kubeconfig) counts as not connected. Any other error is raised as
itself, so a real deployment always sees its real error, never the message below. Loading
the configuration reads only the environment and files, so the answer is worked out once."""
from functools import lru_cache

NO_KUBERNETES = ("Runs need Kubernetes, and this Qubiva has no Kubernetes connection "
                 "(no service account or kubeconfig was found).")


@lru_cache(maxsize=1)
def kubernetes_connected() -> bool:
    from kubernetes import config
    from kubernetes.config.config_exception import ConfigException
    try:
        config.load_incluster_config()
        return True
    except ConfigException:
        pass
    try:
        config.load_kube_config()
        return True
    except (ConfigException, FileNotFoundError):
        return False
