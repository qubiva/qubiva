"""
Secrets never leave the server.

Cloud credentials, secret variables and repository tokens are stored encrypted and
decrypted only where Qubiva uses them (runners, discovery, cloud sign-in). Anything
sent to a browser, an API client or an AI tool goes through redact() first: each
secret is replaced by "" and the record says which secrets are set, so a form can
show "Saved" and keep the stored value when the field is left empty
(keep_existing_secrets).

tests/test_no_secrets_in_responses.py calls every GET endpoint with known canary
secrets stored and fails if one comes back.
"""

from typing import Any, Dict, Optional

# Fields of auth_secrets that hold secrets (stored encrypted). Type names, ARNs, the
# Azure client and tenant IDs are not secret and stay.
SECRET_AUTH_FIELDS = ("certificate", "key", "access_key_id", "secret_access_key", "azure_client_secret",
                      "google_application_credentials")
TOKEN_FIELDS = ("token", "webhook_token", "private_key", "client_secret", "webhook_secret")


def redact(value: Any) -> Any:
    """A copy of value (a record, a list of records, or a response) without secrets."""
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, tuple):
        return tuple(redact(v) for v in value)
    if not isinstance(value, dict):
        return value
    out: Dict[str, Any] = {}
    for k, v in value.items():
        if k == "auth_secrets" and isinstance(v, dict):
            out[k] = {f: ("" if f in SECRET_AUTH_FIELDS else redact(x)) for f, x in v.items()}
            out["auth_secrets_set"] = sorted(f for f in SECRET_AUTH_FIELDS if v.get(f))
        elif k == "secrets" and isinstance(v, dict):
            out[k] = {name: "" for name in v}
            out["secrets_set"] = sorted(name for name, x in v.items() if x)
        elif k in TOKEN_FIELDS and isinstance(v, str):
            out[k] = ""
            out[f"{k}_set"] = bool(v)
        else:
            out[k] = redact(v)
    return out


def keep_existing_secrets(incoming: Optional[dict], existing: Optional[dict], fields=None) -> Optional[dict]:
    """For an edit: a secret left empty keeps its stored (decrypted) value.

    incoming/existing are an auth_secrets dict (fields = SECRET_AUTH_FIELDS, only when
    the auth type is unchanged) or a secrets dict (every name; a name removed from
    incoming is removed)."""
    if incoming is None or not isinstance(existing, dict):
        return incoming
    merged = dict(incoming)
    if fields is None:  # secret variables
        for name, value in incoming.items():
            if (value is None or value == "") and existing.get(name):
                merged[name] = existing[name]
        return merged
    if incoming.get("type") and existing.get("type") and incoming.get("type") != existing.get("type"):
        return merged  # a different kind of credential: nothing to keep
    for f in fields:
        if f in existing and (merged.get(f) is None or merged.get(f) == ""):
            merged[f] = existing[f]
    return merged
