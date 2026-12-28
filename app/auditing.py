"""
Audit framework for routes.

Every route that can change something (POST, PUT, PATCH, DELETE) is marked, and
the route's own decorator is the whole configuration:

    @router.put("/api/v1/projects/{project_name}/workspaces/{workspace_name}/edit")
    @permissions(["project_workspace_edit"])
    @audited("update_workspace", severity=Severity.INFO, target="workspace_name")
    async def api_update_workspace(...):

severity must be a Severity (a plain string is refused when Qubiva starts); a
route writing several events gives one per event: {"login": Severity.INFO, ...}.
when=(DESTROY,) raises it for particular details (app/audit_events.When).
The catalog (app/audit_events.py) holds what each event is: category, label,
target type, org or project.

Every attempt gets an outcome, and the framework sets it:
  success  the route finished: its declared severity
  denied   refused with 403 (by @permissions, inside the route, or a read-only
           token): recorded as the route's own event, severity warning, with the
           permission it needs
  failed   Qubiva failed (500 or an unexpected error): severity error
A request that is simply wrong (400, 404, 409) changed nothing and records nothing,
unless the route chose an event with audit.event(...) (a failed sign-in).

Inside an audited route:
    audit.note(read_only=True)        add details (never secrets or token values)
    audit.target(value, type=None)    set what it was about, when not a route argument
    audit.event("login_failed")       record another declared event (also on an error)
    audit.user(name)                  who did it, when there is no signed-in user yet
    audit.add(target, **details)      one event per item (e.g. each user added)
    audit.skip()                      nothing changed: record nothing

@audited(..., recorded_elsewhere=True) declares a route whose success is written by
shared code (run starts, AI tool calls); its refusals are still recorded here.
@not_audited("why") marks a route that deliberately records nothing. AuditSafetyNet
records a successful write to any other route as "api_write", and any refused request
nobody recorded as "access_denied"; tests/test_audit_framework.py fails the build
until every write route is declared.
"""

import functools
import inspect
import json
import logging
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

from fastapi import HTTPException

from app import audit_events
from app.audit_events import Category, Event, Outcome, Severity, When  # noqa: F401 (re-exported for routes)

logger = logging.getLogger("uvicorn.error")

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MARK = "__qubiva_audit__"
REPEAT_WINDOW_S = 60  # identical refusals by the same user within this are counted, not each recorded

Target = Union[None, str, Callable[[Dict[str, Any]], Any]]

# Per request: whether anything was recorded (so the middleware does not add a second entry).
_request: ContextVar[Optional[dict]] = ContextVar("qubiva_audit_request", default=None)


def _mark_recorded():
    holder = _request.get()
    if holder is not None:
        holder["recorded"] = True


def current_ip() -> str:
    """The address of the request being handled ('' outside a request), for every event in it."""
    holder = _request.get()
    return (holder or {}).get("ip") or ""


def _ip_from_scope(scope) -> str:
    """The first X-Forwarded-For hop (set by the ingress), else the socket peer."""
    for name, value in scope.get("headers") or []:
        if name == b"x-forwarded-for":
            first = value.decode("latin-1").split(",")[0].strip()
            if first:
                return first
    client = scope.get("client")
    return client[0] if client else ""


@dataclass
class _Pending:
    event: str
    allowed: Tuple[str, ...]
    target: Target = None
    target_type: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)
    user: Optional[str] = None
    keep: bool = False
    skip: bool = False
    items: List[Tuple[str, Any, Dict[str, Any]]] = field(default_factory=list)
    per_item: bool = False


_current: ContextVar[Optional[_Pending]] = ContextVar("qubiva_audit", default=None)


class _Audit:
    """What an audited route can say about its event."""

    @staticmethod
    def _pending() -> Optional[_Pending]:
        pending = _current.get()
        if pending is None:
            logger.warning("audit.* called outside an @audited route; ignored")
        return pending

    def note(self, **details):
        p = self._pending()
        if p:
            p.details.update({k: v for k, v in details.items() if v is not None})

    def target(self, value, type: str = None):
        p = self._pending()
        if p:
            p.target, p.target_type = (lambda _kw: value), type or p.target_type

    def event(self, name: str, **details):
        p = self._pending()
        if p:
            if name not in p.allowed:
                raise ValueError(f"Route records '{name}' but declares only {p.allowed}")
            p.event, p.keep = name, True
            self.note(**details)

    def user(self, name: str):
        p = self._pending()
        if p:
            p.user = name

    def add(self, target, event: str = None, **details):
        p = self._pending()
        if p:
            name = event or p.event
            if name not in p.allowed:
                raise ValueError(f"Route records '{name}' but declares only {p.allowed}")
            p.items.append((name, target, {k: v for k, v in details.items() if v is not None}))

    def skip(self):
        p = self._pending()
        if p:
            p.skip = True


audit = _Audit()


def _resolve(target: Target, kwargs: Dict[str, Any]):
    """A route argument by name ("workspace_name", "body.token_name") or a function of the arguments."""
    if target is None:
        return ""
    if callable(target):
        return target(kwargs)
    value: Any = kwargs
    for part in target.split("."):
        value = value.get(part) if isinstance(value, dict) else getattr(value, part, None)
        if value is None:
            return ""
    return value


async def _log(name, user, target_type, target_id, project, details, severity, outcome):
    from app.deps import audit_logger
    spec = audit_events.get(name)
    await audit_logger.log_event(
        name, user or "unknown", target_type or spec.target_type, str(target_id if target_id is not None else ""),
        project_name="" if spec.org_level else (project or ""),
        details=details or None, severity=severity, outcome=outcome, ip=current_ip(),
    )
    _mark_recorded()


async def _write(mark: dict, p: _Pending, kwargs: Dict[str, Any]):
    user = p.user or (kwargs.get("user") or {}).get("username")
    items = p.items if (p.items or p.per_item) else [(p.event, None, p.details)]
    for name, target, details in items:
        target_id = _resolve(p.target, kwargs) if target is None else target
        severity = mark["specs"][name].severity_for(details)
        await _log(name, user, p.target_type, target_id, kwargs.get("project_name"), details, severity, Outcome.SUCCESS)


async def record_refusal(mark: dict, kwargs: Dict[str, Any], outcome: Outcome, reason: str = "",
                         needs: Optional[List[str]] = None, user: Optional[str] = None):
    """A refused or failed attempt at an audited route, as the route's own event."""
    try:
        event = mark["events"][0]
        details = {}
        if mark.get("details"):
            try:
                details.update(mark["details"](kwargs) or {})
            except Exception as e:  # describing the attempt must never hide it
                logger.debug("audit details for %s failed: %r", event, e)
        if reason:
            details["reason"] = str(reason)[:300]
        if needs:
            details["needs"] = list(needs)
        who = user or (kwargs.get("user") or {}).get("username")
        await _log(event, who, mark.get("target_type"), _resolve(mark.get("target"), kwargs), kwargs.get("project_name"),
                   details, mark["specs"][event].severity, outcome)
    except Exception as e:
        logger.warning("Could not record refused attempt: %r", e)


def audited(event, *, category: Category = None, severity: Severity = None, target_type: str = "",
            org_level: bool = False, label: str = None, when=(), also=(), target: Target = None,
            per_item: bool = False, details: Optional[Callable[[Dict[str, Any]], dict]] = None,
            recorded_elsewhere: bool = False):
    """Declare and record a route's event.

    event: its name, with category=Category.X and severity=Severity.Y (and target_type,
    org_level, label, when as needed); or an Event declared elsewhere (one shared code
    also writes). also: further Events the route may write through audit.event() /
    audit.add(). target: the route argument it is about. per_item: one event per
    audit.add(...), none when nothing was added. details(kwargs): what to keep about a
    refused or failed attempt (e.g. its run type). recorded_elsewhere: shared code
    records the success; refusals are still recorded here. See the module docstring."""
    if isinstance(event, Event):
        if category is not None or severity is not None or org_level or label or when:
            raise TypeError("Give either an Event or its name with category/severity, not both")
        primary = event  # target_type may still say what this route's refusals are about
    else:
        if recorded_elsewhere:
            raise TypeError("recorded_elsewhere needs the Event the shared code declares")
        primary = Event(event, category, severity, target_type, org_level, label, tuple(when or ()))
    extra = tuple(also or ())
    if not all(isinstance(e, Event) for e in extra):
        raise TypeError("also takes Event declarations")
    specs = {e.name: e for e in (primary,) + extra}
    names = tuple(specs)
    mark = {"kind": "audited", "events": names, "specs": specs, "recorded_elsewhere": recorded_elsewhere,
            "target": target, "target_type": target_type or primary.target_type, "details": details}

    def decorator(func):
        if recorded_elsewhere:
            @functools.wraps(func)
            async def passthrough(*args, **kwargs):
                return await _guard(mark, None, func, args, kwargs)
            setattr(passthrough, MARK, mark)
            return passthrough

        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            pending = _Pending(event=primary.name, allowed=names, target=target, per_item=per_item)
            return await _guard(mark, pending, func, args, kwargs)

        setattr(wrapper, MARK, mark)
        return wrapper

    return decorator


async def _guard(mark: dict, pending: Optional[_Pending], func, args, kwargs):
    """Run the route and record what happened."""
    token = _current.set(pending)
    try:
        result = func(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
    except HTTPException as e:
        _current.reset(token)
        if e.status_code == 403:
            await record_refusal(mark, kwargs, Outcome.DENIED, reason=e.detail)
        elif e.status_code >= 500:
            await record_refusal(mark, kwargs, Outcome.FAILED, reason=e.detail)
        elif pending and pending.keep and not pending.skip:
            await _safe_write(mark, pending, kwargs)
        raise
    except Exception as e:
        _current.reset(token)
        await record_refusal(mark, kwargs, Outcome.FAILED, reason=type(e).__name__)
        raise
    _current.reset(token)
    status = getattr(result, "status_code", 200) or 200
    if status == 403 and not (pending and pending.keep):
        await record_refusal(mark, kwargs, Outcome.DENIED)
    elif status >= 500:
        await record_refusal(mark, kwargs, Outcome.FAILED)
    elif pending and not pending.skip and (status < 400 or pending.keep):
        await _safe_write(mark, pending, kwargs)
    return result


async def _safe_write(mark, pending: _Pending, kwargs):
    try:
        await _write(mark, pending, kwargs)
    except Exception as e:  # auditing must never break the request
        logger.warning("Could not record audit event %s: %r", pending.event, e)


def not_audited(reason: str):
    """Mark a write route that deliberately records nothing (say why)."""
    if not reason or not reason.strip():
        raise ValueError("not_audited needs a reason")

    def decorator(func):
        setattr(func, MARK, {"kind": "not_audited", "reason": reason})
        return func

    return decorator


def audit_mark(endpoint) -> Optional[dict]:
    return getattr(endpoint, MARK, None)


# Written by the safety net below
API_WRITE = Event("api_write", Category.OTHER, Severity.WARNING, "api", label="Unlisted change")
ACCESS_DENIED = Event("access_denied", Category.SIGN_IN, Severity.WARNING, "api", label="Access denied")


class AuditSafetyNet:
    """ASGI middleware, the last line of the framework:
    - a successful write to a route with no audit declaration is recorded as
      'api_write' (method, route, status);
    - a request refused with 403 that nothing recorded (a read-only token, a page,
      a route that records nothing) is recorded: as the route's own event with
      outcome denied when the route is audited, else as 'access_denied'.
    Identical refusals by one user within a minute are counted into the next entry."""

    def __init__(self, app):
        self.app = app
        self._recent: Dict[Tuple[str, str, str], Tuple[float, int]] = {}

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        status, body = {}, []
        holder = {"recorded": False, "ip": _ip_from_scope(scope)}
        token = _request.set(holder)

        async def send_and_watch(message):
            if message.get("type") == "http.response.start":
                status["code"] = message.get("status", 500)
            elif message.get("type") == "http.response.body" and status.get("code") == 403 \
                    and sum(len(b) for b in body) < 2048:
                body.append(message.get("body") or b"")
            await send(message)

        try:
            await self.app(scope, receive, send_and_watch)
        finally:
            _request.reset(token)

        code = status.get("code", 500)
        endpoint = scope.get("endpoint")
        try:
            if code == 403 and not holder["recorded"] and endpoint is not None:
                await self._refused(scope, endpoint, body)
            elif (scope.get("method") in WRITE_METHODS and code < 400 and endpoint is not None
                  and audit_mark(endpoint) is None):
                await self._unlisted(scope, code)
        except Exception as e:
            logger.warning("Safety-net audit failed: %r", e)

    @staticmethod
    def _who(scope) -> str:
        return (scope.get("state") or {}).get("audit_user") or "unknown"

    @staticmethod
    def _route(scope) -> str:
        return getattr(scope.get("route"), "path", scope.get("path", ""))

    async def _unlisted(self, scope, code):
        route = self._route(scope)
        logger.warning("Write route %s %s has no audit declaration; recorded as api_write", scope["method"], route)
        await API_WRITE.write(self._who(scope), f"{scope['method']} {route}",
                              (scope.get("path_params") or {}).get("project_name", ""), {"status": code})

    async def _refused(self, scope, endpoint, body):
        user, route, method = self._who(scope), self._route(scope), scope.get("method", "")
        repeats = self._count_repeat(user, method, route)
        if repeats is None:
            return  # counted into the next entry
        reason = ""
        try:
            reason = str(json.loads(b"".join(body) or b"{}").get("detail") or "")[:300]
        except (ValueError, AttributeError):
            pass
        params = dict(scope.get("path_params") or {})
        details = {"reason": reason or None, "route": f"{method} {route}", "repeated": repeats or None}
        details = {k: v for k, v in details.items() if v is not None}
        mark = audit_mark(endpoint)
        if mark and mark.get("kind") == "audited":
            target = mark.get("target")
            await record_refusal(mark, params if isinstance(target, str) else {}, Outcome.DENIED,
                                 reason=reason, user=user)
            return
        await ACCESS_DENIED.write(user, f"{method} {route}", params.get("project_name", ""), details,
                                  outcome=Outcome.DENIED)

    def _count_repeat(self, user, method, route) -> Optional[int]:
        """None when this refusal repeats one recorded less than a minute ago (it is
        counted); otherwise how many were counted since the last entry."""
        now, key = time.time(), (user, method, route)
        last = self._recent.get(key)
        if last and now - last[0] < REPEAT_WINDOW_S:
            self._recent[key] = (last[0], last[1] + 1)
            return None
        self._recent[key] = (now, 0)
        if len(self._recent) > 10000:
            self._recent.clear()
        return last[1] if last else 0
