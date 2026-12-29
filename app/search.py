"""
Global search: projects, workspaces, cloud accounts, Git repositories, tasks, runs
(by ID) and pages, plus `>` commands that open a form.

Permissions are applied in each query (app/access.py), with the permission the
list page of that type needs, before anything is ranked, counted or cut to size;
nothing hints at records the user may not see. Only names and IDs are searched and
returned: no secrets, variables, plan text, logs, tags or repository URLs.

Query syntax: free words, plus `project:NAME`, `type:TYPE` (project, workspace,
account, repo, task, run, page) and `run:ID`. A query starting with `>` lists
commands. Ranking: exact ID or name, then prefix, then word start, then anywhere;
within a tier the current project and recently opened things come first.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from app.access import Access, project_filter
from app.pages import NavGroup, pages

TYPES = ("project", "workspace", "account", "repo", "task", "run", "page")
TYPE_ALIASES = {"projects": "project", "workspaces": "workspace", "ws": "workspace", "accounts": "account",
                "cloud_account": "account", "repos": "repo", "repository": "repo", "tasks": "task",
                "runs": "run", "pages": "page"}
PER_TYPE = 20            # candidates fetched per type
MAX_TERM = 200
_RUN_ID = re.compile(r"^[0-9a-f]{6,}(-[0-9a-f-]*)?$", re.I)
_FILTER = re.compile(r"(?:^|\s)(project|type|run):(\"[^\"]*\"|\S+)", re.I)


@dataclass(frozen=True)
class Command:
    key: str
    title: str
    needs: str            # permission, in some project
    pick: Optional[str]   # what to choose first: "project" | "workspace" | "account" | None
    path: str             # where it goes; {project}, {workspace}, {cloud_platform}, {account}
    keywords: Tuple[str, ...] = ()


# Commands only open a page or a form; nothing runs from search.
COMMANDS: Sequence[Command] = (
    # the names match the buttons they lead to (the workspace page's "Start run", the
    # account page's "Run Discovery"); keywords are the words people use for them
    Command("run", "Start {an_engine} run", "project_workspace_execute", "workspace",
            "/dashboard/projects/{project}/workspaces/{workspace}",
            ("plan", "apply", "destroy", "deploy", "terraform", "tofu", "opentofu", "iac", "infrastructure")),
    Command("benchmark", "Run a benchmark", "project_cloud_account_query_run", "account",
            "/dashboard/projects/{project}/cloud_accounts/{cloud_platform}/{account}",
            ("compliance", "cis", "controls", "audit", "security")),
    Command("discovery", "Run discovery", "project_cloud_account_query_run", "account",
            "/dashboard/projects/{project}/cloud_accounts/{cloud_platform}/{account}",
            ("inventory", "resources", "scan")),
    Command("alerts", "View alerts for a cloud account", "project_cloud_account_get", "account",
            "/dashboard/projects/{project}/cloud_accounts/{cloud_platform}/{account}/alerts",
            ("alarms", "incidents", "notifications")),
    Command("schedules", "Scheduled runs for a cloud account", "project_cloud_account_get", "account",
            "/dashboard/projects/{project}/cloud_accounts/{cloud_platform}/{account}/scheduled_runs",
            ("schedule", "cron", "recurring")),
    Command("create-workspace", "Create a workspace", "project_workspace_create", "project",
            "/dashboard/projects/{project}/workspaces/create", ("new workspace", "terraform", "tofu", "iac")),
    Command("add-account", "Add a cloud account", "project_cloud_account_create", "project",
            "/dashboard/projects/{project}/cloud_accounts/create",
            ("connect", "aws account", "azure subscription", "subscription", "gcp project", "onboard")),
    Command("link-repo", "Link a Git repository", "project_git_repo_add", "project",
            "/dashboard/projects/{project}/git_repos/add", ("github", "repo", "repository")),
    Command("ask", "Ask the Cloud Analyst", "org_analyst_use", None, "/dashboard/analyst",
            ("ai", "question", "chat", "assistant")),
)


ENGINE_LABELS = {"tofu": "OpenTofu", "terraform": "Terraform"}


def engine_label() -> str:
    """The IaC engine this installation runs (config terraform.engine), as people know it."""
    try:
        from app.app_config_manager import ConfigManager
        engine = ConfigManager.get_config("terraform", "engine") or "tofu"
    except Exception:
        engine = "tofu"
    return ENGINE_LABELS.get(engine, str(engine).title())


def command_title(command: "Command") -> str:
    label = engine_label()
    article = "an" if label[:1].lower() in "aeiou" else "a"
    return command.title.format(an_engine=f"{article} {label}", engine=label)


def parse(q: str) -> dict:
    q = (q or "")[:MAX_TERM]
    if q.lstrip().startswith(">"):
        return {"mode": "commands", "text": q.lstrip()[1:].strip(), "project": None, "type": None, "run": None}
    found = {"project": None, "type": None, "run": None}
    for name, value in _FILTER.findall(q):
        found[name.lower()] = value.strip('"')
    text = _FILTER.sub(" ", q).strip()
    if found["type"]:
        found["type"] = TYPE_ALIASES.get(found["type"].lower(), found["type"].lower())
        if found["type"] not in TYPES:
            found["type"] = None
    return {"mode": "search", "text": text, **found}


def tier(name: str, term: str) -> Optional[int]:
    """0 exact, 1 prefix, 2 a word starts with it, 3 anywhere; None no match."""
    n, t = (name or "").lower(), term.lower()
    if not t:
        return 3
    if n == t:
        return 0
    if n.startswith(t):
        return 1
    if re.search(r"(^|[\s\-_./:])" + re.escape(t), n):
        return 2
    if t in n:
        return 3
    return None


def best_tier(term: str, title: str, keywords: Sequence[str] = ()) -> Optional[int]:
    """How well a title or one of its keywords matches; a query of several words also
    matches when every word matches the title or a keyword (then at best a word match)."""
    found = [x for x in [tier(title, term)] + [tier(k, term) for k in keywords] if x is not None]
    if found:
        return min(found)
    words = term.split()
    if len(words) > 1 and all(any(tier(n, w) is not None for n in (title, *keywords)) for w in words):
        return 2
    return None


def _contains(term: str) -> dict:
    return {"$regex": re.escape(term), "$options": "i"}


class Searcher:
    def __init__(self, db, access: Access, app=None, current_project: Optional[str] = None, recent: Sequence[dict] = ()):
        self.db = db
        self.access = access
        self.app = app
        self.recent = {(r.get("kind"), r.get("url")) for r in recent}
        # the project pages are offered for: the one the user is in, else the one they
        # opened last, else their only project
        candidates = [current_project] + [_project_of(r.get("url")) for r in recent]
        only = access.projects()
        if only and len(only) == 1:
            candidates.append(only[0])
        self.current = next((p for p in candidates if p and access.can(p)), None)

    # ------------------------------------------------------------------ helpers
    def _where(self, scope: Optional[str], *perm: str) -> Optional[dict]:
        return project_filter(self.access.projects(*perm), scope)

    def _result(self, kind: str, title: str, subtitle: str, url: str, icon: str, term: str,
                project: Optional[str] = None, exact_id: bool = False, **extra) -> Optional[dict]:
        t = 0 if exact_id else tier(title, term)
        if t is None:
            return None
        boost = (0 if project and project == self.current else 1) + (0 if (kind, url) in self.recent else 1)
        return {"type": kind, "title": title, "subtitle": subtitle, "url": url, "icon": icon,
                "project": project, "_rank": (t, boost, TYPES.index(kind), title.lower()), **extra}

    # ------------------------------------------------------------------ types
    async def projects(self, term: str, scope: Optional[str]) -> List[dict]:
        where = self._where(scope)
        if where is None:
            return []
        query = {**where, **({"project_name": _contains(term)} if term else {})}
        rows = await self.db["projects"].find(query, {"_id": 0, "project_name": 1, "description": 1}) \
            .limit(PER_TYPE).to_list(None)
        return [self._result("project", r["project_name"], (r.get("description") or "Project")[:80],
                             f"/dashboard/projects/{r['project_name']}", "fas fa-project-diagram", term,
                             r["project_name"]) for r in rows]

    async def workspaces(self, term: str, scope: Optional[str], perm: Sequence[str] = ()) -> List[dict]:
        where = self._where(scope, *perm)
        if where is None:
            return []
        query = {**where, **({"name": _contains(term)} if term else {})}
        rows = await self.db["workspaces"].find(query, {"_id": 0, "name": 1, "project_name": 1, "cloud_platform": 1}) \
            .limit(PER_TYPE).to_list(None)
        return [self._result("workspace", r["name"], f"Workspace · {r['project_name']}",
                             f"/dashboard/projects/{r['project_name']}/workspaces/{r['name']}", "fas fa-cube", term,
                             r["project_name"], workspace=r["name"]) for r in rows]

    async def accounts(self, term: str, scope: Optional[str], perm: Sequence[str] = ()) -> List[dict]:
        where = self._where(scope, *perm)
        if where is None:
            return []
        query = {**where, **({"account_id": _contains(term)} if term else {})}
        rows = await self.db["cloud_accounts"].find(
            query, {"_id": 0, "account_id": 1, "project_name": 1, "cloud_platform": 1}).limit(PER_TYPE).to_list(None)
        return [self._result("account", r["account_id"],
                             f"{(r.get('cloud_platform') or '').upper()} account · {r['project_name']}",
                             f"/dashboard/projects/{r['project_name']}/cloud_accounts/{r.get('cloud_platform')}/{r['account_id']}",
                             "fas fa-cloud", term, r["project_name"], account=r["account_id"],
                             cloud_platform=r.get("cloud_platform")) for r in rows]

    async def repos(self, term: str, scope: Optional[str]) -> List[dict]:
        where = self._where(scope)
        if where is None:
            return []
        query = {**where, **({"repo_name": _contains(term)} if term else {})}
        rows = await self.db["github_repos"].find(query, {"_id": 0, "repo_name": 1, "project_name": 1}) \
            .limit(PER_TYPE).to_list(None)
        return [self._result("repo", r["repo_name"], f"Git repository · {r['project_name']}",
                             f"/dashboard/projects/{r['project_name']}/git_repos", "fab fa-github", term,
                             r["project_name"]) for r in rows if r.get("repo_name")]

    async def tasks(self, term: str, scope: Optional[str]) -> List[dict]:
        where = self._where(scope)
        if where is None or not term:
            return []
        rows = await self.db["tasks"].find({**where, "title": _contains(term)},
                                           {"_id": 0, "id": 1, "title": 1, "project_name": 1, "status": 1}) \
            .limit(PER_TYPE).to_list(None)
        return [self._result("task", r.get("title") or "Untitled task",
                             f"Task · {(r.get('status') or '').replace('_', ' ')} · {r['project_name']}",
                             f"/dashboard/projects/{r['project_name']}/tasks/{r.get('id')}", "fas fa-tasks", term,
                             r["project_name"]) for r in rows]

    async def runs(self, run_id: str, scope: Optional[str]) -> List[dict]:
        """A run by its ID, or the start of it (at least 6 characters)."""
        from app.home import run_summary, _union, TF
        run_id = (run_id or "").strip().lower()
        if not _RUN_ID.match(run_id):
            return []
        # IaC runs: who may list or run the workspace's runs; cloud runs: account readers
        tf = project_filter(_union(self.access.projects("project_workspace_get"),
                                   self.access.projects("project_workspace_execute")), scope)
        cloud = self._where(scope, "project_cloud_account_get")
        ors = []
        if tf is not None:
            ors.append({**tf, "request_type": TF})
        if cloud is not None:
            ors.append({**cloud, "request_type": {"$ne": TF}})
        if not ors:
            return []
        id_match = run_id if len(run_id) == 36 else {"$regex": "^" + re.escape(run_id)}
        rows = await self.db["requests"].find({"request_id": id_match, "$or": ors}, {"_id": 0, "logs": 0, "plan_output": 0,
                                                                                    "discovery_config": 0}) \
            .limit(5).to_list(None)
        out = []
        for run in rows:
            s = run_summary(self.access, run)
            out.append(self._result("run", f"{s['type_name']} run {s['request_id'][:8]}",
                                    f"{s['state_name']} · {s['target']} · {s['project']}", s["url"],
                                    "fas fa-play-circle", run_id, s["project"], exact_id=True))
        return out

    def pages(self, term: str, scope: Optional[str]) -> List[dict]:
        if self.app is None:
            return []
        project = scope or self.current
        out = []
        for pg in pages(self.app):
            if pg.per_project:
                if not project or not self._page_allowed(pg, project):
                    continue
                url = pg.path.replace("{project_name}", project)
                subtitle = f"{project} › {pg.title}" if pg.title != "Project overview" else f"Project · {project}"
            else:
                if scope or not self._page_allowed(pg, None):
                    continue
                url = pg.path
                subtitle = pg.group.label or "Page"
            best = best_tier(term, pg.title, pg.keywords)
            if best is None:
                continue
            item = self._result("page", pg.title, subtitle, url, pg.icon, "", project if pg.per_project else None)
            item["_rank"] = (best, item["_rank"][1], TYPES.index("page"), pg.title.lower())
            item["group"] = pg.group.key
            out.append(item)
        return out

    def _page_allowed(self, pg, project: Optional[str]) -> bool:
        a = self.access
        if pg.anywhere and not (a.can_org(*pg.anywhere) or a.any_projects(*pg.anywhere)):
            return False
        org = [n for n in pg.needs if n.startswith("org_")]
        proj = [n for n in pg.needs if not n.startswith("org_")]
        if org and not a.can_org(*org):
            return False
        if project:
            return a.can(project, *proj)
        return not proj or a.can_org(*proj)

    # ------------------------------------------------------------------ entry points
    async def search(self, q: str, limit: int = 8) -> dict:
        parsed = parse(q)
        if parsed["mode"] == "commands":
            return {"mode": "commands", "results": self.commands(parsed["text"])}
        scope = parsed["project"]
        if scope and not self.access.can(scope):
            return {"mode": "search", "results": [], "filters": {"project": scope, "type": parsed["type"]}}
        term, kind = parsed["text"], parsed["type"]
        found: List[Optional[dict]] = []
        if parsed["run"]:
            found += await self.runs(parsed["run"], scope)
        elif term or scope or kind:
            wanted = [kind] if kind else list(TYPES)
            if "project" in wanted:
                found += await self.projects(term, scope)
            if "workspace" in wanted:
                found += await self.workspaces(term, scope)
            if "account" in wanted:
                found += await self.accounts(term, scope)
            if "repo" in wanted:
                found += await self.repos(term, scope)
            if "task" in wanted:
                found += await self.tasks(term, scope)
            if "run" in wanted and term:
                found += await self.runs(term, scope)
            if "page" in wanted:
                found += self.pages(term, scope)
        results = sorted((r for r in found if r), key=lambda r: r["_rank"])
        results = _diverse(results, limit) if limit <= 10 else results[:limit]
        for r in results:
            r.pop("_rank", None)
        # what you can do, after what matched: typing "plan" offers "Start an OpenTofu run"
        if term and not (kind or scope or parsed["run"]):
            results += [c for c in self.commands(term, best=2)][:2]
        return {"mode": "search", "results": results,
                "filters": {"project": scope, "type": kind, "run": parsed["run"]}}

    def commands(self, text: str, best: int = 3) -> List[dict]:
        """Commands the user may use matching `text`, at least as well as tier `best`."""
        out = []
        for c in COMMANDS:
            allowed = self.access.can_org(c.needs) if c.needs.startswith("org_") else self.access.any_projects(c.needs)
            if not allowed:
                continue
            title = command_title(c)
            t = best_tier(text, title, c.keywords)
            if t is None or t > best:
                continue
            out.append({"type": "command", "key": c.key, "title": title, "pick": c.pick,
                        "url": c.path if not c.pick else None, "icon": "fas fa-chevron-right", "_t": t})
        out.sort(key=lambda r: r["_t"])
        return [{k: v for k, v in r.items() if k != "_t"} for r in out]

    async def pick(self, command_key: str, q: str) -> dict:
        """Step two of a command: choose the project, workspace or account it is for,
        among those where the user holds the command's permission."""
        command = next((c for c in COMMANDS if c.key == command_key), None)
        if not command or not command.pick:
            return {"mode": "pick", "results": []}
        parsed = parse(q)
        scope = parsed["project"] if parsed["project"] and self.access.can(parsed["project"], command.needs) else None
        term = parsed["text"]
        if command.pick == "workspace":
            found = await self.workspaces(term, scope, [command.needs])
        elif command.pick == "account":
            found = await self.accounts(term, scope, [command.needs])
        else:
            where = self._where(scope, command.needs)
            rows = [] if where is None else await self.db["projects"].find(
                {**where, **({"project_name": _contains(term)} if term else {})},
                {"_id": 0, "project_name": 1}).limit(PER_TYPE).to_list(None)
            found = [self._result("project", r["project_name"], "Project", "", "fas fa-project-diagram", term,
                                  r["project_name"]) for r in rows]
        results = sorted((r for r in found if r), key=lambda r: r["_rank"])[:PER_TYPE]
        for r in results:
            r.pop("_rank", None)
            r["url"] = command.path.format(project=r.get("project") or "", workspace=r.get("workspace") or "",
                                           cloud_platform=r.get("cloud_platform") or "", account=r.get("account") or "")
        return {"mode": "pick", "command": {"key": command.key, "title": command_title(command), "pick": command.pick},
                "results": results}


def _project_of(url: Optional[str]) -> Optional[str]:
    m = re.match(r"^/dashboard/projects/([^/]+)", url or "")
    return m.group(1) if m and m.group(1) != "create" else None


def _diverse(results: List[dict], limit: int, per_type: int = 3) -> List[dict]:
    """The best `limit` results, at most `per_type` of one type unless nothing else matched."""
    picked, spill = [], []
    counts: Dict[str, int] = {}
    for r in results:
        if counts.get(r["type"], 0) < per_type or r["_rank"][0] == 0:
            picked.append(r)
            counts[r["type"]] = counts.get(r["type"], 0) + 1
        else:
            spill.append(r)
        if len(picked) >= limit:
            break
    picked += spill[: max(0, limit - len(picked))]
    return sorted(picked, key=lambda r: r["_rank"])[:limit]


__all__ = ["Searcher", "parse", "tier", "COMMANDS", "NavGroup"]
