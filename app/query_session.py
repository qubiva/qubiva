"""Cloud query session pod manager — creates and manages per-chat query pods.

Each chat conversation gets its own query pod with cloud credentials configured.
Pods are created on conversation start and destroyed on close or idle timeout.
Queries are executed via asyncpg connecting to the query engine's PostgreSQL wire protocol.
"""
import asyncio
import base64
import json
import logging
import os
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import asyncpg
from kubernetes import client as k8s_client, config as k8s_config

from app.auth.cloud_auth import MultiCloudAuthentication

logger = logging.getLogger('uvicorn.error')

_SQL_COMMENTS = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


def prepare_read_query(sql: str):
    """Return (clean_sql, None) for a single read query, or (None, error).

    Queries come from an AI model (Cloud Analyst, MCP), so only one SELECT or
    WITH statement is accepted. It then runs in a read-only transaction, which
    is the real guard; this check just gives a clear message early.
    """
    if not isinstance(sql, str) or not sql.strip():
        return None, "Empty query"
    clean = _SQL_COMMENTS.sub(" ", sql).strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", clean):
        return None, "Only read queries are allowed (a single SELECT or WITH statement)."
    if ";" in clean:
        return None, "Only one statement is allowed per query."
    return clean, None


@dataclass
class QueryResult:
    """Result of a cloud SQL query."""
    columns: List[str]
    rows: List[dict]
    row_count: int
    truncated: bool = False
    error: Optional[str] = None


@dataclass
class SessionPod:
    """Tracks a running query session pod."""
    conversation_id: str
    pod_name: str
    namespace: str
    cloud_platform: Optional[str] = None  # may be None for org/project scope (multi-platform)
    status: str = "starting"  # starting, ready, error, terminated
    pod_ip: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    error_message: Optional[str] = None
    user: Optional[str] = None
    connected_accounts: Dict[str, str] = field(default_factory=dict)  # account_id -> platform
    # Per-pod database password: the pod's query engine listens on the cluster network,
    # so it must not use a well-known password. Kept in memory only (pods left over
    # from a previous app instance are deleted at startup).
    db_password: str = field(default_factory=lambda: secrets.token_urlsafe(24))


class QuerySessionManager:
    """Manages per-chat-session cloud query pods."""

    QUERY_ENGINE_PG_PORT = 9193
    QUERY_ENGINE_PG_USER = "steampipe"
    QUERY_ENGINE_PG_DATABASE = "steampipe"
    # Query engine plugins per cloud; Azure's Entra ID (users, groups, apps) is a
    # separate plugin that uses the same service principal.
    PLATFORM_PLUGINS = {"aws": ["aws"], "gcp": ["gcp"], "azure": ["azure", "azuread"]}

    def __init__(self, project_manager, config_manager):
        self.project_manager = project_manager
        self.config_manager = config_manager
        self.namespace = os.environ.get('K8S_NAMESPACE', 'default')
        self.runner_image = os.environ.get(
            'DISCOVERY_RUNNER_IMAGE', 'qubiva/discovery-runner:latest'
        )
        self._sessions: Dict[str, SessionPod] = {}
        self._connections: Dict[str, asyncpg.Connection] = {}
        # Pool: pre-warmed pods ready to be claimed by conversations
        self._pool: Dict[str, SessionPod] = {}  # pod_name -> SessionPod
        self._pool_replenish_lock = asyncio.Lock()
        self._init_k8s_client()

    def _init_k8s_client(self):
        """Initialize Kubernetes client (in-cluster or local kubeconfig)."""
        try:
            try:
                k8s_config.load_incluster_config()
            except k8s_config.ConfigException:
                k8s_config.load_kube_config()
            # kubernetes-python-client v29+ bug: auth_settings() checks
            # api_key['BearerToken'] but load_incluster_config() writes
            # api_key['authorization'], so no auth header is sent (system:anonymous).
            # Fix: wrap the refresh hook to keep both keys in sync.
            cfg = k8s_client.Configuration.get_default_copy()
            if 'authorization' in cfg.api_key and 'BearerToken' not in cfg.api_key:
                orig_hook = cfg.refresh_api_key_hook

                def _make_hook(h):
                    def _hook(c):
                        if h:
                            h(c)
                        if 'authorization' in c.api_key:
                            c.api_key['BearerToken'] = c.api_key['authorization']
                    return _hook
                cfg.refresh_api_key_hook = _make_hook(orig_hook)
                cfg.refresh_api_key_hook(cfg)
            api_client = k8s_client.ApiClient(configuration=cfg)
            self.core_v1 = k8s_client.CoreV1Api(api_client=api_client)
        except k8s_config.ConfigException:
            logger.warning("No Kubernetes config found — query session features disabled")
            self.core_v1 = None

    def _get_session_config(self) -> dict:
        """Get session configuration from app config."""
        analyst_config = self.config_manager.get_config("cloud_analyst") or {}
        return analyst_config.get("session", {})

    # ── Pod Pool Management ────────────────────────────────────────────

    def _get_pool_size(self) -> int:
        """Get configured pool size (0 = disabled)."""
        config = self._get_session_config()
        return config.get("pool_size", 0)

    async def start_pool(self):
        """Initialize the pod pool on app startup.

        Creates pool pods up to the configured pool_size. Each pool pod is
        a pre-warmed query engine instance with plugins installed and service
        running, but NO cloud credentials. Pods are claimed instantly when
        a user starts a new chat.
        """
        # Skip pool if no Kubernetes client (e.g. docker-compose demo)
        if self.core_v1 is None:
            logger.info("Session pod pool skipped (no Kubernetes client)")
            return

        # Pool pods left by a previous app instance are unusable (their database
        # password lived only in that instance's memory): always remove them.
        await self._cleanup_orphaned_pool_pods()

        from app.deps import query_pool_wanted
        if not query_pool_wanted():
            logger.info("Session pod pool skipped (no Cloud Analyst configured and no recent MCP use)")
            return

        pool_size = self._get_pool_size()
        if pool_size <= 0:
            logger.info("Session pod pool disabled (pool_size=0)")
            return

        logger.info("Initializing session pod pool (target size: %d)", pool_size)

        # Fill pool to target size
        await self._replenish_pool()

    async def _cleanup_orphaned_pool_pods(self):
        """Delete pool pods left over from a previous app instance."""
        try:
            pods = self.core_v1.list_namespaced_pod(
                namespace=self.namespace,
                label_selector="managed-by=qubiva-analyst,pool=true",
            )
            for pod in pods.items:
                try:
                    self.core_v1.delete_namespaced_pod(
                        name=pod.metadata.name,
                        namespace=self.namespace,
                        grace_period_seconds=0,
                    )
                    logger.info("Cleaned up orphaned pool pod: %s", pod.metadata.name)
                except k8s_client.ApiException:
                    pass
        except Exception as e:
            logger.warning("Failed to clean up orphaned pool pods: %s", e)

    async def _replenish_pool(self):
        """Ensure the pool has enough ready pods."""
        if self.core_v1 is None:
            return

        # Skip if LLM provider is not configured
        from app.deps import query_pool_wanted
        if not query_pool_wanted():
            return

        pool_size = self._get_pool_size()
        if pool_size <= 0:
            return

        async with self._pool_replenish_lock:
            current = len(self._pool)
            needed = pool_size - current
            if needed <= 0:
                return

            logger.info(
                "Replenishing pod pool: %d/%d (creating %d)",
                current, pool_size, needed,
            )
            for _ in range(needed):
                await self._create_pool_pod()

    async def _create_pool_pod(self):
        """Create a single pre-warmed pool pod."""
        pool_id = uuid.uuid4().hex[:10]
        pod_name = f"analyst-pool-{pool_id}"

        try:
            # Build env vars — install all plugins since we don't know the platform yet
            env_vars = self._build_pod_env_vars_lazy(cloud_platform=None)

            # Track in pool with a placeholder SessionPod (it holds the pod's password)
            session = SessionPod(
                conversation_id=f"pool-{pool_id}",
                pod_name=pod_name,
                namespace=self.namespace,
                cloud_platform=None,
                status="starting",
            )

            # Create pod with pool label
            pod = self._build_pod_spec(pod_name, env_vars, session.db_password, pool=True)
            self.core_v1.create_namespaced_pod(
                namespace=self.namespace, body=pod
            )
            logger.info("Created pool pod: %s", pod_name)
            self._pool[pod_name] = session

            # Wait for readiness in background
            asyncio.create_task(self._wait_for_pool_pod_ready(pod_name))

        except Exception as e:
            logger.error("Failed to create pool pod %s: %s", pod_name, e)

    def _startup_timeout(self) -> int:
        """Seconds a query pod may take to start. The runner downloads the query
        engine and plugins at start-up, which takes about two minutes on a cold
        node, so the limit must allow well beyond that."""
        try:
            return max(60, int(self._get_session_config().get("startup_timeout_seconds", 300)))
        except (TypeError, ValueError):
            return 300

    async def _wait_for_pool_pod_ready(self, pod_name: str, timeout: Optional[int] = None):
        """Wait for a pool pod to become ready."""
        timeout = timeout or self._startup_timeout()
        session = self._pool.get(pod_name)
        if not session:
            return

        start = time.time()
        while time.time() - start < timeout:
            try:
                pod = self.core_v1.read_namespaced_pod_status(
                    name=pod_name, namespace=self.namespace
                )
                if pod.status.phase in ("Failed", "Unknown"):
                    logger.warning("Pool pod %s failed", pod_name)
                    self._pool.pop(pod_name, None)
                    return

                if pod.status.container_statuses:
                    cs = pod.status.container_statuses[0]
                    if cs.ready:
                        session.status = "ready"
                        session.pod_ip = pod.status.pod_ip
                        logger.info("Pool pod %s ready at %s", pod_name, session.pod_ip)
                        return

                    if cs.state and cs.state.waiting:
                        reason = cs.state.waiting.reason or ""
                        fatal = {"ErrImagePull", "ImagePullBackOff",
                                 "InvalidImageName", "CrashLoopBackOff"}
                        if reason in fatal:
                            logger.warning("Pool pod %s fatal: %s", pod_name, reason)
                            self._pool.pop(pod_name, None)
                            return

            except k8s_client.ApiException as e:
                if e.status == 404:
                    self._pool.pop(pod_name, None)
                    return

            await asyncio.sleep(3)

        # Timeout — remove from pool and delete
        logger.warning("Pool pod %s timed out waiting for ready", pod_name)
        self._pool.pop(pod_name, None)
        try:
            self.core_v1.delete_namespaced_pod(
                name=pod_name, namespace=self.namespace, grace_period_seconds=0
            )
        except Exception:
            pass

    def _claim_pool_pod(self, conversation_id: str, user: Optional[str] = None) -> Optional[SessionPod]:
        """Try to claim a ready pod from the pool.

        Returns a SessionPod if successful, None if pool is empty or no ready pods.
        """
        for pod_name, session in list(self._pool.items()):
            if session.status == "ready":
                # Claim it
                self._pool.pop(pod_name)
                session.conversation_id = conversation_id
                session.user = user
                session.last_activity = time.time()
                self._sessions[conversation_id] = session
                logger.info(
                    "Claimed pool pod %s for conversation %s",
                    pod_name, conversation_id[:12],
                )
                # Trigger replenishment in background
                asyncio.create_task(self._replenish_pool())
                return session
        return None

    async def on_config_change(self, changed_keys: list):
        """React to config changes detected by ConfigManager.

        If cloud_analyst config changed, adjust the analyst pod pool:
        - Pool size increased: replenish adds more pods
        - Pool size decreased: drain excess idle pods
        - Pool disabled (size=0 or no LLM key): drain all idle pods
        """
        if "cloud_analyst" not in changed_keys:
            return

        # Re-read config
        from app.deps import query_pool_wanted
        ready = query_pool_wanted()
        new_size = self._get_pool_size() if ready else 0
        idle = len(self._pool)

        logger.info(
            "Analyst pool config changed — target size: %d, current idle: %d, analyst ready: %s",
            new_size, idle, ready,
        )

        if new_size <= 0:
            # Pool disabled — drain all idle pods
            for pod_name in list(self._pool.keys()):
                pod = self._pool.pop(pod_name, None)
                if pod:
                    try:
                        self.core_v1.delete_namespaced_pod(
                            name=pod_name, namespace=self.namespace,
                            grace_period_seconds=0,
                        )
                    except Exception:
                        pass
                    logger.info("Drained analyst pool pod (pool disabled): %s", pod_name)
            return

        if idle > new_size:
            # Shrink — remove excess idle pods (oldest first)
            excess = idle - new_size
            pods_by_age = sorted(
                self._pool.items(),
                key=lambda kv: kv[1].created_at,
            )
            for pod_name, _ in pods_by_age[:excess]:
                self._pool.pop(pod_name, None)
                try:
                    self.core_v1.delete_namespaced_pod(
                        name=pod_name, namespace=self.namespace,
                        grace_period_seconds=0,
                    )
                except Exception:
                    pass
                logger.info("Drained excess analyst pool pod: %s", pod_name)
        elif idle < new_size:
            # Grow — replenish will create more pods
            await self._replenish_pool()

    async def pool_maintenance_loop(self):
        """Background loop to maintain pool size and clean up stale pool pods.

        Run this as a periodic task (e.g., every 30 seconds).
        """
        pool_size = self._get_pool_size()
        if pool_size <= 0:
            return

        # Nothing will use warm pods any more (no Analyst, MCP idle): free them.
        from app.deps import query_pool_wanted
        if not query_pool_wanted():
            for pod_name in list(self._pool.keys()):
                self._pool.pop(pod_name, None)
                try:
                    self.core_v1.delete_namespaced_pod(name=pod_name, namespace=self.namespace, grace_period_seconds=0)
                except Exception:
                    pass
                logger.info("Drained idle query pool pod: %s", pod_name)
            return

        # Remove pool pods that are stuck starting beyond the start-up limit
        stale_threshold = time.time() - self._startup_timeout()
        for pod_name, session in list(self._pool.items()):
            if session.status == "starting" and session.created_at < stale_threshold:
                logger.warning("Removing stale pool pod: %s", pod_name)
                self._pool.pop(pod_name, None)
                try:
                    self.core_v1.delete_namespaced_pod(
                        name=pod_name, namespace=self.namespace, grace_period_seconds=0
                    )
                except Exception:
                    pass

        # Replenish if needed
        await self._replenish_pool()

    def get_pool_summary(self) -> dict:
        """Return analyst pool status in the same format as RunnerPoolManager."""
        from app.deps import query_pool_wanted
        ready = query_pool_wanted()
        pool_size = self._get_pool_size() if ready else 0

        if pool_size <= 0:
            return {}

        ready_count = sum(1 for s in self._pool.values() if s.status == "ready")
        starting_count = sum(1 for s in self._pool.values() if s.status == "starting")
        busy_count = sum(1 for s in self._sessions.values() if s.status in ("starting", "ready"))

        return {
            "analyst": {
                "enabled": True,
                "target_size": pool_size,
                "ready": ready_count,
                "starting": starting_count,
                "busy": busy_count,
                "execution_mode": "pool_with_fallback",
            }
        }

    def count_active_sessions(self, user: str) -> int:
        """Count active (non-terminated) sessions for a user."""
        return sum(
            1 for s in self._sessions.values()
            if s.user == user and s.status in ("starting", "ready")
        )

    async def create_session_pod(
        self,
        conversation_id: str,
        cloud_platform: Optional[str] = None,
        user: Optional[str] = None,
    ) -> SessionPod:
        """Create a cloud query pod for a chat session (lazy connect).

        Tries to claim a pre-warmed pod from the pool first for instant
        readiness. Falls back to creating a new pod if pool is empty.

        Args:
            conversation_id: Unique conversation identifier.
            cloud_platform: Optional hint for primary platform (used for plugin install).
            user: Username who owns this session.

        Returns:
            SessionPod tracking object.
        """
        # Try to claim a ready pod from the pool
        claimed = self._claim_pool_pod(conversation_id, user)
        if claimed:
            claimed.cloud_platform = cloud_platform
            logger.info(
                "Instant session from pool pod %s for conversation %s",
                claimed.pod_name, conversation_id[:12],
            )
            return claimed

        # No pool pod available — create a new one
        short_id = conversation_id[:12].lower().replace("-", "")
        pod_name = f"analyst-{short_id}"

        session = SessionPod(
            conversation_id=conversation_id,
            pod_name=pod_name,
            namespace=self.namespace,
            cloud_platform=cloud_platform,
            user=user,
        )
        self._sessions[conversation_id] = session

        if self.core_v1 is None:
            session.status = "error"
            session.error_message = (
                "Live query sessions require Kubernetes. "
                "Deploy via Helm for the full experience."
            )
            logger.warning("Cannot create session pod — no Kubernetes client available")
            return session

        try:
            # Build minimal env vars — no credentials, just query engine setup
            env_vars = self._build_pod_env_vars_lazy(cloud_platform)

            # Create the K8s pod
            pod = self._build_pod_spec(pod_name, env_vars, session.db_password)
            self.core_v1.create_namespaced_pod(
                namespace=self.namespace, body=pod
            )
            logger.info("Created analyst session pod (lazy): %s", pod_name)

            # Wait for pod to be ready in background
            asyncio.create_task(
                self._wait_for_pod_ready(conversation_id, pod_name)
            )

            return session

        except Exception as e:
            session.status = "error"
            session.error_message = str(e)
            logger.error("Failed to create session pod %s: %s", pod_name, e)
            return session

    async def connect_account(
        self,
        conversation_id: str,
        platform: str,
        account_id: str,
        project_name: str,
    ) -> dict:
        """Dynamically connect a cloud account to an existing session pod.

        Decrypts credentials, writes a connection .spc config file into the pod,
        and creates/updates an aggregator if multiple accounts of the same
        platform are connected.

        Args:
            conversation_id: Session to add the account to.
            platform: Cloud platform (aws, gcp, azure).
            account_id: Cloud account identifier.
            project_name: Qubiva project containing the account.

        Returns:
            Dict with 'status' on success or 'error' on failure.
        """
        session = self._sessions.get(conversation_id)
        if not session:
            return {"error": "No active session for this conversation"}
        if session.status != "ready":
            return {"error": f"Session is not ready (status: {session.status})"}

        # Check if already connected
        if account_id in session.connected_accounts:
            return {"status": "already_connected", "account_id": account_id}

        session.last_activity = time.time()

        try:
            # 1. Decrypt credentials
            auth = MultiCloudAuthentication(
                platform, self.project_manager, project_name, account_id
            )
            await auth.initialize()
            env_vars = await auth.get_auth_env_vars()

            # 2./3. Build and write one connection per plugin the platform uses
            #       (Azure also gets an azuread connection for Entra ID tables).
            safe_id = account_id.replace("-", "_").replace(":", "_")
            conn_name = f"{platform}_{safe_id}"
            for plugin in self.PLATFORM_PLUGINS.get(platform, [platform]):
                plugin_conn = f"{plugin}_{safe_id}"
                spc_content = self._build_single_connection_spc(plugin, plugin_conn, env_vars)
                spc_path = f"/home/runner/config/{plugin_conn}.spc"
                write_result = await self.exec_in_pod(
                    conversation_id,
                    ["/bin/sh", "-c", f"cat > {spc_path} << 'SPCEOF'\n{spc_content}\nSPCEOF"],
                    timeout=15,
                )
                if "error" in write_result:
                    return {"error": f"Failed to write config: {write_result['error']}"}

            # 4. Also write env vars the plugin needs (for AWS/GCP/Azure auth)
            env_script = self._build_env_export_script(platform, env_vars, conn_name)
            if env_script:
                env_path = f"/home/runner/config/{conn_name}_env.sh"
                await self.exec_in_pod(
                    conversation_id,
                    ["/bin/sh", "-c", f"cat > {env_path} << 'ENVEOF'\n{env_script}\nENVEOF"],
                    timeout=15,
                )

            # 5. Track the connection
            session.connected_accounts[account_id] = platform

            # 6. Install plugin(s) if not already present
            plugins = self.PLATFORM_PLUGINS.get(platform, [platform])
            for plugin in plugins:
                await self._ensure_plugin_installed(conversation_id, plugin)

            # 7. Write/update the default connection per plugin (e.g. "aws")
            #    so that bare table names like aws_s3_bucket resolve correctly.
            #    - Single account: direct connection with credentials
            #    - Multiple accounts: aggregator over all named connections
            #    The query service is restarted once, after the last one.
            for i, plugin in enumerate(plugins):
                await self._write_default_platform_connection(
                    conversation_id, platform, session, env_vars,
                    plugin=plugin, restart=(i == len(plugins) - 1),
                )

            logger.info(
                "Connected account %s (%s) to session %s",
                account_id, platform, session.pod_name,
            )
            return {
                "status": "connected",
                "account_id": account_id,
                "connection_name": conn_name,
                "total_connected": len(session.connected_accounts),
            }

        except Exception as e:
            logger.error(
                "Failed to connect account %s to session %s: %s",
                account_id, session.pod_name, e,
            )
            return {"error": f"Failed to connect account: {e}"}

    def _build_single_connection_spc(
        self, platform: str, conn_name: str, env_vars: dict
    ) -> str:
        """Build an .spc connection block for a single account."""
        plugin = self._plugin_ref(platform)
        lines = [f'connection "{conn_name}" {{', f'  plugin = "{plugin}"']

        if platform == "aws":
            access_key = env_vars.get("AWS_ACCESS_KEY_ID", "")
            secret_key = env_vars.get("AWS_SECRET_ACCESS_KEY", "")
            session_token = env_vars.get("AWS_SESSION_TOKEN", "")
            lines.append(f'  access_key = "{access_key}"')
            lines.append(f'  secret_key = "{secret_key}"')
            if session_token:
                lines.append(f'  session_token = "{session_token}"')
            # Every region enabled in the account, like discovery and compliance scans
            lines.append('  regions = ["*"]')
        elif platform == "gcp":
            # GCP auth hands the service account key over base64-encoded
            # (GOOGLE_APPLICATION_CREDENTIALS_B64, the same as discovery runs).
            creds_json = env_vars.get("GOOGLE_APPLICATION_CREDENTIALS_CONTENT", "")
            if not creds_json and env_vars.get("GOOGLE_APPLICATION_CREDENTIALS_B64"):
                try:
                    creds_json = base64.b64decode(env_vars["GOOGLE_APPLICATION_CREDENTIALS_B64"]).decode("utf-8")
                except (ValueError, UnicodeDecodeError):
                    creds_json = ""
            if creds_json:
                # HCL heredocs interpolate ${...} and %{...}; keep the key text literal.
                safe = creds_json.replace("${", "$${").replace("%{", "%%{")
                lines.append(f'  credentials = <<-EOF\n{safe}\nEOF')
            project = (env_vars.get("GCP_PROJECT") or env_vars.get("CLOUDSDK_CORE_PROJECT")
                       or env_vars.get("CLOUD_ACCOUNT_ID") or "")
            if not project and creds_json:
                try:
                    project = json.loads(creds_json).get("project_id", "")
                except ValueError:
                    project = ""
            if project:
                lines.append(f'  project = "{project}"')
        elif platform == "azure":
            tenant_id = env_vars.get("ARM_TENANT_ID", env_vars.get("AZURE_TENANT_ID", ""))
            client_id = env_vars.get("ARM_CLIENT_ID", env_vars.get("AZURE_CLIENT_ID", ""))
            client_secret = env_vars.get("ARM_CLIENT_SECRET", env_vars.get("AZURE_CLIENT_SECRET", ""))
            sub_id = env_vars.get("ARM_SUBSCRIPTION_ID", env_vars.get("CLOUD_ACCOUNT_ID", ""))
            if tenant_id:
                lines.append(f'  tenant_id = "{tenant_id}"')
            if client_id:
                lines.append(f'  client_id = "{client_id}"')
            if client_secret:
                lines.append(f'  client_secret = "{client_secret}"')
            if sub_id:
                lines.append(f'  subscription_id = "{sub_id}"')
        elif platform == "azuread":
            # Entra ID is tenant-wide: same service principal, no subscription
            tenant_id = env_vars.get("ARM_TENANT_ID", env_vars.get("AZURE_TENANT_ID", ""))
            client_id = env_vars.get("ARM_CLIENT_ID", env_vars.get("AZURE_CLIENT_ID", ""))
            client_secret = env_vars.get("ARM_CLIENT_SECRET", env_vars.get("AZURE_CLIENT_SECRET", ""))
            if tenant_id:
                lines.append(f'  tenant_id = "{tenant_id}"')
            if client_id:
                lines.append(f'  client_id = "{client_id}"')
            if client_secret:
                lines.append(f'  client_secret = "{client_secret}"')

        lines.append("}")
        return "\n".join(lines)

    def _build_env_export_script(
        self, platform: str, env_vars: dict, conn_name: str
    ) -> Optional[str]:
        """Build shell export commands for cloud auth env vars (if needed)."""
        # For AWS, credentials are embedded in .spc — no env vars needed
        # For GCP/Azure, some plugins may read env vars too
        return None

    async def _ensure_plugin_installed(
        self, conversation_id: str, platform: str
    ):
        """Install a query engine plugin in the pod if not already present.

        Checks for the exact version the connection files name (plugin = "aws@1.38.2"):
        a different installed version would not satisfy that connection. Plugins are
        downloaded from Turbot's registry (they are not shipped in the runner image).
        """
        install_cmd = self._plugin_ref(platform)
        plugin_dir = install_cmd if "@" in install_cmd else f"{install_cmd}@latest"
        check = await self.exec_in_pod(
            conversation_id,
            ["/bin/sh", "-c",
             f"test -d /home/runner/plugins/hub.steampipe.io/plugins/turbot/{plugin_dir} && echo INSTALLED || echo MISSING"],
            timeout=10,
        )
        if "INSTALLED" in check.get("output", ""):
            return  # Already installed

        logger.info("Installing %s plugin in session pod", install_cmd)
        await self.exec_in_pod(
            conversation_id,
            ["/bin/sh", "-c",
             f"export HOME=/home/runner && export PATH=/home/runner/bin:$PATH && "
             f"sp plugin install {install_cmd} 2>&1"],
            timeout=180,
        )

    async def _write_default_platform_connection(
        self,
        conversation_id: str,
        platform: str,
        session: SessionPod,
        env_vars: dict,
        plugin: Optional[str] = None,
        restart: bool = True,
    ):
        """Write/update the bare connection for a plugin (e.g. connection "aws").

        This ensures unqualified table names like `aws_s3_bucket` resolve to real
        credentials instead of falling through to the empty default credential chain.

        - Single account connected: direct connection with embedded credentials.
        - Multiple accounts: aggregator over all named connections, plus
          a separate ``{plugin}_all`` alias.

        ``plugin`` defaults to the platform (Azure accounts also get "azuread").
        With ``restart=False`` the query service is not restarted (the caller
        restarts once after writing every plugin's connection).
        """
        plugin = plugin or platform
        same_platform_ids = [
            aid for aid, p in session.connected_accounts.items() if p == platform
        ]

        spc_path = f"/home/runner/config/{plugin}.spc"

        if len(same_platform_ids) == 1:
            # Single account — write a direct connection named after the bare plugin
            spc_content = self._build_single_connection_spc(plugin, plugin, env_vars)
        else:
            # Multiple accounts — write an aggregator named after the bare plugin
            conn_names = []
            for aid in same_platform_ids:
                safe_id = aid.replace("-", "_").replace(":", "_")
                conn_names.append(f"{plugin}_{safe_id}")
            conns_str = ", ".join(f'"{c}"' for c in conn_names)
            spc_content = (
                f'connection "{plugin}" {{\n'
                f'  plugin      = "{self._plugin_ref(plugin)}"\n'
                f'  type        = "aggregator"\n'
                f'  connections = [{conns_str}]\n'
                f'}}'
            )

            # Also write a {plugin}_all alias (for explicit cross-account queries)
            agg_all_path = f"/home/runner/config/{plugin}_all.spc"
            agg_all_spc = (
                f'connection "{plugin}_all" {{\n'
                f'  plugin      = "{self._plugin_ref(plugin)}"\n'
                f'  type        = "aggregator"\n'
                f'  connections = [{conns_str}]\n'
                f'}}'
            )
            await self.exec_in_pod(
                conversation_id,
                ["/bin/sh", "-c", f"cat > {agg_all_path} << 'SPCEOF'\n{agg_all_spc}\nSPCEOF"],
                timeout=15,
            )

        await self.exec_in_pod(
            conversation_id,
            ["/bin/sh", "-c", f"cat > {spc_path} << 'SPCEOF'\n{spc_content}\nSPCEOF"],
            timeout=15,
        )

        if not restart:
            return

        # Restart query service so it re-reads config files.
        # The file watcher is unreliable — a restart guarantees the new
        # connections are loaded before the next query.
        logger.info("Restarting query service in pod %s", session.pod_name)
        # A restart issued soon after the service started (connections still loading)
        # can leave no service running (seen on query engine v2.1 and v2.6), so check
        # and start it again with the same settings if needed.
        restart_result = await self.exec_in_pod(
            conversation_id,
            ["/bin/sh", "-c",
             "export HOME=/home/runner && export PATH=/home/runner/bin:$PATH && "
             "sp service restart --force 2>&1; "
             "sp service status 2>/dev/null | grep -q 'is running' || "
             "sp service start --database-port 9193 --database-listen network "
             "--database-password \"$QUERY_ENGINE_DB_PASSWORD\" 2>&1"],
            timeout=60,
        )
        if "error" in restart_result:
            logger.error("Query service restart failed in pod %s: %s", session.pod_name, restart_result["error"])
        else:
            output = restart_result.get("output", "")
            if "Error" in output:
                logger.error("Query service restart error in pod %s: %s", session.pod_name, output[:200])
            else:
                logger.info("Query service restart succeeded in pod %s", session.pod_name)
        # Wait for the service port to come back up
        await asyncio.sleep(3)

        # Drop cached asyncpg connection — next query will reconnect
        old_conn = self._connections.pop(conversation_id, None)
        if old_conn and not old_conn.is_closed():
            try:
                await old_conn.close()
            except Exception:
                pass

    def get_connected_accounts(self, conversation_id: str) -> List[dict]:
        """Return the list of currently connected accounts for a session."""
        session = self._sessions.get(conversation_id)
        if not session:
            return []
        return [
            {"account_id": aid, "platform": p}
            for aid, p in session.connected_accounts.items()
        ]

    def _plugin_ref(self, platform: str) -> str:
        """Plugin reference for connection files and installs: "aws@1.38.2" when the
        version is pinned (a pinned install is only usable under that name), else "aws".
        The pinned versions match the runner image's bundle.json (the compatibility
        check enforces it)."""
        version = self._get_query_engine_versions(platform).get("plugin_version", "latest")
        return f"{platform}@{str(version).lstrip('v')}" if version and version != "latest" else platform

    def _get_query_engine_versions(self, cloud_platform: str) -> dict:
        """Get query engine/plugin versions from app config.

        Returns dict with query_engine_version, plugin_version keys.
        Falls back to 'latest' if not configured.
        """
        versions_config = self.config_manager.get_config("query_engine_versions") or {}
        query_engine_version = versions_config.get("query_engine_version", "latest")
        plugin_versions = versions_config.get("plugin_versions", {})
        plugin_version = plugin_versions.get(cloud_platform, "latest")
        return {
            "query_engine_version": query_engine_version,
            "plugin_version": plugin_version,
        }

    def _build_pod_env_vars_lazy(
        self,
        cloud_platform: Optional[str] = None,
    ) -> List[k8s_client.V1EnvVar]:
        """Build minimal K8s env vars for a lazy-connect session pod.

        No credentials — just query engine setup. Accounts are connected later
        via connect_account() which writes .spc files into the running pod.
        """
        versions_config = self.config_manager.get_config("query_engine_versions") or {}
        query_engine_version = versions_config.get("query_engine_version", "latest")

        env_vars = [
            k8s_client.V1EnvVar(name="SESSION_MODE", value="interactive"),
            k8s_client.V1EnvVar(name="QUERY_ENGINE_VERSION", value=query_engine_version),
        ]

        # Hint which plugins to pre-install (speeds up first connect_account)
        if cloud_platform:
            plugin_versions = versions_config.get("plugin_versions", {})
            plugin_version = plugin_versions.get(cloud_platform, "latest")
            env_vars.append(k8s_client.V1EnvVar(name="CLOUD_PLATFORM", value=cloud_platform))
            env_vars.append(k8s_client.V1EnvVar(name="PLUGIN_VERSION", value=plugin_version))
        else:
            # Multi-platform: install all plugins
            env_vars.append(k8s_client.V1EnvVar(name="CLOUD_PLATFORM", value="all"))

        return env_vars

    def _build_pod_spec(
        self,
        pod_name: str,
        env_vars: List[k8s_client.V1EnvVar],
        db_password: str,
        pool: bool = False,
    ) -> k8s_client.V1Pod:
        """Build the K8s Pod spec for a cloud query session.

        Args:
            db_password: password the pod's query engine database is started with.
            pool: If True, adds pool=true label for pool management.
        """
        container = k8s_client.V1Container(
            name="query-engine",
            image=self.runner_image,
            image_pull_policy="IfNotPresent",
            # Override the runner's default entrypoint to start in service mode
            command=["/bin/sh", "-c"],
            args=[self._session_entrypoint_script()],
            env=env_vars + [k8s_client.V1EnvVar(name="QUERY_ENGINE_DB_PASSWORD", value=db_password)],
            ports=[
                k8s_client.V1ContainerPort(
                    container_port=self.QUERY_ENGINE_PG_PORT,
                    name="postgres",
                )
            ],
            resources=k8s_client.V1ResourceRequirements(
                requests={"memory": "512Mi", "cpu": "250m"},
                limits={"memory": "2Gi", "cpu": "1"},
            ),
            readiness_probe=k8s_client.V1Probe(
                tcp_socket=k8s_client.V1TCPSocketAction(
                    port=self.QUERY_ENGINE_PG_PORT,
                ),
                initial_delay_seconds=10,
                period_seconds=5,
                failure_threshold=12,  # Up to 70s total startup time
            ),
        )

        labels = {
            "app": "qubiva",
            "component": "analyst-session",
            "managed-by": "qubiva-analyst",
        }
        if pool:
            labels["pool"] = "true"

        return k8s_client.V1Pod(
            api_version="v1",
            kind="Pod",
            metadata=k8s_client.V1ObjectMeta(
                name=pod_name,
                namespace=self.namespace,
                labels=labels,
            ),
            spec=k8s_client.V1PodSpec(
                containers=[container],
                restart_policy="Never",
                service_account_name=os.environ.get(
                    "RUNNER_SERVICE_ACCOUNT", "qubiva-runner"
                ),
                # Auto-terminate after 30min if cleanup fails
                active_deadline_seconds=1800,
            ),
        )

    def _session_entrypoint_script(self) -> str:
        """Shell script that starts the query engine in service (database) mode.

        Lazy connect version:
        1. Downloads the query engine from Turbot (official release, renamed 'sp') at the
           version this release was tested with (bundle.json in the runner image holds
           version numbers only; no Turbot software is shipped in the image)
        2. Installs the plugin(s) for the CLOUD_PLATFORM hint at their pinned versions
        3. Starts the query service on port 9193 with the pod's own password
        4. Sleeps to keep the container alive (connections are added later via exec)
        """
        return """
set -e

export HOME="/home/runner"
export STEAMPIPE_INSTALL_DIR="/home/runner"
export STEAMPIPE_HOME="/home/runner/.steampipe"
export PATH="/home/runner/bin:$PATH"
export STEAMPIPE_UPDATE_CHECK=false
export STEAMPIPE_TELEMETRY=none

if [ -z "$QUERY_ENGINE_DB_PASSWORD" ]; then
    echo "QUERY_ENGINE_DB_PASSWORD is not set" >&2
    exit 1
fi

PLATFORM="${CLOUD_PLATFORM:-aws}"
VERSIONS="$HOME/bundle.json"
pinned() { [ -f "$VERSIONS" ] && jq -r "$1 // empty" "$VERSIONS" || true; }

# Download the query engine (official release) at the tested version
SP_VERSION="$(pinned .steampipe)"
SP_VERSION="${SP_VERSION:-${QUERY_ENGINE_VERSION:-latest}}"
if [ ! -x "$HOME/bin/sp" ]; then
    echo "Installing query engine ${SP_VERSION}..."
    mkdir -p "$HOME/bin"
    cd /tmp
    if [ "$SP_VERSION" = "latest" ]; then
        curl -fsSL "https://github.com/turbot/steampipe/releases/latest/download/steampipe_linux_amd64.tar.gz" -o steampipe.tar.gz
    else
        curl -fsSL "https://github.com/turbot/steampipe/releases/download/${SP_VERSION}/steampipe_linux_amd64.tar.gz" -o steampipe.tar.gz
    fi
    tar -xzf steampipe.tar.gz
    mv steampipe "$HOME/bin/sp"
    chmod +x "$HOME/bin/sp"
    rm -f steampipe.tar.gz
fi
cd "$HOME"

# Install plugin(s) at their tested versions — pre-installed so connect_account is fast
install_plugin() {
    v="$(pinned ".plugins[\\"$1\\"]")"
    if [ -n "$v" ]; then
        sp plugin install "$1@$v" 2>&1 || echo "Warning: Failed to install $1@$v plugin"
    else
        sp plugin install "$1" 2>&1 || echo "Warning: Failed to install $1 plugin"
    fi
}
if [ "$PLATFORM" = "all" ]; then
    echo "Installing all cloud plugins..."
    for p in aws gcp azure azuread; do install_plugin "$p"; done
else
    install_plugin "$PLATFORM"
    [ "$PLATFORM" = "azure" ] && install_plugin azuread
fi

# Remove default .spc files created by plugin install — they define empty
# connections that use the default credential chain (env vars / IMDS) and
# would shadow the explicit-credential connections we write via connect_account.
# In the query engine v2 the config dir is $HOME/config/ (not .steampipe/config/).
rm -f "$HOME/config/aws.spc" "$HOME/config/gcp.spc" "$HOME/config/azure.spc" "$HOME/config/azuread.spc"
echo "Cleaned up default plugin .spc files"

# Start query service in database mode — no connections yet
echo "Starting query service on port 9193 (lazy connect mode)..."
sp service start --database-port 9193 --database-listen network --database-password "$QUERY_ENGINE_DB_PASSWORD"

echo "Query session ready on port 9193 (no connections — use connect_account)"

# Keep container alive — query service runs in background
while true; do sleep 60; done
""".strip()

    async def _wait_for_pod_ready(
        self, conversation_id: str, pod_name: str, timeout: Optional[int] = None
    ):
        """Wait for the session pod to become ready."""
        timeout = timeout or self._startup_timeout()
        session = self._sessions.get(conversation_id)
        if not session:
            return

        start = time.time()
        while time.time() - start < timeout:
            try:
                pod = self.core_v1.read_namespaced_pod_status(
                    name=pod_name, namespace=self.namespace
                )

                # Check for fatal states
                if pod.status.phase in ("Failed", "Unknown"):
                    session.status = "error"
                    session.error_message = f"Pod entered {pod.status.phase} phase"
                    return

                # Check container readiness
                if pod.status.container_statuses:
                    cs = pod.status.container_statuses[0]
                    if cs.ready:
                        session.status = "ready"
                        session.pod_ip = pod.status.pod_ip
                        logger.info(
                            "Session pod %s ready at %s",
                            pod_name, session.pod_ip,
                        )
                        return

                    # Check for fatal container states
                    if cs.state and cs.state.waiting:
                        reason = cs.state.waiting.reason or ""
                        fatal = {
                            "ErrImagePull", "ImagePullBackOff",
                            "InvalidImageName", "CrashLoopBackOff",
                            "CreateContainerConfigError",
                        }
                        if reason in fatal:
                            session.status = "error"
                            session.error_message = (
                                cs.state.waiting.message or reason
                            )
                            return

            except k8s_client.ApiException as e:
                if e.status == 404:
                    session.status = "error"
                    session.error_message = "Pod was deleted before becoming ready"
                    return
                logger.warning("Error checking pod %s: %s", pod_name, e.reason)

            await asyncio.sleep(3)

        # Timeout
        session.status = "error"
        session.error_message = f"Pod did not become ready within {timeout}s"
        logger.warning("Session pod %s timed out waiting for readiness", pod_name)

    async def execute_query(
        self,
        conversation_id: str,
        sql: str,
        timeout: Optional[int] = None,
    ) -> QueryResult:
        """Execute a SQL query against the session's cloud query pod.

        Args:
            conversation_id: Conversation whose pod to query.
            sql: SQL query to execute.
            timeout: Query timeout in seconds (default from config).

        Returns:
            QueryResult with rows, columns, and metadata.
        """
        session = self._sessions.get(conversation_id)
        if not session:
            return QueryResult(
                columns=[], rows=[], row_count=0,
                error="No active session for this conversation",
            )

        if session.status != "ready":
            return QueryResult(
                columns=[], rows=[], row_count=0,
                error=f"Session is not ready (status: {session.status})",
            )

        session_config = self._get_session_config()
        if timeout is None:
            timeout = session_config.get("query_timeout_seconds", 120)
        max_rows = session_config.get("max_result_rows", 500)

        session.last_activity = time.time()

        clean_sql, problem = prepare_read_query(sql)
        if problem:
            return QueryResult(columns=[], rows=[], row_count=0, error=problem)

        try:
            conn = await self._get_connection(conversation_id)

            async def _fetch():
                # Read-only transaction: no writes even if the check above is
                # bypassed. A cursor fetches at most max_rows + 1 rows, so a
                # huge result never has to fit in memory.
                async with conn.transaction(readonly=True):
                    cursor = await conn.cursor(clean_sql)
                    return await cursor.fetch(max_rows + 1)

            rows = await asyncio.wait_for(_fetch(), timeout=timeout)

            if not rows:
                return QueryResult(columns=[], rows=[], row_count=0)

            columns = list(rows[0].keys())
            truncated = len(rows) > max_rows
            result_rows = [dict(r) for r in rows[:max_rows]]

            # Convert non-serializable types to strings
            for row in result_rows:
                for key, value in row.items():
                    if not isinstance(value, (str, int, float, bool, type(None), list, dict)):
                        row[key] = str(value)

            return QueryResult(
                columns=columns,
                rows=result_rows,
                row_count=len(result_rows),  # rows returned; truncated=True means there were more
                truncated=truncated,
            )

        except asyncio.TimeoutError:
            return QueryResult(
                columns=[], rows=[], row_count=0,
                error=f"Query timed out after {timeout}s",
            )
        except asyncpg.PostgresError as e:
            return QueryResult(
                columns=[], rows=[], row_count=0,
                error=f"Query error: {e}",
            )
        except Exception as e:
            # Connection may be stale — drop it so next query reconnects
            self._connections.pop(conversation_id, None)
            return QueryResult(
                columns=[], rows=[], row_count=0,
                error=f"Execution error: {e}",
            )

    async def _get_connection(self, conversation_id: str) -> asyncpg.Connection:
        """Get or create an asyncpg connection to the session pod."""
        conn = self._connections.get(conversation_id)
        if conn and not conn.is_closed():
            return conn

        session = self._sessions[conversation_id]
        if not session.pod_ip:
            raise RuntimeError("Pod IP not available")

        conn = await asyncpg.connect(
            host=session.pod_ip,
            port=self.QUERY_ENGINE_PG_PORT,
            user=self.QUERY_ENGINE_PG_USER,
            password=session.db_password,
            database=self.QUERY_ENGINE_PG_DATABASE,
        )
        self._connections[conversation_id] = conn
        return conn

    async def exec_in_pod(
        self,
        conversation_id: str,
        command: List[str],
        timeout: int = 300,
    ) -> dict:
        """Execute a command in the session pod via K8s exec.

        Args:
            conversation_id: Conversation whose pod to run the command in.
            command: Command and args as a list (passed to K8s exec).
            timeout: Timeout in seconds.

        Returns:
            Dict with 'output' key on success, 'error' key on failure.
        """
        session = self._sessions.get(conversation_id)
        if not session:
            return {"error": "No active session for this conversation"}
        if session.status != "ready":
            return {"error": f"Session is not ready (status: {session.status})"}

        session.last_activity = time.time()

        try:
            from kubernetes.stream import stream as k8s_stream

            def _exec():
                return k8s_stream(
                    self.core_v1.connect_get_namespaced_pod_exec,
                    name=session.pod_name,
                    namespace=self.namespace,
                    command=command,
                    stderr=True,
                    stdout=True,
                    stdin=False,
                    tty=False,
                )

            output = await asyncio.wait_for(
                asyncio.to_thread(_exec),
                timeout=timeout,
            )
            return {"output": output}

        except asyncio.TimeoutError:
            return {"error": f"Command timed out after {timeout}s"}
        except Exception as e:
            return {"error": f"Command execution failed: {e}"}

    async def get_session_status(self, conversation_id: str) -> str:
        """Get the current status of a session pod."""
        session = self._sessions.get(conversation_id)
        if not session:
            return "terminated"
        return session.status

    async def get_session_error(self, conversation_id: str) -> Optional[str]:
        """Get error message if session is in error state."""
        session = self._sessions.get(conversation_id)
        if session:
            return session.error_message
        return None

    async def destroy_session_pod(self, conversation_id: str):
        """Destroy the session pod and clean up resources."""
        session = self._sessions.pop(conversation_id, None)
        if not session:
            return

        # Close DB connection
        conn = self._connections.pop(conversation_id, None)
        if conn and not conn.is_closed():
            try:
                await conn.close()
            except Exception:
                pass

        # Delete the K8s pod
        if self.core_v1 is not None:
            try:
                self.core_v1.delete_namespaced_pod(
                    name=session.pod_name,
                    namespace=self.namespace,
                    body=k8s_client.V1DeleteOptions(
                        grace_period_seconds=5,
                    ),
                )
                logger.info("Destroyed session pod: %s", session.pod_name)
            except k8s_client.ApiException as e:
                if e.status != 404:
                    logger.warning(
                        "Error deleting session pod %s: %s",
                        session.pod_name, e.reason,
                    )

        session.status = "terminated"

    async def cleanup_idle_sessions(self):
        """Destroy pods that have been idle beyond the timeout.

        Should be called periodically from a background task.
        """
        session_config = self._get_session_config()
        idle_timeout = session_config.get("idle_timeout_seconds", 900)
        now = time.time()

        idle_ids = [
            cid for cid, session in self._sessions.items()
            if session.status in ("ready", "error")
            and (now - session.last_activity) > idle_timeout
        ]

        for cid in idle_ids:
            logger.info(
                "Cleaning up idle session pod for conversation %s", cid
            )
            await self.destroy_session_pod(cid)

    async def cleanup_all_sessions(self):
        """Destroy all active session pods. Called on app shutdown."""
        conversation_ids = list(self._sessions.keys())
        for cid in conversation_ids:
            await self.destroy_session_pod(cid)
