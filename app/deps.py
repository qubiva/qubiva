"""
Shared dependencies for Qubiva.

All singleton manager instances and dependency injection functions live here.
Route modules import what they need from this module.
"""

import os
import logging
import time

from dotenv import load_dotenv
from fastapi.templating import Jinja2Templates

from app.database_generic_operator import MongoDBManager
from app.user_authentication import UserAuthentication
from app.kms_manager import KMSManager
from app.project_manager import ProjectManager
from app.project_resource_locator import ProjectResourceLocator
from app.rbac import RBAC
from app.request_manager import RequestTracker
from app.log_streamer import CloudWatchLogStreamer
from app.log_persistence import LogPersistenceService
from app.terraform_versions import TerraformVersionManager
from app.tasks import TasksConfig
from app.email_service import EmailService
from app.scheduler import Scheduler
from app.app_config_manager import ConfigManager
from app.tags_manager import TagsManager
from app.cloud_alerts_manager import CloudAlertManager
from app.alert_configurator import AlertConfigurator
from app.artifacts_downloader import (
    ArtifactsFileHandler,
)
from app.stats import StatsProvider
from app.discovery_manager import DiscoveryManager
from app.discovery_dashboard import DiscoveryDashboard
from app.cloud_schema import CloudSchemaRegistry
from app.query_session import QuerySessionManager
from app.chat_manager import ChatManager
from app.audit_logger import AuditLogger
from app.ai_gateway.manager import AIGatewayManager

load_dotenv()
logger = logging.getLogger("uvicorn.error")

# Conditional SSO import - requires python3-saml (xmlsec system dependency)
try:
    from app.sso_manager import SSOManager
    SSO_AVAILABLE = True
except ImportError:
    logger.info("SSO features disabled (python3-saml not installed)")
    SSOManager = None
    SSO_AVAILABLE = False

# ---------------------------------------------------------------------------
# Singleton manager instances
# ---------------------------------------------------------------------------

db_manager = MongoDBManager()
kms_manager = KMSManager()
email_service = EmailService(sender_email="admin@qubiva.io")
scheduler = Scheduler(db_manager, email_service)
rbac = RBAC(ConfigManager)
project_manager = ProjectManager(
    db_manager, kms_manager, email_service, rbac, scheduler
)
project_resource_locator = ProjectResourceLocator(project_manager)
authenticator = UserAuthentication(db_manager, kms_manager)

if SSO_AVAILABLE and SSOManager is not None:
    sso_manager = SSOManager(db_manager, kms_manager, project_manager)
    logger.info("SSO Manager initialized")
else:
    sso_manager = None
    logger.info("SSO Manager disabled (LOCAL_DEV mode or missing dependencies)")

master_admin = os.getenv("MASTER_ADMIN_USER", "admin@qubiva.local")
tf_versions_manager = TerraformVersionManager("app/terraform_versions.json")
request_tracker = RequestTracker(db_manager, email_service)
log_persistence = LogPersistenceService(ConfigManager)
logstreamer = CloudWatchLogStreamer(db_manager, log_persistence=log_persistence)
tasks_config = TasksConfig(db_manager, ConfigManager)
tags_manager = TagsManager(db_manager)
alerts_manager = CloudAlertManager(db_manager, email_service, project_manager)
alert_configurator = AlertConfigurator(project_manager, db_manager)
artifacts_handler = ArtifactsFileHandler()
stats_provider = StatsProvider(
    project_manager=project_manager,
    tasks_manager=tasks_config,
    cloud_alerts_manager=alerts_manager,
    scheduler=scheduler,
    request_tracker=request_tracker,
)
discovery_manager = DiscoveryManager(db_manager, ConfigManager)
discovery_dashboard = DiscoveryDashboard(db_manager, ConfigManager)

audit_logger = AuditLogger(config_manager=ConfigManager, db_manager=db_manager)

# Cloud Analyst (AI chat) components
schema_registry = CloudSchemaRegistry()
session_manager = QuerySessionManager(project_manager, ConfigManager)
stats_provider.session_manager = session_manager
chat_manager = ChatManager(
    db_manager=db_manager,
    config_manager=ConfigManager,
    session_manager=session_manager,
    schema_registry=schema_registry,
    project_manager=project_manager,
    rbac=rbac,
    request_tracker=request_tracker,
    log_streamer=logstreamer,
    audit_logger=audit_logger,
)

ai_gateway_manager = AIGatewayManager(ConfigManager, db_manager, kms_manager)

from app.managers.queue_manager import QueueManager
queue_manager = QueueManager(db_manager, ConfigManager)

# Runner pod pools (pre-warmed pods for IaC/discovery batch runs)
from app.runner_pool import RunnerPoolManager, RunnerType

iac_pool_manager = RunnerPoolManager(
    RunnerType.IAC, ConfigManager, tf_versions=tf_versions_manager
)
discovery_pool_manager = RunnerPoolManager(
    RunnerType.DISCOVERY, ConfigManager
)

# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------

templates = Jinja2Templates(directory="pages/jinja2templates")

# Starlette 0.36+ changed TemplateResponse to require request as the first
# positional arg instead of inside the context dict. This shim keeps all
# existing call sites working without modification.
_orig_tr = templates.TemplateResponse


def _compat_tr(name_or_request, context_or_name=None, *args, **kwargs):
    if isinstance(name_or_request, str):
        ctx = dict(context_or_name or {})
        request = ctx.pop("request", None)
        if request is not None:  # permissions held anywhere, for the sidebar (app/auth_helpers._for_page)
            ctx.setdefault("anywhere_permissions", getattr(request.state, "anywhere_permissions", []))
        return _orig_tr(request, name_or_request, ctx, *args, **kwargs)
    return _orig_tr(name_or_request, context_or_name, *args, **kwargs)


templates.TemplateResponse = _compat_tr

# Static content URL for CDN override
static_content_url = os.getenv("STATIC_CONTENT_URL", "")
if static_content_url and not static_content_url.startswith("http"):
    static_content_url = "https://" + static_content_url
templates.env.globals["static_content_url"] = static_content_url
templates.env.globals["app_base_url"] = ""  # Set properly in app.py lifespan

release_version = os.getenv("RELEASE_VERSION", "local-dev")
templates.env.globals["release_version"] = release_version


def app_banner() -> str:
    """The banner across the top of every page: App Settings, else APP_BANNER_MESSAGE."""
    saved = ConfigManager.get_config("system", "banner_message")
    return saved if isinstance(saved, str) and saved.strip() else os.getenv("APP_BANNER_MESSAGE", "")


templates.env.globals["app_banner"] = app_banner


def iac_engine_name() -> str:
    """OpenTofu or Terraform: the IaC engine this installation runs (App Settings, else Helm
    iacEngine), for every page's labels and messages."""
    from app.search import engine_label
    return engine_label()


templates.env.globals["iac_engine_name"] = iac_engine_name

from app.pages import NavGroup  # noqa: E402
templates.env.globals["nav_groups"] = {g.key: g.label for g in NavGroup}  # sidebar section headers


# ---------------------------------------------------------------------------
# Dependency injection functions
# ---------------------------------------------------------------------------

def get_request_tracker():
    return request_tracker


async def get_scheduler():
    return scheduler


async def get_log_streamer():
    return logstreamer


def get_llm_api_key() -> str:
    """Resolve the LLM API key from config and/or environment.

    Checks config ``cloud_analyst.llm.api_key`` first (supports hot-reload),
    then falls back to the env var named in ``cloud_analyst.llm.api_key_env``.
    Returns empty string if neither is set.
    """
    analyst_config = ConfigManager.get_config("cloud_analyst") or {}
    llm_config = analyst_config.get("llm", {})
    api_key = llm_config.get("api_key") or ""
    api_key_env = llm_config.get("api_key_env", "")
    if api_key_env:
        api_key = os.environ.get(api_key_env, "") or api_key
    return api_key


def analyst_missing() -> list:
    """What the Cloud Analyst lacks to be set up: a provider, a model, an API key (any of
    them from Helm or App Settings). Empty when set up."""
    llm_config = (ConfigManager.get_config("cloud_analyst") or {}).get("llm", {}) or {}
    return [name for name, ok in (("a model provider", llm_config.get("provider")), ("a model", llm_config.get("model")),
                                  ("an API key", get_llm_api_key())) if not ok]


def analyst_enabled() -> bool:
    """Switched on by hand (Helm cloudAnalyst.enabled or App Settings). A model alone is not enough."""
    return (ConfigManager.get_config("cloud_analyst") or {}).get("enabled") is True


def is_analyst_ready() -> bool:
    """The Cloud Analyst may be used: switched on, and a model provider, model and API key
    are set. Otherwise nobody sees it."""
    return analyst_enabled() and not analyst_missing()


def mcp_deployment_enabled() -> bool:
    """Deployment setting (Helm mcp.enabled): off here means off for everyone."""
    return (ConfigManager.get_config("mcp") or {}).get("enabled", True) is not False


_mcp_admin_enabled = True  # org admin switch, cached from the database


def mcp_enabled() -> bool:
    """MCP is on when the deployment allows it and the org admin hasn't turned it off."""
    return mcp_deployment_enabled() and _mcp_admin_enabled


async def load_mcp_setting():
    """Refresh the org admin's MCP switch from the database (all app instances)."""
    global _mcp_admin_enabled
    try:
        doc = await db_manager.find_document("org_settings", {"setting": "mcp"})
        _mcp_admin_enabled = (doc or {}).get("enabled", True) is not False
    except Exception as e:
        logging.getLogger("uvicorn.error").warning("Could not load MCP setting: %s", e)


async def save_mcp_setting(enabled: bool, by: str):
    global _mcp_admin_enabled
    await db_manager.update_one_document(
        "org_settings", {"setting": "mcp"},
        {"$set": {"setting": "mcp", "enabled": bool(enabled), "changed_by": by}}, upsert=True,
    )
    _mcp_admin_enabled = bool(enabled)


_last_mcp_use = 0.0
MCP_POOL_WINDOW_SECONDS = 2 * 3600


def mark_mcp_used():
    global _last_mcp_use
    _last_mcp_use = time.time()


def query_pool_wanted() -> bool:
    """Keep warm query pods only when something will use them: the Cloud
    Analyst is configured, or MCP was used in the last two hours."""
    return is_analyst_ready() or (
        mcp_enabled() and time.time() - _last_mcp_use < MCP_POOL_WINDOW_SECONDS
    )


def get_app_base_url() -> str:
    """
    Get the externally-reachable base URL for this Qubiva instance.
    Used for webhook URLs, email links, SAML config, etc.

    Resolution order:
    1. app.base_url from app config (ConfigMap)
    2. DOMAIN env var (backward compat, constructs https://{domain})
    3. None (caller must handle)
    """
    url = ConfigManager.get_config('app', 'base_url')
    if url:
        return url.rstrip('/')
    domain = os.getenv('DOMAIN')
    if domain:
        return f"https://{domain}"
    return None
