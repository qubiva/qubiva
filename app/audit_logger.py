"""
Audit logger — pushes structured audit events to Loki.

Every mutation (create/update/delete) on Qubiva resources, every sign-in and
every run action is logged as a structured JSON event to Loki with the label
{log_type="audit"}. This provides a queryable audit trail of who did what, when.

Audit events have their own retention period (Helm value audit.retentionDays)
and are shown on the Audit Log page and to the Cloud Analyst / MCP via the
get_audit_log tool.

If Loki cannot be reached, events are kept in MongoDB (collection
audit_outbox) and delivered later by flush_outbox(), so none are lost.
"""
import json
import logging
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Iterable, List, Optional

import httpx

from app import audit_events
from app.run_types import run_title, run_type_name

logger = logging.getLogger('uvicorn.error')

OUTBOX = "audit_outbox"
DAY_NS = 86400 * 10**9
# Loki refuses a single query longer than max_query_length (2232h = 93 days),
# so longer searches walk back in windows of this size.
WINDOW_NS = 90 * DAY_NS
# Loki's max_entries_limit_per_query (default 5000).
MAX_ENTRIES = 5000

# Categories, labels and project scope come from the event catalog.
# The vocabulary (app/audit_events): categories and severities the page knows.
CATEGORY_LABELS = {c.key: c.label for c in audit_events.Category}
CONFIGURATION = audit_events.Category.CONFIGURATION.key


def category_of(action: str) -> str:
    spec = audit_events.get(action)
    return spec.category.key if spec else CONFIGURATION


_VERBS = {"create": "Created", "update": "Changed", "delete": "Deleted", "add": "Added", "modify": "Changed",
          "rotate": "Rotated", "store": "Stored", "deactivate": "Deactivated", "reactivate": "Reactivated",
          "remove": "Removed", "revoke": "Revoked", "start": "Started", "approve": "Approved",
          "reject": "Rejected", "cancel": "Cancelled", "stop": "Stopped", "resolve": "Resolved",
          "install": "Installed", "configure": "Configured"}
_WORDS = {"ai": "AI", "llm": "LLM", "sso": "SSO", "mcp": "MCP", "github": "GitHub", "api": "API"}


def _humanise(name: str) -> str:
    """'api_token' -> 'API token', 'github_repo' -> 'GitHub repo'."""
    words = [_WORDS.get(w, w) for w in (name or "").split("_") if w]
    if words and words[0] == words[0].lower():
        words[0] = words[0].capitalize()
    return " ".join(words)


def action_label(action: str) -> str:
    """'update_cloud_account' -> 'Changed cloud account'."""
    spec = audit_events.get(action)
    if spec and spec.label:
        return spec.label
    words = (action or "").split("_")
    if not words or not words[0]:
        return ""
    head = _VERBS.get(words[0], words[0].capitalize())
    return " ".join([head] + [_WORDS.get(w, w) for w in words[1:]])


def run_type_label(request_type: str, phases=None, cloud_run_type: str = "") -> str:
    """Plan only, Plan and apply, Refresh state, Destroy, Benchmark, Query or Discovery."""
    return run_type_name(request_type, phases, cloud_run_type)


_STARTED_VIA = {"user": "Qubiva", "schedule": "Schedule", "github": "GitHub", "mcp": "MCP",
                "cloud_analyst": "Cloud Analyst"}


def started_via_label(source: str) -> str:
    """'mcp:Some App' -> 'MCP (Some App)'; 'schedule' -> 'Schedule'."""
    kind, _, client = (source or "").partition(":")
    label = _STARTED_VIA.get(kind, kind.replace("_", " ").title() if kind else "")
    if client and client.lower() != kind.lower():
        label += f" ({client})"
    return label


def _normalise(event: dict) -> dict:
    """Show run starts written by older code (start_plan, start_benchmark, or start_run
    with kind/source) exactly like current ones."""
    action = event.get("action", "")
    if action not in ("start_run", "start_plan", "start_benchmark"):
        return event
    d = dict(event.get("details") or {})
    if "run_type" not in d:
        if action == "start_plan":
            d["run_type"] = "Plan only"
        elif action == "start_benchmark":
            d["run_type"] = "Benchmark"
        else:
            kind = d.pop("kind", "")
            request_type = {"terraform": "terraform_run", "discovery": "discovery_run"}.get(kind, "query_run")
            d["run_type"] = run_type_label(request_type, d.get("phases"), kind)
    d.pop("kind", None)
    if "source" in d:
        d.setdefault("started_via", started_via_label(d.pop("source")))
    return {**event, "action": "start_run", "details": d}


def client_ip(request) -> str:
    """The caller's address: the first X-Forwarded-For hop (set by the ingress), else the socket peer."""
    if request is None:
        return ""
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded
    return request.client.host if getattr(request, "client", None) else ""


def retention_days() -> int:
    try:
        return int(os.environ.get("AUDIT_RETENTION_DAYS", "365"))
    except ValueError:
        return 365


def _q(value: str) -> str:
    """A LogQL double-quoted string."""
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _alternation(values: Iterable[str]) -> str:
    return "|".join(re.escape(v) for v in values)


SEVERITIES = audit_events.SEVERITIES


def build_selector(projects: Optional[List[str]] = None, include_org: bool = True, category: str = "",
                   project: str = "", user: str = "", text: str = "", severity: str = "") -> Optional[str]:
    """LogQL for a search. `projects` limits which projects may be seen (None = all);
    `include_org` allows org-level events (sign-in, users, SSO, AI settings).
    Returns None when the caller may see nothing that matches."""
    labels = ['app="qubiva"', 'log_type="audit"']
    if project:
        if projects is not None and project not in projects:
            return None
        labels.append(f"project={_q(project)}")
    else:
        visible = list(projects or []) if projects is not None else None
        if visible is not None:
            allowed = visible + (["_org"] if include_org else [])
            if not allowed:
                return None
            labels.append(f"project=~{_q(_alternation(allowed))}")
        elif not include_org:
            labels.append('project!="_org"')
    if category:
        if category not in CATEGORY_LABELS:
            return None
        if category == CONFIGURATION:
            # everything not in another category, so an event missing from the catalog still shows here
            others = [n for n, e in audit_events.EVENTS.items() if e.category.key != CONFIGURATION]
            labels.append(f"action!~{_q(_alternation(others))}")
        else:
            labels.append(f"action=~{_q(_alternation(audit_events.names_in(category)))}")
    if severity:
        if severity not in SEVERITIES:
            return None
        labels.append(f"severity={_q(severity)}")
    query = "{" + ", ".join(labels) + "}"
    if user:
        # Lines are json.dumps output, so a user field reads exactly like this.
        query += f" |= {_q(json.dumps({'user': user})[1:-1])}"
    if text:
        query += f" |~ {_q('(?i)' + re.escape(text))}"
    return query


def present(event: dict, ts_ns: str) -> dict:
    """An event as the page shows it."""
    event = _normalise(event)
    action = event.get("action", "")
    project = event.get("project_name") or ""
    outcome = event.get("outcome") or audit_events.Outcome.SUCCESS.value  # not stored before v0.7
    severity = event.get("severity") or audit_events.Severity.INFO.value
    # a refused or failed attempt did not happen, so it is named, not told in the past tense
    label = action_label(action) if outcome == audit_events.Outcome.SUCCESS.value else _humanise(action)
    category = audit_events.category(category_of(action))
    return {
        "ts": ts_ns,
        "timestamp": event.get("timestamp", ""),
        "user": event.get("user", ""),
        "action": action,
        "action_label": label,
        "category": category.key,
        "category_label": category.label,
        "category_icon": category.icon,
        "category_colour": category.colour,
        "severity": severity,
        "outcome": outcome,
        "ip": event.get("ip", ""),
        "target_type": event.get("target_type", ""),
        "target_label": _humanise(event.get("target_type", "")),
        "target_id": event.get("target_id", ""),
        "project": project,
        "details": event.get("details") or {},
        # 'IaC run · Plan only', 'Benchmark run' for events about a run
        "run_title": run_title((event.get("details") or {}).get("run_type", "")) if
        (event.get("details") or {}).get("run_type") else "",
    }


class AuditLogger:
    """Pushes audit events to Loki for long-term retention and querying."""

    def __init__(self, loki_url: str = None, config_manager=None, db_manager=None):
        self.loki_url = loki_url or os.environ.get(
            'LOKI_URL', 'http://loki.qubiva.svc.cluster.local:3100'
        )
        self.config_manager = config_manager
        self.db_manager = db_manager
        self._client = None

    def _get_client(self):
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    # ---- Writing -------------------------------------------------------------

    async def _push(self, labels: dict, ts_ns: int, line: str) -> Optional[str]:
        """Push one entry. Returns None on success, else the reason it failed."""
        payload = {"streams": [{"stream": labels, "values": [[str(ts_ns), line]]}]}
        try:
            resp = await self._get_client().post(
                f"{self.loki_url}/loki/api/v1/push",
                json=payload,
                headers={"Content-Type": "application/json"},
                timeout=5.0,  # a hung Loki must not hold up a sign-in; the event is kept for retry
            )
        except Exception as e:
            return f"unreachable: {e!r}"
        if resp.status_code in (200, 204):
            return None
        return f"{resp.status_code}: {resp.text[:200]}"

    async def log_event(
        self,
        action: str,
        user: str,
        target_type: str,
        target_id: str = "",
        project_name: str = "",
        details: Optional[dict] = None,
        severity: "audit_events.Severity" = None,
        outcome: "audit_events.Outcome" = audit_events.Outcome.SUCCESS,
        ip: str = "",
    ):
        """Record one audit event. Never raises.

        severity is required: the Severity declared where the event is written (a
        route's @audited, or shared code). A denied or failed outcome overrides it
        (warning / error), as app/audit_events.severity_for says.

        Args:
            action: What happened (e.g., "create_project", "approve_run", "login").
            user: Who performed the action (username/email).
            target_type: Type of resource (e.g., "project", "cloud_account", "workspace").
            target_id: Identifier of the affected resource.
            project_name: Project context (empty for org-level operations).
            details: Optional dict with extra context (never secrets or token values).
        """
        if audit_events.get(action) is None:
            # Still recorded (an audit event is never dropped), but it belongs in the catalog.
            logger.warning("Audit event '%s' is not declared in app/audit_events.py", action)
        if not isinstance(severity, audit_events.Severity):
            logger.error("Audit event '%s' written without a Severity (%r); recorded as warning", action, severity)
            severity = audit_events.Severity.WARNING
        if not isinstance(outcome, audit_events.Outcome):
            outcome = audit_events.Outcome.SUCCESS
        severity = audit_events.severity_for(severity, (), None, outcome)
        ts_ns = time.time_ns()
        event = {
            "action": action,
            "user": user,
            "target_type": target_type,
            "target_id": target_id,
            "project_name": project_name,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "severity": severity.value,
            "outcome": outcome.value,
        }
        if ip:
            event["ip"] = ip  # the caller's address, recorded by the framework for every event
        if details:
            event["details"] = details
        labels = {
            "app": "qubiva",
            "log_type": "audit",
            "action": action,
            "target_type": target_type,
            "project": project_name or "_org",
            # stored so the page can filter on them (events recorded before v0.7 have neither)
            "severity": severity.value,
            "outcome": outcome.value,
        }
        line = json.dumps(event, default=str)

        problem = await self._push(labels, ts_ns, line)
        if problem is None:
            return
        logger.warning("Audit push to Loki failed (%s); keeping the event for retry", problem)
        await self._keep(labels, ts_ns, line)

    async def _keep(self, labels: dict, ts_ns: int, line: str):
        if self.db_manager is None:
            logger.error("Audit event lost (no database for retry): %s", line[:300])
            return
        try:
            await self.db_manager.insert_document(OUTBOX, {
                "event_id": uuid.uuid4().hex, "labels": labels, "ts_ns": ts_ns, "line": line, "attempts": 0,
            })
        except Exception as e:
            logger.error("Audit event lost (database unavailable: %s): %s", e, line[:300])

    async def flush_outbox(self, batch: int = 500) -> int:
        """Deliver events kept while Loki was unavailable, oldest first. Returns how many
        were delivered. Each event is taken out of the store before it is pushed, so two
        app replicas never send the same one; a failed push puts it back."""
        if self.db_manager is None:
            return 0
        collection = self.db_manager.db[OUTBOX]
        delivered = 0
        for _ in range(batch):
            doc = await collection.find_one_and_delete({}, sort=[("ts_ns", 1)])
            if not doc:
                break
            problem = await self._push(doc["labels"], doc["ts_ns"], doc["line"])
            if problem and problem.startswith("400"):
                # Loki refuses entries far older than newer ones already in the stream.
                # Deliver it now; the event keeps its real time in its "timestamp" field.
                problem = await self._push(doc["labels"], time.time_ns(), doc["line"])
            if problem:
                doc.pop("_id", None)
                doc["attempts"] = doc.get("attempts", 0) + 1
                await collection.insert_one(doc)
                logger.warning("Audit retry failed (%s); %s event(s) delivered this round", problem, delivered)
                break
            delivered += 1
        if delivered:
            logger.info("Delivered %s delayed audit event(s) to Loki", delivered)
        return delivered

    async def pending_count(self) -> int:
        if self.db_manager is None:
            return 0
        try:
            return await self.db_manager.db[OUTBOX].count_documents({})
        except Exception:
            return 0

    # ---- Reading -------------------------------------------------------------

    async def _query(self, query: str, start_ns: int, end_ns: int, limit: int) -> list:
        """One Loki query, newest first, as (ts_ns, event dict). Raises on failure."""
        resp = await self._get_client().get(
            f"{self.loki_url}/loki/api/v1/query_range",
            params={"query": query, "direction": "backward", "limit": limit,
                    "start": str(start_ns), "end": str(end_ns)},
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Loki query failed ({resp.status_code}): {resp.text[:200]}")
        rows = []
        for stream in resp.json().get("data", {}).get("result", []):
            labels = stream.get("stream") or {}
            for ts, line in stream.get("values", []):
                try:
                    event = json.loads(line)
                except (ValueError, TypeError):
                    event = {"action": "", "details": {"raw": line}}
                # entries stored before severity/outcome were written into the line carry them as labels
                for key in ("severity", "outcome"):
                    if key not in event and labels.get(key):
                        event[key] = labels[key]
                rows.append((int(ts), event))
        rows.sort(key=lambda r: r[0], reverse=True)
        return rows

    async def _walk(self, query: str, start_ns: int, end_ns: int, limit: int):
        """Up to `limit` (ts_ns, event) rows in [start_ns, end_ns), newest first, walking
        back one window at a time. Returns (rows, next_end_ns or None when exhausted)."""
        found, cursor = [], end_ns
        while cursor > start_ns and len(found) < limit:
            window_start = max(start_ns, cursor - WINDOW_NS)
            want = min(limit - len(found), MAX_ENTRIES - 1)
            # One extra row tells a full window from an exhausted one, even if Loki
            # treats `end` as inclusive and repeats the row the last page ended on.
            raw = await self._query(query, window_start, cursor, want + 1)
            rows = [r for r in raw if r[0] < cursor][:want]
            found.extend(rows)
            cursor = rows[-1][0] if len(raw) > want and rows else window_start
        return found, (cursor if cursor > start_ns else None)

    async def search(self, query: str, start_ns: int, end_ns: int, limit: int = 100):
        """Events matching `query` in [start_ns, end_ns), newest first, at most `limit`.

        Returns (events, next_end_ns): pass next_end_ns as end_ns to get the next
        (older) page; it is None when there is nothing older in the range.
        """
        rows, cursor = await self._walk(query, start_ns, end_ns, limit)
        return [present(e, str(ts)) for ts, e in rows], cursor

    async def query_events(
        self,
        project_name: str = "",
        target_type: str = "",
        action: str = "",
        user: str = "",
        limit: int = 100,
        days_back: int = 30,
    ) -> list:
        """Query audit events from Loki (Cloud Analyst / MCP tool).

        Returns a list of parsed audit event dicts, newest first.
        """
        labels = ['log_type="audit"', 'app="qubiva"']
        if project_name:
            labels.append(f'project={_q(project_name)}')
        if target_type:
            labels.append(f'target_type={_q(target_type)}')
        if action:
            labels.append(f'action={_q(action)}')
        selector = "{" + ", ".join(labels) + "}"
        if user:
            selector += f" |= {_q(user)}"

        try:
            end_ns = time.time_ns()
            start_ns = end_ns - int(min(max(days_back, 1), 400)) * DAY_NS
            rows, _ = await self._walk(selector, start_ns, end_ns, limit)
            return [e for _, e in rows]
        except Exception as e:
            logger.warning("Failed to query audit events from Loki: %s", e)
            return []

    async def close(self):
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None


def time_range(range_key: str = "", start: str = "", end: str = ""):
    """(start_ns, end_ns) for a preset ('24h', '7d', '30d', '90d') or a custom ISO range."""
    now = datetime.now(timezone.utc)
    presets = {"24h": timedelta(hours=24), "7d": timedelta(days=7), "30d": timedelta(days=30),
               "90d": timedelta(days=90), "1y": timedelta(days=365)}
    if range_key in presets:
        return int((now - presets[range_key]).timestamp() * 1e9), int(now.timestamp() * 1e9) + 1

    def parse(value, default):
        if not value:
            return default
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)

    start_dt = parse(start, now - timedelta(days=7))
    end_dt = parse(end, now)
    if end_dt <= start_dt:
        raise ValueError("The end of the range must be after its start")
    return int(start_dt.timestamp() * 1e9), int(end_dt.timestamp() * 1e9)
