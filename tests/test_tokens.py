"""API tokens: typed, revocable at once, optionally read-only; reset links can't sign in."""
import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.auth_helpers import _signed_in
from app.user_authentication import UserAuthentication, _token_hash


class FakeKms:
    """Tokens are just their claims here (signature checks are KMSManager's job)."""
    def __init__(self):
        self.issued = {}

    def create_jwt(self, subject, expiry_hours=1, additional_claims=None):
        token = f"tok-{len(self.issued)}"
        self.issued[token] = {"sub": subject, **(additional_claims or {})}
        return token

    def verify_jwt(self, token):
        if token not in self.issued:
            raise ValueError("bad token")
        return dict(self.issued[token])


class FakeDb:
    def __init__(self):
        self.users = {"ann": {"username": "ann", "org_roles": [], "api_tokens": []}}

    async def find_document(self, coll, query):
        return self.users.get(query.get("username"))

    async def update_document(self, coll, query, data):
        self.users[query["username"]].update(data)
        return 1


@pytest.fixture
def auth():
    return UserAuthentication(FakeDb(), FakeKms())


async def test_new_api_tokens_are_typed_and_revoking_takes_effect_at_once(auth):
    ok, token = await auth.create_api_token("ann", 24, "ci")
    assert ok and auth.kms_manager.issued[token]["token_type"] == "api"
    assert (await auth.authenticate_token(token))[0]["username"] == "ann"
    assert (await auth.revoke_api_token("ann", "ci"))[0]
    assert await auth.authenticate_token(token) == (None, None)


async def test_older_untyped_api_tokens_are_revocable_too(auth):
    legacy = auth.kms_manager.create_jwt("ann")  # issued before tokens were typed
    auth.db_manager.users["ann"]["api_tokens"].append({"token": legacy, "token_name": "old", "expiry_hours": 24})
    assert (await auth.authenticate_token(legacy))[0] is not None
    await auth.revoke_api_token("ann", "old")
    assert auth.db_manager.users["ann"]["revoked_token_hashes"] == [_token_hash(legacy)]
    assert await auth.authenticate_token(legacy) == (None, None)


async def test_sessions_still_sign_in(auth):
    session = auth.create_access_token("ann")
    assert auth.kms_manager.issued[session]["token_type"] == "session"
    assert (await auth.authenticate_token(session))[0]["username"] == "ann"


@pytest.mark.parametrize("token_type", ["password_reset", "webhook", "project_token", "something_new"])
async def test_other_token_types_cannot_sign_in(auth, token_type):
    token = auth.kms_manager.create_jwt("ann", additional_claims={"token_type": token_type})
    assert await auth.authenticate_token(token) == (None, None)


async def test_deactivated_users_are_refused(auth):
    ok, token = await auth.create_api_token("ann", 24, "ci")
    auth.db_manager.users["ann"]["active"] = False
    assert await auth.authenticate_token(token) == (None, None)


async def test_read_only_flag_is_stored_and_in_the_token(auth):
    ok, token = await auth.create_api_token("ann", 24, "agent", read_only=True)
    assert auth.kms_manager.issued[token]["read_only"] is True
    assert auth.db_manager.users["ann"]["api_tokens"][0]["read_only"] is True


def request(method, path="/api/v1/projects/p/workspaces/w/execute"):
    return Request({"type": "http", "method": method, "path": path, "query_string": b"", "headers": []})


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH"])
def test_read_only_tokens_are_refused_on_changes(method):
    with pytest.raises(HTTPException) as e:
        _signed_in(request(method), {"username": "ann"}, {"token_type": "api", "read_only": True})
    assert e.value.status_code == 403 and "read-only" in e.value.detail


def test_read_only_tokens_can_read_and_use_mcp():
    assert _signed_in(request("GET"), {"username": "ann"}, {"read_only": True})["read_only"] is True
    # /mcp is a POST endpoint; MCP refuses write tools for read-only tokens itself.
    assert _signed_in(request("POST", "/mcp"), {"username": "ann"}, {"read_only": True})["username"] == "ann"


async def test_only_reset_tokens_reset_passwords():
    from app.managers.user_manager import UserManager
    kms = FakeKms()
    manager = UserManager.__new__(UserManager)
    manager.kms_manager = kms
    session_like = kms.create_jwt("ann", additional_claims={"token_type": "session"})
    assert await manager.reset_password(session_like, "N3w-passw0rd!") == (False, "Invalid token")
    api_like = kms.create_jwt("ann", additional_claims={"token_type": "api", "jti": "x"})
    assert await manager.reset_password(api_like, "N3w-passw0rd!") == (False, "Invalid token")
    reset = await manager.create_password_reset_token("ann")
    assert kms.issued[reset]["token_type"] == "password_reset"
