"""Reading values out of SAML attributes (the identity provider's claims about a person).

No SAML library here: the attributes are a plain dict of claim name -> value(s), so this
works, and is tested, wherever the SAML library itself (which needs system packages) is
not installed.
"""
from typing import Dict, Optional

NAME_CLAIMS = [
    'http://schemas.microsoft.com/identity/claims/displayname',   # Entra ID
    'displayName', 'displayname', 'name', 'urn:oid:2.16.840.1.113730.3.1.241',
]
GIVEN_CLAIMS = ['http://schemas.xmlsoap.org/ws/2005/05/identity/claims/givenname', 'givenName', 'firstName',
                'first_name', 'urn:oid:2.5.4.42']
SURNAME_CLAIMS = ['http://schemas.xmlsoap.org/ws/2005/05/identity/claims/surname', 'surname', 'sn', 'lastName',
                  'last_name', 'urn:oid:2.5.4.4']


def first_value(attributes: Dict, attribute_name: str, default: str = None) -> Optional[str]:
    """One attribute's value (the first, when the provider sends a list)."""
    if not attribute_name or not attributes:
        return default
    value = attributes.get(attribute_name, [])
    if isinstance(value, list) and len(value) > 0:
        return value[0]
    if isinstance(value, str):
        return value
    return default


def display_name(attributes: Dict, sso_config: Dict) -> str:
    """The person's name, if the identity provider sends one: a mapped attribute
    (attribute_mapping.name), a display name, or given name and surname. Never the email."""
    from app.managers.user_manager import clean_display_name
    custom = ((sso_config or {}).get('attribute_mapping') or {}).get('name')
    for claim in ([custom] if custom else []) + NAME_CLAIMS:
        value = clean_display_name(first_value(attributes, claim))
        if value and '@' not in value:
            return value
    given = next((v for v in (first_value(attributes, c) for c in GIVEN_CLAIMS) if v), '')
    surname = next((v for v in (first_value(attributes, c) for c in SURNAME_CLAIMS) if v), '')
    return clean_display_name(f"{given} {surname}")
