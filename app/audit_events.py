"""
The audit log's vocabulary, and the registry of events.

There is no table of events here. Each event is declared where it is written: on a
route's @audited (app/auditing.py), or next to the shared code that writes it (run
starts in app/decorators.py, AI tool calls in app/tools/registry.py, the safety
net in app/auditing.py). Declaring an Event registers it; the Audit Log page, its
filters and its CSV are built from what is registered.

The vocabulary is fixed, and the page gets it from the API:
  Severity  info | warning | error
  Category  the areas on the page, each with its label, icon and colour
  Outcome   success | denied | failed, set by the framework
  When      a condition that raises the severity for particular details

Severity
  info     normal activity
  warning  someone was refused, or something was removed, revoked, forced or widened
  error    Qubiva failed to do what was asked
A denied attempt is always a warning and a failed one always an error; a success
has the severity its declaration gives, raised by any matching When.

Declaring the same event in two places is fine (start_run is written from several),
but the two declarations must agree; a conflict stops Qubiva from starting.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class Severity(str, Enum):
    """The only severities there are."""
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def label(self) -> str:
        return self.value.capitalize()

    @property
    def short(self) -> str:
        """The text in the log's severity column."""
        return {"info": "INFO", "warning": "WARN", "error": "ERROR"}[self.value]

    @property
    def colour(self) -> str:
        return {"info": "#8c959f", "warning": "#9a6700", "error": "#cf222e"}[self.value]


class Category(Enum):
    """The areas of the Audit Log, each with its label, icon and colour (the sidebar's
    own colour variables where one exists)."""
    SIGN_IN = ("sign_in", "Sign-in and access", "fa-sign-in-alt", "var(--icon-projects)")
    TOKENS = ("tokens", "Tokens", "fa-id-badge", "var(--icon-project-tokens)")
    RUNS = ("runs", "Runs", "fa-play-circle", "var(--icon-workspace)")
    USERS_ROLES = ("users_roles", "Users and roles", "fa-user-friends", "var(--icon-users)")
    AI = ("ai", "AI and MCP", "fa-robot", "var(--icon-ai-governance)")
    CONFIGURATION = ("configuration", "Configuration", "fa-cog", "var(--icon-settings)")
    OTHER = ("other", "Other changes", "fa-question-circle", "#6c757d")

    @property
    def key(self) -> str:
        return self.value[0]

    @property
    def label(self) -> str:
        return self.value[1]

    @property
    def icon(self) -> str:
        return self.value[2]

    @property
    def colour(self) -> str:
        return self.value[3]

    @classmethod
    def from_key(cls, key: str) -> "Category":
        return next((c for c in cls if c.key == key), cls.OTHER)


class Outcome(str, Enum):
    """How the attempt ended; set by the framework, not by routes."""
    SUCCESS = "success"
    DENIED = "denied"
    FAILED = "failed"


SEVERITIES = tuple(s.value for s in Severity)
OUTCOMES = tuple(o.value for o in Outcome)


@dataclass(frozen=True)
class When:
    """Raise a severity when one of the event's details matches, e.g.
    When("run_type", Severity.WARNING, equals="Destroy").
    equals: the detail has this value; contains: the detail (a list or text) includes it."""
    detail: str
    severity: Severity
    equals: object = None
    contains: object = None

    def __post_init__(self):
        if not isinstance(self.severity, Severity):
            raise TypeError(f"When({self.detail!r}) needs a Severity, not {self.severity!r}")

    def matches(self, details: dict) -> bool:
        value = (details or {}).get(self.detail)
        if self.equals is not None:
            return value == self.equals
        if self.contains is not None:
            return value is not None and self.contains in value
        return False


# Conditions routes and shared code reuse
DESTROY = When("run_type", Severity.WARNING, equals="Destroy")
GRANTS_ORG_ADMIN = When("new_roles", Severity.WARNING, contains="org_admin")
GRANTS_PROJECT_ADMIN = When("roles", Severity.WARNING, contains="project_admin")
MAKES_PROJECT_ADMIN = When("to", Severity.WARNING, contains="project_admin")


def resolve_severity(base: Severity, when=(), details: Optional[dict] = None) -> Severity:
    """The declared severity, raised by the first matching When."""
    for rule in when or ():
        if rule.matches(details or {}):
            return rule.severity
    return base


def severity_for(declared: Severity, when=(), details: Optional[dict] = None,
                 outcome: Outcome = Outcome.SUCCESS) -> Severity:
    """The one rule: denied is a warning, failed is an error, otherwise the declared
    severity raised by the first matching When."""
    if outcome == Outcome.DENIED:
        return Severity.WARNING
    if outcome == Outcome.FAILED:
        return Severity.ERROR
    return resolve_severity(declared, when, details)


@dataclass(frozen=True)
class Event:
    """One kind of audit event, declared where it is written.

    name         event name stored with each entry ("delete_workspace")
    category     a Category
    severity     a Severity (for a successful attempt)
    target_type  what it is about ("workspace"); "" when it varies per entry
    org_level    True: never filed under a project (sign-ins, org settings)
    label        only when the generic name is wrong ("delete_workspace" reads
                 "Deleted workspace" without one)
    when         When conditions that raise the severity
    legacy       a name found in stored history but no longer written
    """
    name: str
    category: Category
    severity: Severity
    target_type: str = ""
    org_level: bool = False
    label: Optional[str] = None
    when: Tuple[When, ...] = field(default_factory=tuple)
    legacy: bool = False

    def __post_init__(self):
        if not isinstance(self.category, Category):
            raise TypeError(f"Event {self.name!r}: category must be a Category, not {self.category!r}")
        if not isinstance(self.severity, Severity):
            raise TypeError(f"Event {self.name!r}: severity must be a Severity, not {self.severity!r}")
        if not all(isinstance(w, When) for w in self.when):
            raise TypeError(f"Event {self.name!r}: when takes When conditions")
        object.__setattr__(self, "when", tuple(self.when))
        register(self)

    def severity_for(self, details: Optional[dict] = None, outcome: Outcome = Outcome.SUCCESS) -> Severity:
        return severity_for(self.severity, self.when, details, outcome)

    async def write(self, user: str, target_id: str = "", project_name: str = "", details: Optional[dict] = None,
                    target_type: str = "", outcome: Outcome = Outcome.SUCCESS, audit_logger=None):
        """Record one entry of this event (for shared code; routes use @audited).
        audit_logger: the one to use when the caller has its own (e.g. an AI tool context)."""
        if audit_logger is None:
            from app.deps import audit_logger
        from app.auditing import current_ip
        await audit_logger.log_event(
            self.name, user or "unknown", target_type or self.target_type, str(target_id or ""),
            project_name="" if self.org_level else (project_name or ""), details=details or None,
            severity=self.severity_for(details), outcome=outcome, ip=current_ip())


# ---- the registry, filled as declarations are imported ------------------------------

EVENTS: Dict[str, Event] = {}


def register(event: Event):
    known = EVENTS.get(event.name)
    if known is None:
        EVENTS[event.name] = event
        return
    same = (known.category, known.severity, known.target_type, known.org_level, known.label, known.when) == \
           (event.category, event.severity, event.target_type, event.org_level, event.label, event.when)
    if not same:
        raise ValueError(f"Audit event {event.name!r} is declared twice, differently:\n  {known}\n  {event}")


def get(name: str) -> Optional[Event]:
    return EVENTS.get(name)


def names_in(category_key: str) -> List[str]:
    return sorted(e.name for e in EVENTS.values() if e.category.key == category_key)


def category(key: str) -> Category:
    return Category.from_key(key)


# ---- names in stored history that nothing writes any more ---------------------------
# Kept so older entries still read correctly and fall in the right category.
Event("start_plan", Category.RUNS, Severity.INFO, "workspace", legacy=True)           # now start_run
Event("start_benchmark", Category.RUNS, Severity.INFO, "cloud_account", legacy=True)  # now start_run
Event("update_project", Category.CONFIGURATION, Severity.INFO, "project", legacy=True)  # now one event per change
Event("mcp_tool_call", Category.AI, Severity.INFO, "mcp_tool", label="MCP tool call", legacy=True)  # now ai_tool_call
