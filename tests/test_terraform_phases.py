"""Run request phases: the run type rules (as in Terraform Cloud) enforced by the API."""
import pytest
from pydantic import ValidationError

from app.models import Models


def phases(value):
    return Models.TerraformExecutePayload(phases=value).phases


@pytest.mark.parametrize("given, expected", [
    (["validate", "plan", "apply"], ["validate", "plan", "apply"]),
    (["plan"], ["plan"]),
    (["validate", "refresh"], ["validate", "refresh"]),
    (["destroy"], ["destroy"]),
    (["init", "plan", "apply"], ["init", "plan", "apply"]),          # webhook runs
    (["apply", "plan", "validate"], ["validate", "plan", "apply"]),  # order is normalised
    (["Plan", " APPLY "], ["plan", "apply"]),
])
def test_valid_run_types(given, expected):
    assert phases(given) == expected


def test_refresh_with_apply_from_older_clients_drops_the_unapproved_refresh():
    assert phases(["validate", "plan", "refresh", "apply"]) == ["validate", "plan", "apply"]


@pytest.mark.parametrize("given", [
    ["plan", "apply", "destroy"],
    ["apply", "destroy"],
    ["refresh", "destroy"],
])
def test_destroy_cannot_be_combined(given):
    with pytest.raises(ValidationError, match="destroy run can't also apply or refresh"):
        phases(given)


def test_unknown_phase_is_rejected():
    with pytest.raises(ValidationError, match="Unknown phase"):
        phases(["plan", "import"])


@pytest.mark.parametrize("given", [[], [""]])
def test_empty_is_rejected(given):
    with pytest.raises(ValidationError, match="Select a run type"):
        phases(given)
