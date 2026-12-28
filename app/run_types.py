"""
Run types, in one place.

Every job Qubiva executes is a run. Its kind comes from the run record's
request_type, and its type from:

- IaC runs (request_type "terraform_run"): the phases, as in Terraform Cloud and
  as the workspace page shows them (static/custom/js/utils/url-helpers.js,
  Qubiva.tfRunType): destroy > apply > refresh > plan only.
- Cloud account runs (request_type "query_run"): the stored run_type,
  "benchmark" or "query".
- Discovery runs (request_type "discovery_run").
"""

from typing import Iterable, Optional

IAC = "terraform_run"

# key -> name shown to people
NAMES = {
    "plan": "Plan only",
    "apply": "Plan and apply",
    "refresh": "Refresh state",
    "destroy": "Destroy",
    "benchmark": "Benchmark",
    "query": "Query",
    "discovery": "Discovery",
}
IAC_KEYS = ("plan", "apply", "refresh", "destroy")


def iac_key(phases: Optional[Iterable[str]]) -> str:
    steps = [str(p).lower() for p in (phases or [])]
    if "destroy" in steps:
        return "destroy"
    if "apply" in steps:
        return "apply"
    if "refresh" in steps:
        return "refresh"
    return "plan"


def run_type_key(request_type: str, phases=None, cloud_run_type: str = "") -> str:
    """'plan' | 'apply' | 'refresh' | 'destroy' | 'benchmark' | 'query' | 'discovery'."""
    if request_type == IAC:
        return iac_key(phases)
    if request_type == "discovery_run":
        return "discovery"
    return "benchmark" if (cloud_run_type or "").lower() == "benchmark" else "query"


def run_type_name(request_type: str, phases=None, cloud_run_type: str = "") -> str:
    """'Plan only', 'Plan and apply', 'Refresh state', 'Destroy', 'Benchmark', 'Query', 'Discovery'."""
    return NAMES[run_type_key(request_type, phases, cloud_run_type)]


def run_title(run_type: str) -> str:
    """How a run is named in lists: 'IaC run · Plan only', 'Benchmark run'."""
    if not run_type:
        return "Run"
    if run_type in (NAMES[k] for k in IAC_KEYS):
        return f"IaC run · {run_type}"
    return f"{run_type} run"
