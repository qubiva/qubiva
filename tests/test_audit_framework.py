"""The audit framework: every write route declares its auditing, every event is in
the catalog, and @audited records exactly what the route did."""
import importlib
import pathlib
import re
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from httpx import ASGITransport, AsyncClient

from app import audit_events
from app.audit_events import Category, Event, Outcome, Severity
from app.auditing import WRITE_METHODS, AuditSafetyNet, audit, audit_mark, audited, not_audited

APP = pathlib.Path(__file__).resolve().parent.parent / "app"


def all_routes():
    for f in sorted((APP / "routes").glob("*.py")):
        if f.stem == "__init__":
            continue
        module = importlib.import_module(f"app.routes.{f.stem}")
        router = getattr(module, "router", None)
        for route in getattr(router, "routes", []):
            if isinstance(route, APIRoute):
                yield f.stem, route


# --- the rules that keep the audit log complete ------------------------------------

def test_every_write_route_declares_its_auditing():
    """A new route that can change something must say how it is audited:
    @audited("<event>") or @not_audited("<reason>")."""
    missing = [f"{m} {sorted(r.methods & WRITE_METHODS)} {r.path}" for m, r in all_routes()
               if r.methods & WRITE_METHODS and audit_mark(r.endpoint) is None]
    assert not missing, "Write routes without @audited / @not_audited:\n  " + "\n  ".join(missing)


def test_every_log_event_call_states_a_severity():
    """Events are written with a Severity declared where they are written."""
    for p in APP.rglob("*.py"):
        src = p.read_text(encoding="utf-8")
        for m in re.finditer(r"\.log_event\(", src):
            call = src[m.start():src.find(")\n", m.start()) + 1]
            if "def log_event" in src[max(0, m.start() - 20):m.start()]:
                continue
            assert "severity=" in call, f"{p.name}: log_event without severity: {call[:120]}"


def test_routes_declare_their_events_with_the_vocabulary():
    for _ in all_routes():
        pass  # importing every route registers its events
    assert len(audit_events.EVENTS) > 60
    for e in audit_events.EVENTS.values():
        assert isinstance(e.category, audit_events.Category) and isinstance(e.severity, audit_events.Severity)


def test_severity_and_category_must_be_vocabulary_members():
    with pytest.raises(TypeError):
        audited("test_strings_refused", category=audit_events.Category.OTHER, severity="warning")
    with pytest.raises(TypeError):
        audited("test_strings_refused", category="other", severity=audit_events.Severity.WARNING)
    with pytest.raises(TypeError):
        audited("test_no_severity", category=audit_events.Category.OTHER)


def test_declaring_one_event_two_different_ways_fails():
    E, C, S = audit_events.Event, audit_events.Category, audit_events.Severity
    E("test_twice", C.OTHER, S.INFO)
    E("test_twice", C.OTHER, S.INFO)  # the same again is fine
    with pytest.raises(ValueError, match="declared twice"):
        E("test_twice", C.OTHER, S.WARNING)


def test_the_vocabulary_is_what_the_page_gets():
    from app.routes import audit as audit_routes
    assert {c.key for c in audit_events.Category} == set(audit_routes.CATEGORY_LABELS)
    assert audit_events.Severity.WARNING.short == "WARN" and audit_events.Severity.ERROR.colour


def test_not_audited_needs_a_reason():
    with pytest.raises(ValueError):
        not_audited("  ")


def test_every_not_audited_route_gives_a_reason():
    for _, r in all_routes():
        mark = audit_mark(r.endpoint)
        if mark and mark["kind"] == "not_audited":
            assert len(mark["reason"]) > 10, r.path


# --- what @audited records ----------------------------------------------------------

def _app():
    app = FastAPI()

    @app.post("/p/{project_name}/w/{workspace_name}")
    @audited("update_workspace", category=Category.CONFIGURATION, severity=Severity.INFO,
             target_type="workspace", target="workspace_name")
    async def change(project_name: str, workspace_name: str, mode: str = "ok"):
        if mode == "raise":
            raise HTTPException(status_code=400, detail="no")
        if mode == "error":
            return JSONResponse(status_code=409, content={})
        if mode == "skip":
            audit.skip()
        if mode == "forbidden":
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        if mode == "crash":
            raise RuntimeError("boom")
        audit.note(note="x", empty=None)
        return {"ok": True}

    @app.post("/login")
    @audited("login", category=Category.SIGN_IN, severity=Severity.INFO, target_type="user", org_level=True,
             label="Signed in",
             also=(Event("login_failed", Category.SIGN_IN, Severity.WARNING, "user", org_level=True,
                         label="Failed sign-in"),))
    async def login(name: str, good: bool = True):
        audit.user(name)
        audit.target(name)
        if not good:
            audit.event("login_failed", reason="bad password")
            return JSONResponse(status_code=401, content={})
        return {"ok": True}

    @app.post("/users")
    @audited("create_user", category=Category.USERS_ROLES, severity=Severity.INFO, target_type="user",
             org_level=True, per_item=True)
    async def add_users(names: str = ""):
        for n in [x for x in names.split(",") if x]:
            audit.add(n)
        return {"ok": True}

    @app.post("/p/{project_name}/projects")
    @audited("delete_project", category=Category.CONFIGURATION, severity=Severity.WARNING, target_type="project",
             org_level=True, target="project_name")
    async def delete_project(project_name: str):
        return {"ok": True}

    @app.post("/undeclared/{project_name}")
    async def undeclared(project_name: str):
        return {"ok": True}

    @app.post("/quiet")
    @not_audited("tested: records nothing")
    async def quiet(no: bool = False):
        if no:
            raise HTTPException(status_code=403, detail="Not allowed here")
        return {"ok": True}

    app.add_middleware(AuditSafetyNet)
    return app


async def _call(path, **params):
    log = AsyncMock()
    with patch("app.deps.audit_logger.log_event", log):
        async with AsyncClient(transport=ASGITransport(app=_app()), base_url="http://t") as c:
            r = await c.post(path, params=params)
    return r, [(c.args, c.kwargs) for c in log.await_args_list]


async def test_success_records_the_event_with_target_project_and_details():
    r, calls = await _call("/p/alpha/w/ws1")
    assert r.status_code == 200 and len(calls) == 1
    args, kwargs = calls[0]
    assert args[:4] == ("update_workspace", "unknown", "workspace", "ws1")
    assert kwargs == {"project_name": "alpha", "details": {"note": "x"},  # None values are dropped
                      "severity": Severity.INFO, "outcome": Outcome.SUCCESS, "ip": "127.0.0.1"}


@pytest.mark.parametrize("mode", ["raise", "error", "skip"])
async def test_failures_and_skips_record_nothing(mode):
    _, calls = await _call("/p/alpha/w/ws1", mode=mode)
    assert calls == []


async def test_a_chosen_event_is_recorded_even_on_an_error_answer():
    r, calls = await _call("/login", name="a@x.io", good="false")
    assert r.status_code == 401
    (args, kwargs), = calls
    assert args[:4] == ("login_failed", "a@x.io", "user", "a@x.io")
    assert kwargs == {"project_name": "", "details": {"reason": "bad password"},  # sign-ins are org level
                      "severity": Severity.WARNING, "outcome": Outcome.SUCCESS, "ip": "127.0.0.1"}


async def test_one_event_per_item_and_none_without_items():
    _, calls = await _call("/users", names="a,b")
    assert [c[0][3] for c in calls] == ["a", "b"]
    _, calls = await _call("/users", names="")
    assert calls == []


async def test_org_level_events_are_never_filed_under_a_project():
    _, calls = await _call("/p/alpha/projects")
    assert calls[0][1]["project_name"] == ""


async def test_the_safety_net_records_an_undeclared_write_route():
    _, calls = await _call("/undeclared/alpha")
    (args, kwargs), = calls
    assert args[0] == "api_write" and args[3] == "POST /undeclared/{project_name}"
    assert kwargs["project_name"] == "alpha"


async def test_the_safety_net_leaves_declared_routes_alone():
    _, calls = await _call("/quiet")
    assert calls == []
    _, calls = await _call("/p/alpha/w/ws1")
    assert [c[0][0] for c in calls] == ["update_workspace"]  # not also api_write


def test_an_event_a_route_did_not_declare_is_refused():
    from app.auditing import _Pending, _current
    token = _current.set(_Pending(event="login", allowed=("login",)))
    try:
        with pytest.raises(ValueError):
            audit.event("delete_user")
    finally:
        _current.reset(token)


async def test_a_refusal_is_recorded_as_the_routes_event_denied():
    r, calls = await _call("/p/alpha/w/ws1", mode="forbidden")
    assert r.status_code == 403
    (args, kwargs), = calls
    assert args[:4] == ("update_workspace", "unknown", "workspace", "ws1")
    assert kwargs["outcome"] == Outcome.DENIED and kwargs["details"]["reason"] == "Insufficient permissions"
    assert kwargs["project_name"] == "alpha"


async def test_a_server_failure_is_recorded_as_failed():
    log = AsyncMock()
    with patch("app.deps.audit_logger.log_event", log):
        transport = ASGITransport(app=_app(), raise_app_exceptions=False)
        async with AsyncClient(transport=transport, base_url="http://t") as c:
            r = await c.post("/p/alpha/w/ws1", params={"mode": "crash"})
    assert r.status_code == 500
    kwargs = log.await_args.kwargs
    assert log.await_args.args[0] == "update_workspace" and kwargs["outcome"] == Outcome.FAILED


async def test_a_refusal_on_a_route_that_records_nothing_is_access_denied():
    r, calls = await _call("/quiet", no="true")
    assert r.status_code == 403
    (args, kwargs), = calls
    assert args[0] == "access_denied" and args[3] == "POST /quiet"
    assert kwargs["outcome"] == Outcome.DENIED and kwargs["details"]["reason"] == "Not allowed here"


async def test_repeated_refusals_are_counted_not_each_recorded():
    log = AsyncMock()
    app = _app()
    with patch("app.deps.audit_logger.log_event", log):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            for _ in range(5):
                await c.post("/quiet", params={"no": "true"})
    assert log.await_count == 1  # the other four are counted into the next entry


def test_severity_follows_the_outcome():
    from app.audit_events import severity_for, DESTROY
    assert severity_for(Severity.INFO, (), {}, Outcome.DENIED) == Severity.WARNING
    assert severity_for(Severity.INFO, (), {}, Outcome.FAILED) == Severity.ERROR
    assert severity_for(Severity.INFO, (DESTROY,), {"run_type": "Destroy"}) == Severity.WARNING
    assert severity_for(Severity.INFO, (DESTROY,), {"run_type": "Plan only"}) == Severity.INFO
