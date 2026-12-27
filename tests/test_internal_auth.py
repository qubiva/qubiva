"""Only the shared internal API key makes a request internal; headers and addresses never do.
Analyst/MCP SQL is limited to a single read query."""
import pytest
from fastapi import HTTPException
from starlette.requests import Request
from starlette.websockets import WebSocket

from app.auth_helpers import authenticate_http_user, authenticate_websocket_user, has_internal_api_key
from app.query_session import prepare_read_query

KEY = "test-internal-key-123"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_KEY", KEY)
    # Old settings that used to grant internal access; they must have no effect now.
    monkeypatch.setenv("INTERNAL_CIDR", "10.0.0.0/8")
    monkeypatch.setenv("QUBIVA_API_ENDPOINT", "http://qubiva.qubiva.svc.cluster.local")


def http_request(headers, client=("10.1.2.3", 5000), path="/api/v1/projects"):
    return Request({
        "type": "http", "method": "GET", "path": path, "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": client,
    })


def websocket(headers):
    async def receive():
        return {"type": "websocket.connect"}

    async def send(message):
        pass
    return WebSocket({
        "type": "websocket", "path": "/api/v1/projects/p/requests/stream_logs/r", "query_string": b"",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("10.1.2.3", 5000),
    }, receive, send)


def test_key_is_required_and_compared_exactly():
    assert has_internal_api_key({"X-Internal-Api-Key": KEY})
    assert not has_internal_api_key({"X-Internal-Api-Key": KEY + "x"})
    assert not has_internal_api_key({"X-Internal-Api-Key": ""})
    assert not has_internal_api_key({})


def test_no_key_configured_means_nobody_is_internal(monkeypatch):
    monkeypatch.setenv("INTERNAL_API_KEY", "")
    assert not has_internal_api_key({"X-Internal-Api-Key": ""})


async def test_internal_key_authenticates_internal_service():
    user = await authenticate_http_user(http_request({"X-Internal-Api-Key": KEY}), session_token=None)
    assert user["username"] == "internal_service"


@pytest.mark.parametrize("headers, client", [
    ({"X-Forwarded-For": "10.0.0.1"}, ("127.0.0.1", 5000)),        # spoofed header
    ({"X-Forwarded-For": "10.0.0.1, 203.0.113.9"}, ("127.0.0.1", 5000)),
    ({}, ("10.1.2.3", 5000)),                                       # request from the pod network
])
async def test_addresses_and_forwarded_headers_never_grant_internal_access(headers, client):
    with pytest.raises(HTTPException) as e:
        await authenticate_http_user(http_request(headers, client), session_token=None)
    assert e.value.status_code in (303, 401)


async def test_websocket_host_header_no_longer_skips_login():
    ws = websocket({"Host": "qubiva.qubiva.svc.cluster.local"})
    try:
        result = await authenticate_websocket_user(ws)
    except Exception:
        result = None  # rejected (no session cookie) — that's the point
    assert not (isinstance(result, dict) and result.get("username") == "internal_service")


async def test_websocket_with_internal_key_is_internal():
    ws = websocket({"Host": "anything", "X-Internal-Api-Key": KEY})
    assert (await authenticate_websocket_user(ws))["username"] == "internal_service"


@pytest.mark.parametrize("sql", [
    "SELECT name FROM aws_s3_bucket LIMIT 10",
    "  select 1  ",
    "WITH b AS (SELECT * FROM aws_s3_bucket) SELECT count(*) FROM b;",
    "-- buckets\nSELECT 1",
    "/* note */ SELECT 1",
])
def test_read_queries_are_accepted(sql):
    clean, problem = prepare_read_query(sql)
    assert problem is None and clean.lower().lstrip().startswith(("select", "with"))


@pytest.mark.parametrize("sql", [
    "", "   ", None,
    "CREATE TABLE t (x int)",
    "DROP TABLE aws_s3_bucket",
    "COPY (SELECT 1) TO PROGRAM 'id'",
    "SELECT 1; DROP TABLE t",
    "/* SELECT */ DELETE FROM t",
    "-- SELECT\nUPDATE t SET x = 1",
    "SET default_transaction_read_only = off",
    "selectx 1",
])
def test_other_statements_are_refused(sql):
    clean, problem = prepare_read_query(sql)
    assert clean is None and problem
