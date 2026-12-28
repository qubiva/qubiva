"""Audit log: categories, LogQL scoping, searching back through Loki in windows,
the retry store for events Loki could not take, who sees what, and the events
written by sign-in and run routes."""
import json
import re
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

import app.audit_logger as al
from app.audit_logger import AuditLogger, build_selector, category_of, present

DAY = al.DAY_NS

# Events are declared on the routes that write them: load every route so they are registered.
import importlib as _importlib  # noqa: E402
import pathlib as _pathlib  # noqa: E402
for _f in sorted((_pathlib.Path(__file__).resolve().parents[1] / "app" / "routes").glob("*.py")):
    if _f.stem != "__init__":
        _importlib.import_module(f"app.routes.{_f.stem}")


# --- categories ---------------------------------------------------------------

@pytest.mark.parametrize("action,category", [
    ("login", "sign_in"), ("login_failed", "sign_in"), ("logout", "sign_in"), ("password_reset", "sign_in"),
    ("create_api_token", "tokens"), ("revoke_project_token", "tokens"),
    ("start_run", "runs"), ("approve_run", "runs"), ("start_benchmark", "runs"), ("force_unlock_workspace", "runs"),
    ("modify_org_roles", "users_roles"), ("deactivate_user", "users_roles"),
    ("create_ai_key", "ai"), ("store_llm_credential", "ai"), ("mcp_tool_call", "ai"), ("update_mcp_setting", "ai"),
    ("create_workspace", "configuration"), ("update_sso_config", "configuration"),
    ("create_schedule", "configuration"), ("configure_alerts", "configuration"),
])
def test_every_action_has_the_expected_category(action, category):
    assert category_of(action) == category


def test_every_catalog_event_gets_a_readable_name():
    from app import audit_events
    for name in audit_events.EVENTS:
        label = al.action_label(name)
        assert label and label[0].isupper() and "_" not in label, name


# --- LogQL --------------------------------------------------------------------

def test_org_admin_query_has_no_project_restriction():
    q = build_selector()
    assert q == '{app="qubiva", log_type="audit"}'


def test_project_admin_sees_only_their_projects_and_no_org_events():
    q = build_selector(projects=["alpha", "be.ta"], include_org=False)
    assert 'project=~"alpha|be\\\\.ta"' in q and "_org" not in q


def test_no_visible_projects_means_nothing_at_all():
    assert build_selector(projects=[], include_org=False) is None


def test_asking_for_a_project_outside_the_scope_returns_nothing():
    assert build_selector(projects=["alpha"], include_org=False, project="other") is None
    assert 'project="alpha"' in build_selector(projects=["alpha"], include_org=False, project="alpha")


def test_configuration_category_excludes_all_other_categories():
    q = build_selector(category="configuration")
    assert 'action!~"' in q and "login" in q and "create_api_token" in q and "create_workspace" not in q


def test_user_and_text_filters_are_quoted_safely():
    q = build_selector(user='a"b@x.io', text='x" | drop')
    assert '|= "\\"user\\": \\"a\\\\\\"b@x.io\\""' in q
    assert q.count('|~ "(?i)') == 1 and '\\"' in q.split("|~", 1)[1]


def test_each_category_filters_on_exactly_its_catalog_events():
    from app import audit_events
    for c in audit_events.Category:
        if c.key == "configuration":
            continue
        pattern = re.search(r'action=~"([^"]*)"', build_selector(category=c.key)).group(1)
        matched = {n for n in audit_events.EVENTS if re.fullmatch(pattern.replace("\\\\", "\\"), n)}
        assert matched == set(audit_events.names_in(c.key)), c.key


# --- searching ----------------------------------------------------------------

class FakeLoki:
    """query_range (backward, start inclusive, end exclusive or inclusive) and push."""
    def __init__(self, entries, inclusive_end=False, push_status=204):
        self.entries = sorted(entries, reverse=True)  # [(ts, event)]
        self.inclusive_end = inclusive_end
        self.push_status = push_status
        self.queries, self.pushed = [], []

    async def get(self, url, params):
        start, end, limit = int(params["start"]), int(params["end"]), int(params["limit"])
        assert end - start <= 93 * DAY, "Loki refuses queries longer than 93 days"
        assert limit <= 5000, "Loki refuses more than 5000 entries per query"
        self.queries.append((start, end))
        rows = [(ts, e) for ts, e in self.entries
                if start <= ts and (ts <= end if self.inclusive_end else ts < end)][:limit]
        return _Resp(200, {"data": {"result": [{"stream": {}, "values": [[str(t), json.dumps(e)] for t, e in rows]}]}})

    async def post(self, url, json=None, headers=None, timeout=None):
        status = self.push_status(json) if callable(self.push_status) else self.push_status
        if status in (200, 204):
            self.pushed.append(json)
        return _Resp(status, {})


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, "entry too far behind" if status == 400 else ""

    def json(self):
        return self._body


def logger_with(loki, db=None):
    a = AuditLogger(loki_url="http://loki", db_manager=db)
    a._get_client = lambda: loki
    return a


def ev(i):
    return {"action": "update_workspace", "user": f"u{i}", "target_type": "workspace", "target_id": f"w{i}",
            "project_name": "p", "timestamp": f"t{i}"}


NOW = 2_000_000_000 * 10**9


async def test_search_walks_back_window_by_window_to_find_old_events():
    loki = FakeLoki([(NOW - 200 * DAY, ev(1)), (NOW - 5 * DAY, ev(2))])
    events, nxt = await logger_with(loki).search("{q}", NOW - 365 * DAY, NOW, 100)
    assert [e["user"] for e in events] == ["u2", "u1"]
    assert nxt is None
    assert len(loki.queries) == 5  # 365 days in windows of at most 90


async def test_a_large_export_page_stays_within_lokis_entry_limit():
    entries = [(NOW - i * 10**6, ev(i)) for i in range(6000)]
    events, nxt = await logger_with(FakeLoki(entries)).search("{q}", NOW - DAY, NOW + 1, 6000)
    assert len(events) == 6000 and nxt is None


@pytest.mark.parametrize("inclusive", [False, True])
async def test_load_more_pages_never_repeat_or_skip(inclusive):
    entries = [(NOW - i * 10**9, ev(i)) for i in range(250)]
    a = logger_with(FakeLoki(entries, inclusive_end=inclusive))
    seen, before = [], NOW + 1
    while before:
        page, before = await a.search("{q}", NOW - 30 * DAY, int(before), 100)
        seen += [e["user"] for e in page]
    assert seen == [f"u{i}" for i in range(250)]


async def test_present_adds_readable_names():
    e = present({"action": "approve_run", "user": "a", "details": {"run_id": "r"}}, "5")
    assert e["action_label"] == "Approved run" and e["category"] == "runs" and e["ts"] == "5"


# --- the retry store ----------------------------------------------------------

class FakeCollection:
    def __init__(self):
        self.docs = []

    async def find_one_and_delete(self, query, sort=None):
        if not self.docs:
            return None
        self.docs.sort(key=lambda d: d["ts_ns"])
        return self.docs.pop(0)

    async def insert_one(self, doc):
        self.docs.append(dict(doc))

    async def count_documents(self, query):
        return len(self.docs)


class FakeDb:
    def __init__(self):
        self.db = {al.OUTBOX: FakeCollection()}

    async def insert_document(self, name, doc):
        await self.db[name].insert_one(doc)


async def test_events_loki_refuses_are_kept_and_delivered_later_in_order():
    db = FakeDb()
    loki = FakeLoki([], push_status=503)
    a = logger_with(loki, db)
    await a.log_event("login", "a@x.io", "user", "a@x.io")
    await a.log_event("logout", "a@x.io", "user", "a@x.io")
    assert await a.pending_count() == 2 and loki.pushed == []

    assert await a.flush_outbox() == 0  # still down: nothing lost
    assert await a.pending_count() == 2

    loki.push_status = 204
    assert await a.flush_outbox() == 2
    assert await a.pending_count() == 0
    actions = [json.loads(p["streams"][0]["values"][0][1])["action"] for p in loki.pushed]
    assert actions == ["login", "logout"]


async def test_an_unreachable_loki_does_not_break_the_request():
    db = FakeDb()

    class Down:
        async def post(self, *a, **k):
            raise ConnectionError("no route to host")
    a = logger_with(Down(), db)
    await a.log_event("login", "a@x.io", "user", "a@x.io")  # must not raise
    assert await a.pending_count() == 1


async def test_too_old_for_loki_is_delivered_with_the_current_time_keeping_its_real_time():
    import time
    db = FakeDb()
    original = time.time_ns() - 3 * 3600 * 10**9
    await db.insert_document(al.OUTBOX, {"labels": {"app": "qubiva"}, "ts_ns": original,
                                         "line": json.dumps({"action": "login", "timestamp": "real"})})
    calls = []

    def status(body):
        calls.append(int(body["streams"][0]["values"][0][0]))
        return 400 if len(calls) == 1 else 204
    loki = FakeLoki([], push_status=status)
    assert await logger_with(loki, db).flush_outbox() == 1
    assert calls[0] == original and calls[1] > original
    assert json.loads(loki.pushed[0]["streams"][0]["values"][0][1])["timestamp"] == "real"


# --- who sees what --------------------------------------------------------------

PROJECTS = [
    {"project_name": "alpha", "members": [{"username": "pa@x.io", "roles": ["project_admin"]},
                                          {"username": "ed@x.io", "roles": ["project_editor"]}]},
    {"project_name": "beta", "members": [{"username": "ed@x.io", "roles": ["project_admin"]}]},
]


ROLES = json.loads((__import__("pathlib").Path(__file__).resolve().parents[1]
                     / "app_config.default.json").read_text(encoding="utf-8"))["roles_and_permissions"]


@pytest.fixture
def scope_env():
    from app.routes import audit as audit_routes
    with patch.object(audit_routes.db_manager, "find_documents_with_projection", AsyncMock(return_value=PROJECTS)), \
            patch.object(audit_routes.rbac, "_get_permissions", lambda: ROLES):
        yield audit_routes


@pytest.mark.parametrize("user,expected", [
    ({"username": "root@x.io", "org_roles": ["org_admin"]}, (None, True)),
    ({"username": "pa@x.io", "org_roles": []}, (["alpha"], False)),
    ({"username": "ed@x.io", "org_roles": []}, (["beta"], False)),        # editor in alpha, admin in beta
    ({"username": "nobody@x.io", "org_roles": []}, ([], False)),
    ({"username": "oe@x.io", "org_roles": ["org_editor"]}, (None, False)),  # project_* on every project
    ({"username": "ov@x.io", "org_roles": ["org_viewer"]}, ([], False)),
])
async def test_visible_scope(scope_env, user, expected):
    assert await scope_env.visible_scope(user) == expected


@pytest.mark.parametrize("roles,allowed", [
    (["project_admin"], True), (["project_editor"], False), (["project_viewer"], False)])
def test_the_ai_audit_tool_follows_the_same_rule_as_the_page(roles, allowed):
    from app.rbac import RBAC
    from app.tools import REGISTRY
    spec = REGISTRY["get_audit_log"]
    assert spec.permission == ["project_audit_view"]
    rbac = RBAC(None)
    rbac._get_permissions = lambda: ROLES
    assert rbac.check_permissions(spec.permission, roles, [])[0] is allowed


async def _client(user, search_result=([], None)):
    from app.routes import audit as audit_routes
    from app.auth_helpers import authenticate_http_user
    app = FastAPI()
    app.include_router(audit_routes.router)
    app.dependency_overrides[authenticate_http_user] = lambda: user
    search = AsyncMock(return_value=search_result)
    return app, search


async def test_events_api_scopes_the_query_to_the_users_projects(scope_env):
    app, search = await _client({"username": "pa@x.io", "org_roles": []})
    with patch.object(scope_env.audit_logger, "search", search):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            ok = await c.get("/api/v1/audit/events", params={"range": "30d", "category": "runs"})
            other = await c.get("/api/v1/audit/events", params={"project": "beta"})
    assert ok.status_code == 200
    query = search.await_args.args[0]
    assert 'project=~"alpha"' in query and "_org" not in query and 'action=~"' in query
    assert other.json() == {"events": [], "next_before": None}
    assert search.await_count == 1  # beta was never queried


async def test_export_is_csv_and_neutralises_formula_cells(scope_env):
    row = present({"action": "login", "user": "=HYPERLINK(1)", "timestamp": "t", "details": {"ip": "1.2.3.4"}}, "9")
    app, search = await _client({"username": "root@x.io", "org_roles": ["org_admin"]}, ([row], None))
    with patch.object(scope_env.audit_logger, "search", search):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.get("/api/v1/audit/export", params={"range": "24h"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    lines = r.text.strip().splitlines()
    assert lines[0].startswith("time,severity,outcome,user,ip,action")
    assert "'=HYPERLINK(1)" in lines[1] and "Signed in" in lines[1]


async def test_bad_custom_range_is_a_400(scope_env):
    app, search = await _client({"username": "root@x.io", "org_roles": ["org_admin"]})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/api/v1/audit/events", params={"range": "custom", "start": "2026-02-01T00:00:00Z",
                                                        "end": "2026-01-01T00:00:00Z"})
    assert r.status_code == 400


# --- events written by routes -----------------------------------------------------

async def _login(found_user):
    from app.routes import auth_routes
    from app.auditing import AuditSafetyNet
    app = FastAPI()
    app.include_router(auth_routes.router)
    app.add_middleware(AuditSafetyNet)  # records the caller's address for every event
    log = AsyncMock()
    with patch.object(auth_routes.authenticator, "authenticate_user", AsyncMock(return_value=found_user)), \
            patch("app.deps.audit_logger.log_event", log):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            r = await c.post("/api/v1/web-login", json={"username": "a@x.io", "password": "pw"},
                             headers={"X-Forwarded-For": "203.0.113.7, 10.0.0.1"})
    return r, log


async def test_successful_sign_in_is_audited_with_the_address():
    r, log = await _login({"username": "a@x.io"})
    assert r.status_code == 200
    args, kwargs = log.await_args
    assert args[0] == "login" and args[1] == "a@x.io"
    assert kwargs["details"] == {"method": "password"}
    assert kwargs["ip"] == "203.0.113.7"  # the first X-Forwarded-For hop


async def test_failed_sign_in_is_audited_and_never_records_the_password():
    r, log = await _login(None)
    assert r.status_code == 401
    args, kwargs = log.await_args
    assert args[0] == "login_failed" and "pw" not in json.dumps(kwargs)


async def test_run_start_is_audited_once_and_tool_runs_are_left_to_their_tool():
    from app import decorators
    from starlette.requests import Request

    calls = []

    @decorators.track_request("terraform_run", additional_details_func=lambda i: {
        "project_name": "p", "workspace_name": "w", "phases": ["plan"]})
    async def endpoint(**kwargs):
        return None

    class Tracker:
        async def create_request(self, **kw):
            return True, "run-1"

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    from fastapi import BackgroundTasks
    with patch.object(decorators, "_audit_run_start", AsyncMock(side_effect=lambda *a: calls.append(a))):
        for tool in (False, True):
            scope = {"type": "http", "method": "POST", "path": "/x", "query_string": b"", "headers": []}
            if tool:
                scope["qubiva_tool_run"] = True
            await endpoint(request=Request(scope, receive), user={"username": "u"}, tracker=Tracker(),
                           background_tasks=BackgroundTasks())
    assert len(calls) == 1 and calls[0][0] == "terraform_run" and calls[0][3] == "run-1"


async def test_a_header_cannot_hide_a_run_from_the_audit_log():
    from app import decorators
    from starlette.requests import Request
    from fastapi import BackgroundTasks

    @decorators.track_request("discovery_run")
    async def endpoint(**kwargs):
        return None

    class Tracker:
        async def create_request(self, **kw):
            return True, "run-2"

    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}
    scope = {"type": "http", "method": "POST", "path": "/x", "query_string": b"",
             "headers": [(b"qubiva_tool_run", b"1"), (b"x-qubiva-tool-run", b"1")]}
    audit = AsyncMock()
    with patch.object(decorators, "_audit_run_start", audit):
        await endpoint(request=Request(scope, receive), user={"username": "u"}, tracker=Tracker(),
                       background_tasks=BackgroundTasks())
    assert audit.await_count == 1


async def test_run_start_event_content():
    from app import decorators
    log = AsyncMock()
    with patch("app.deps.audit_logger.log_event", log):
        await decorators._audit_run_start(
            "query_run", {"username": "u"},
            {"project_name": "p", "cloud_account": "123", "cloud_platform": "aws", "run_type": "benchmark",
             "benchmark_id": "cis_v300", "is_scheduled_run": True, "schedule_id": "s1"}, "r9")
    args, kwargs = log.await_args
    assert args[:4] == ("start_run", "u", "cloud_account", "123") and kwargs["project_name"] == "p"
    assert kwargs["details"] == {"run_id": "r9", "run_type": "Benchmark", "started_via": "Schedule",
                                 "cloud_platform": "aws", "benchmark": "cis_v300", "schedule_id": "s1"}


@pytest.mark.parametrize("phases,label", [
    (["validate", "plan"], "Plan only"), (["plan", "apply"], "Plan and apply"),
    (["refresh"], "Refresh state"), (["plan", "destroy"], "Destroy")])
def test_run_types_use_the_names_the_workspace_page_uses(phases, label):
    assert al.run_type_label("terraform_run", phases) == label


@pytest.mark.parametrize("stored", [
    {"action": "start_plan", "details": {"run_id": "r", "source": "mcp:Some App"}},
    {"action": "start_run", "details": {"run_id": "r", "kind": "terraform", "phases": ["validate", "plan"],
                                        "source": "mcp:Some App"}},
    {"action": "start_run", "details": {"run_id": "r", "run_type": "Plan only", "started_via": "MCP (Some App)",
                                        "phases": ["validate", "plan"]}},
])
def test_every_way_a_plan_start_was_ever_written_reads_the_same(stored):
    e = present({"user": "u", "target_type": "workspace", "target_id": "w", **stored}, "1")
    assert e["action"] == "start_run" and e["action_label"] == "Started run"
    assert e["details"]["run_type"] == "Plan only" and e["details"]["started_via"] == "MCP (Some App)"
    assert "kind" not in e["details"] and "source" not in e["details"]


@pytest.mark.parametrize("request_type,phases,cloud,title", [
    ("terraform_run", ["validate", "plan"], "", "IaC run · Plan only"),
    ("terraform_run", ["plan", "apply"], "", "IaC run · Plan and apply"),
    ("terraform_run", ["refresh", "apply"], "", "IaC run · Plan and apply"),
    ("terraform_run", ["destroy"], "", "IaC run · Destroy"),
    ("query_run", None, "benchmark", "Benchmark run"),
    ("query_run", None, "query", "Query run"),
    ("discovery_run", None, "", "Discovery run"),
])
def test_one_place_names_every_run(request_type, phases, cloud, title):
    from app.run_types import run_title, run_type_name
    assert run_title(run_type_name(request_type, phases, cloud)) == title


@pytest.mark.parametrize("phases", [
    ["plan"], ["validate", "plan"], ["plan", "apply"], ["refresh"], ["refresh", "apply"], ["destroy"],
    ["validate", "destroy"], ["init", "plan"], []])
def test_get_plan_reports_the_same_run_types_as_before(phases):
    old = ("destroy" if "destroy" in phases else "refresh" if "refresh" in phases and "apply" not in phases
           else "plan and apply" if "apply" in phases else "plan only")
    old = {"refresh": "refresh state"}.get(old, old)  # the one change: now named as on the workspace page
    from app.run_types import run_type_name
    assert run_type_name("terraform_run", phases).lower() == old


def test_events_about_a_run_get_a_title_and_others_do_not():
    assert present({"action": "approve_run", "details": {"run_type": "Destroy"}}, "1")["run_title"] == \
        "IaC run · Destroy"
    assert present({"action": "create_workspace"}, "1")["run_title"] == ""


@pytest.mark.parametrize("action,details,severity", [
    ("login_failed", {}, "warning"),                     # a refusal
    ("force_unlock_workspace", {}, "warning"),           # forced
    ("delete_workspace", {}, "warning"),                 # removed
    ("revoke_api_token", {}, "warning"),
    ("deactivate_user", {}, "warning"),
    ("approve_run", {"run_type": "Destroy"}, "warning"),  # destroy runs (a When on the route)
    ("approve_run", {"run_type": "Plan and apply"}, "info"),
    ("modify_org_roles", {"new_roles": ["org_admin"]}, "warning"),  # granting admin
    ("modify_org_roles", {"new_roles": ["org_viewer"]}, "info"),
    ("create_workspace", {}, "info"),
])
def test_declared_severities(action, details, severity):
    from app import audit_events
    assert audit_events.get(action).severity_for(details).value == severity


def test_the_page_shows_the_stored_severity_and_outcome():
    e = present({"action": "start_run", "severity": "warning", "outcome": "denied"}, "1")
    assert (e["severity"], e["outcome"], e["action_label"]) == ("warning", "denied", "Start run")
    old = present({"action": "delete_workspace"}, "1")  # stored before v0.7: no severity or outcome
    assert (old["severity"], old["outcome"], old["action_label"]) == ("info", "success", "Deleted workspace")


def test_every_category_has_an_icon_and_colour():
    from app import audit_events
    for c in audit_events.Category:
        assert c.icon.startswith("fa-") and c.colour


def test_started_via_labels():
    assert al.started_via_label("user") == "Qubiva"
    assert al.started_via_label("cloud_analyst") == "Cloud Analyst"
    assert al.started_via_label("mcp:mcp") == "MCP"
    old = present({"action": "start_benchmark", "details": {"source": "cloud_analyst"}}, "1")
    assert old["details"]["run_type"] == "Benchmark" and old["details"]["started_via"] == "Cloud Analyst"


async def test_project_search_never_lists_every_project(scope_env):
    from app.routes import audit as audit_routes
    from app.auth_helpers import authenticate_http_user
    app = FastAPI()
    app.include_router(audit_routes.router)
    seen = {}

    async def lookup(collection, query, projection):
        seen["query"] = query
        return [{"project_name": "alpha"}] if "$regex" in str(query) else PROJECTS
    with patch.object(audit_routes.db_manager, "find_documents_with_projection", lookup):
        for user, q, expected in [
            ({"username": "root@x.io", "org_roles": ["org_admin"]}, "alp", ["alpha"]),
            ({"username": "pa@x.io", "org_roles": []}, "ALP", ["alpha"]),
            ({"username": "pa@x.io", "org_roles": []}, "beta", []),       # not theirs
            ({"username": "root@x.io", "org_roles": ["org_admin"]}, "", []),  # nothing typed yet
        ]:
            app.dependency_overrides[authenticate_http_user] = lambda u=user: u
            async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
                r = await c.get("/api/v1/audit/projects", params={"q": q})
            assert r.json()["projects"] == expected, (user, q)
