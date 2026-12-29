"""Display names: cleaned when typed or sent by the identity provider, never the email."""
from app.managers.user_manager import clean_display_name
from app.sso_manager import SSOManager


def test_clean_display_name():
    assert clean_display_name("  Vijay   Kumar ") == "Vijay Kumar"
    assert clean_display_name("Vi\x00jay\n") == "Vijay"
    assert clean_display_name(None) == ""
    assert len(clean_display_name("x" * 300)) == 100


def _name(attributes, config=None):
    manager = SSOManager.__new__(SSOManager)
    return manager._extract_name_from_saml(attributes, config or {})


def test_name_from_the_identity_provider():
    assert _name({"http://schemas.microsoft.com/identity/claims/displayname": ["Vijay Kumar"]}) == "Vijay Kumar"
    assert _name({"givenName": ["Vijay"], "sn": ["Kumar"]}) == "Vijay Kumar"
    assert _name({"fullName": ["Mapped Name"]}, {"attribute_mapping": {"name": "fullName"}}) == "Mapped Name"
    assert _name({"name": ["vijay@example.com"]}) == ""          # an email is not a name
    assert _name({}) == ""
