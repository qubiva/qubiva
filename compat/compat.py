#!/usr/bin/env python3
"""
Qubiva compatibility check — do the configured Steampipe/Powerpipe engines,
plugins, mods, benchmarks, discovery resource types and AI schema catalogs
still work together?

  static   No engines needed. Downloads each configured mod and checks:
           benchmark IDs exist, mod requirements are met by the pinned plugin /
           engine versions, each mod belongs to the cloud it is configured for,
           resource types look right. --upstream adds "what's newer" info.

  runtime  Run inside the discovery-runner image. Installs the pinned (or with
           --canary, the latest) engines/plugins, starts Steampipe with DUMMY
           credentials, then:
             - every discovery resource type: runs the app's own discovery SELECT
             - the cost query
             - every configured benchmark (powerpipe)
             - the AI Cloud Analyst schema catalogs vs the real plugin schema
           With fake credentials a structurally valid query fails with an auth
           error; a broken one fails earlier with "column ... does not exist"
           or "please provide ... quals". Only the latter count as failures.

  report   Merge result JSON files into one Markdown report.

Exit code 1 when any finding has level "error".
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import secrets
import shutil
import string
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

REPO = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = REPO / "app_config.default.json"
SCHEMAS_DIR = REPO / "app" / "schemas"
PLATFORMS = ("aws", "azure", "gcp")
# Plugins each platform needs installed (azure compliance also needs azuread).
PLATFORM_PLUGINS = {"aws": ["aws"], "azure": ["azure", "azuread"], "gcp": ["gcp"]}

# ─── Findings ────────────────────────────────────────────────────────────────


@dataclass
class Finding:
    level: str  # error | warn | info
    area: str  # engines | mods | benchmarks | discovery | cost | schemas | upstream
    platform: str
    item: str
    message: str


@dataclass
class Result:
    mode: str
    started: str = field(default_factory=lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
    versions: Dict[str, str] = field(default_factory=dict)
    findings: List[Finding] = field(default_factory=list)
    stats: Dict[str, Dict[str, int]] = field(default_factory=dict)

    def add(self, level: str, area: str, platform: str, item: str, message: str) -> None:
        self.findings.append(Finding(level, area, platform, item, message))

    def count(self, area: str, key: str, n: int = 1) -> None:
        self.stats.setdefault(area, {}).setdefault(key, 0)
        self.stats[area][key] += n

    @property
    def errors(self) -> int:
        return sum(1 for f in self.findings if f.level == "error")


# ─── Versions & downloads ────────────────────────────────────────────────────

SEMVER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def vkey(v: str) -> Tuple[int, int, int]:
    m = SEMVER.match(v.strip())
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)  # type: ignore[return-value]


def vnorm(v: str) -> str:
    return v if v.startswith("v") else f"v{v}"


def http_get(url: str, timeout: int = 120) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "qubiva-compat-check"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def latest_stable_tag(repo: str) -> Optional[str]:
    """Highest stable semver tag, via `git ls-remote` (no API rate limit)."""
    out = subprocess.run(
        ["git", "ls-remote", "--tags", "--refs", f"https://github.com/{repo}.git"],
        capture_output=True, text=True, timeout=120,
    )
    if out.returncode != 0:
        return None
    tags = [line.split("refs/tags/")[-1] for line in out.stdout.splitlines() if "refs/tags/" in line]
    tags = [t for t in tags if SEMVER.match(t)]
    return max(tags, key=vkey) if tags else None


def repo_exists(repo: str) -> bool:
    return subprocess.run(
        ["git", "ls-remote", "--heads", f"https://github.com/{repo}.git"],
        capture_output=True, timeout=60,
    ).returncode == 0


@dataclass
class ModInfo:
    repo: str
    tag: str
    benchmarks: set
    requires: Dict[str, str]  # plugin:<name> / powerpipe / steampipe -> min version


_MOD_CACHE: Dict[Tuple[str, str], ModInfo] = {}


def load_mod(repo: str, tag: str) -> ModInfo:
    key = (repo, tag)
    if key in _MOD_CACHE:
        return _MOD_CACHE[key]
    data = http_get(f"https://codeload.github.com/{repo}/tar.gz/refs/tags/{tag}")
    benchmarks: set = set()
    requires: Dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile() or not member.name.endswith((".pp", ".sp")):
                continue
            text = tar.extractfile(member).read().decode("utf-8", "replace")  # type: ignore[union-attr]
            benchmarks.update(re.findall(r'^\s*benchmark\s+"([^"]+)"', text, re.M))
            if member.name.count("/") == 1 and member.name.rsplit("/", 1)[-1] in ("mod.pp", "mod.sp"):
                for name, ver in re.findall(r'plugin\s+"([^"]+)"\s*\{[^}]*?(?:min_)?version\s*=\s*"([^"]+)"', text):
                    requires[f"plugin:{name}"] = ver
                for name, ver in re.findall(r'\b(powerpipe|steampipe)\s*\{[^}]*?(?:min_)?version\s*=\s*"([^"]+)"', text):
                    requires[name] = ver
    info = ModInfo(repo, tag, benchmarks, requires)
    _MOD_CACHE[key] = info
    return info


def configured_mods(cfg: dict) -> Iterable[Tuple[str, str, dict]]:
    for platform, mods in (cfg.get("compliance_mods") or {}).items():
        for key, mod in (mods or {}).items():
            if isinstance(mod, dict) and mod.get("github_url"):
                yield platform, key, mod


def repo_of(mod: dict) -> str:
    return mod["github_url"].replace("https://", "").replace("github.com/", "").strip("/")


def pins(cfg: dict) -> dict:
    return cfg.get("query_engine_versions") or {}


# What the runner image installs at build time (the source of truth for a release).
BUNDLE_REPO_FILE = REPO / "discovery_runner" / "bundle.json"
BUNDLE_IMAGE_FILE = Path("/home/runner/bundle.json")


def load_bundle(path: Path = BUNDLE_REPO_FILE) -> Optional[dict]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def check_bundle_matches_config(cfg: dict, bundle: dict, res: "Result") -> None:
    """The app config and the image must name the same versions."""
    p = pins(cfg)
    for name, cfg_key in (("steampipe", "query_engine_version"), ("powerpipe", "compliance_engine_version")):
        if vnorm(str(p.get(cfg_key) or "")) != vnorm(str(bundle.get(name) or "")):
            res.add("error", "bundle", "-", name,
                    f"app config says {p.get(cfg_key)}, discovery_runner/bundle.json says {bundle.get(name)}")
    cfg_plugins = {k: str(v) for k, v in (p.get("plugin_versions") or {}).items()}
    for plugin, ver in (bundle.get("plugins") or {}).items():
        if cfg_plugins.get(plugin, "").lstrip("v") != str(ver).lstrip("v"):
            res.add("error", "bundle", "-", f"plugin {plugin}",
                    f"app config says {cfg_plugins.get(plugin, 'nothing')}, bundle.json says {ver}")
    baked_mods = bundle.get("mods") or {}
    for platform, key, mod in configured_mods(cfg):
        url = mod["github_url"].replace("https://", "").strip("/")
        if url not in baked_mods:
            res.add("error", "bundle", platform, key, f"{url} is configured but has no pinned version in bundle.json")
        elif vnorm(str(mod.get("version") or "")) != vnorm(str(baked_mods[url])):
            res.add("error", "bundle", platform, key,
                    f"app config says {mod.get('version')}, bundle.json says {baked_mods[url]}")


# ─── static ──────────────────────────────────────────────────────────────────


def run_static(cfg: dict, upstream: bool) -> Result:
    res = Result("static")
    p = pins(cfg)
    plugin_pins = {k: str(v) for k, v in (p.get("plugin_versions") or {}).items()}
    res.versions = {"steampipe": str(p.get("query_engine_version")), "powerpipe": str(p.get("compliance_engine_version")),
                    **{f"plugin:{k}": v for k, v in plugin_pins.items()}}

    bundle = load_bundle()
    if bundle is None:
        res.add("error", "bundle", "-", "bundle.json", "discovery_runner/bundle.json is missing")
    else:
        check_bundle_matches_config(cfg, bundle, res)

    for name, ver in (("steampipe", p.get("query_engine_version")), ("powerpipe", p.get("compliance_engine_version"))):
        if not ver or str(ver) == "latest":
            res.add("warn", "engines", "-", name, "not pinned — every run gets whatever is newest")
    for plat in PLATFORMS:
        for plugin in PLATFORM_PLUGINS[plat]:
            if plugin not in plugin_pins:
                res.add("warn", "engines", plat, f"plugin {plugin}", "not pinned — installs the latest version on every run")

    for platform, key, mod in configured_mods(cfg):
        repo = repo_of(mod)
        item = f"{key} ({repo.split('/')[-1]})"
        if not repo.split("/")[-1].startswith(f"steampipe-mod-{platform}-"):
            res.add("error", "mods", platform, item, f"mod is for a different cloud than '{platform}'")
        pinned = mod.get("version")
        tag = vnorm(str(pinned)) if pinned else latest_stable_tag(repo)
        if not pinned:
            res.add("warn", "mods", platform, item, f"not pinned — installs latest stable ({tag}) on every run")
        if not tag:
            res.add("error", "mods", platform, item, "could not resolve a version (repository missing?)")
            continue
        try:
            info = load_mod(repo, tag)
        except Exception as e:  # noqa: BLE001
            res.add("error", "mods", platform, item, f"could not download {tag}: {e}")
            continue

        configured = [b.get("id") for b in mod.get("benchmarks") or [] if b.get("id")]
        res.count("benchmarks", "configured", len(configured))
        missing = [b for b in configured if b not in info.benchmarks]
        for b in missing:
            res.add("error", "benchmarks", platform, f"{mod.get('mod_name')}.benchmark.{b}", f"does not exist in {repo} {tag}")
        res.count("benchmarks", "missing", len(missing))

        for req, minv in info.requires.items():
            if req.startswith("plugin:"):
                plugin = req.split(":", 1)[1]
                have = plugin_pins.get(plugin)
                if have is None:
                    res.add("warn", "mods", platform, item, f"needs plugin {plugin} >= {minv}, which is not pinned")
                elif vkey(have) < vkey(minv):
                    res.add("error", "mods", platform, item, f"needs plugin {plugin} >= {minv}; pinned {have}")
            else:
                have = str(p.get("compliance_engine_version" if req == "powerpipe" else "query_engine_version") or "")
                if have and have != "latest" and vkey(have) < vkey(minv):
                    res.add("error", "mods", platform, item, f"needs {req} >= {minv}; pinned {have}")

        if upstream:
            latest = latest_stable_tag(repo)
            if latest and vkey(latest) > vkey(tag):
                try:
                    new = load_mod(repo, latest).benchmarks - info.benchmarks
                except Exception:  # noqa: BLE001
                    new = set()
                res.add("info", "upstream", platform, item, f"{tag} → {latest} available ({len(new)} new benchmarks)")

    # Each cloud's public-access mod should be that cloud's perimeter mod.
    for platform in PLATFORMS:
        repo = f"turbot/steampipe-mod-{platform}-perimeter"
        configured = ((cfg.get("compliance_mods") or {}).get(platform) or {}).get("public_access_risks") or {}
        if configured.get("github_url") and repo_of(configured) != repo and repo_exists(repo):
            res.add("info", "mods", platform, "public_access_risks", f"{repo} exists and fits this cloud")

    for platform in PLATFORMS:
        # Offered discovery resource types are generated (compat.py resource-types)
        types = load_resource_types(platform)
        if not types:
            res.add("error", "discovery", platform, "resource types",
                    f"{resource_type_file(platform).relative_to(REPO)} is missing or empty (run compat.py resource-types)")
        res.count("discovery", f"{platform}_resource_types", len(types))
        for table in types:
            if not table.startswith(f"{platform}_"):
                res.add("error", "discovery", platform, table, f"resource type is not a {platform} table")

    if upstream:
        for name, repo, have in (("steampipe", "turbot/steampipe", p.get("query_engine_version")),
                                 ("powerpipe", "turbot/powerpipe", p.get("compliance_engine_version"))):
            latest = latest_stable_tag(repo)
            if latest and have and vkey(latest) > vkey(str(have)):
                res.add("info", "upstream", "-", name, f"{have} → {latest} available")
        for plugin, have in plugin_pins.items():
            latest = latest_stable_tag(f"turbot/steampipe-plugin-{plugin}")
            if latest and vkey(latest) > vkey(have):
                behind = "major version behind" if vkey(latest)[0] > vkey(have)[0] else "newer available"
                res.add("info", "upstream", "-", f"plugin {plugin}", f"{have} → {latest} ({behind})")
    return res


# ─── runtime ─────────────────────────────────────────────────────────────────

# Postgres phrasing only (quoted identifiers): cloud API errors like
# "NoSuchBucket: The specified bucket does not exist" must not count as schema drift.
SCHEMA_ERR = re.compile(
    r'(?:column|relation|function|operator|type|schema) "[^"]+" does not exist|'
    r"missing FROM-clause entry|syntax error at or near",
    re.I,
)
QUALS_ERR = re.compile(
    r"please provide|provide (?:a |an )?(?:equals |required )?(?:qual|where)|"
    r"(?:required|mandatory) (?:key )?(?:column|qual)|must (?:specify|provide)|requires? .*?(?:where|qual)",
    re.I,
)
AUTH_ERR = re.compile(
    r"credential|token|unauthori[sz]ed|forbidden|access ?denied|authori[sz]ation|AADSTS|invalid_client|"
    r"InvalidClientTokenId|UnrecognizedClient|SignatureDoesNotMatch|ExpiredToken|oauth|private key|"
    r"\b40[13]\b|no valid|not authenticated|authentication|permission|invalid_grant|tenant|subscription .* not found|"
    r"could not find default|NoCredentialProviders|dial tcp|connection refused|timeout|deadline exceeded|"
    r"no such host|i/o timeout|TLS handshake",
    re.I,
)


def classify(msg: str) -> str:
    if not msg:
        return "ok"
    if QUALS_ERR.search(msg):
        return "quals"
    if SCHEMA_ERR.search(msg):
        return "schema"
    if AUTH_ERR.search(msg):
        return "auth"
    return "other"


# Dummy credentials are generated per run (never stored in the repo). They only need
# the right shape: valid-looking credentials make a correct query fail with an auth
# error, which is what the check expects.
def _rand(alphabet: str, n: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(n))


_UPPER_DIGITS = string.ascii_uppercase + string.digits
_KEY_CHARS = string.ascii_letters + string.digits + "/+"
_ZERO_ID = "00000000-0000-0000-0000-000000000000"

FAKE_CONNECTIONS = {
    "aws": f"""connection "aws" {{
  plugin     = "aws"
  regions    = ["us-east-1"]
  access_key = "AKIA{_rand(_UPPER_DIGITS, 16)}"
  secret_key = "{_rand(_KEY_CHARS, 40)}"
}}
""",
    "azure": f"""connection "azure" {{
  plugin          = "azure"
  tenant_id       = "{_ZERO_ID}"
  subscription_id = "{_ZERO_ID}"
  client_id       = "{_ZERO_ID}"
  client_secret   = "{secrets.token_urlsafe(24)}"
}}
""",
    "azuread": f"""connection "azuread" {{
  plugin        = "azuread"
  tenant_id     = "{_ZERO_ID}"
  client_id     = "{_ZERO_ID}"
  client_secret = "{secrets.token_urlsafe(24)}"
}}
""",
    "gcp": """connection "gcp" {
  plugin      = "gcp"
  project     = "qubiva-compat-check"
  credentials = "{FAKE_GCP}"
}
""",
}

# A truncated, unusable key body (an ASN.1 header only) wrapped in PEM markers so the
# plugin parses the file and fails at authentication.
_PEM_LABEL = "PRIVATE KEY"
FAKE_GCP_KEY = {
    "type": "service_account", "project_id": "qubiva-compat-check", "private_key_id": "0",
    "private_key": f"-----BEGIN {_PEM_LABEL}-----\nMIIBVQIBADANBgkqhkiG9w0BAQEFAASCAT8wggE7AgEAAkEAzZ\n-----END {_PEM_LABEL}-----\n",
    "client_email": "compat@qubiva-compat-check.iam.gserviceaccount.com", "client_id": "0",
    "token_uri": "https://oauth2.googleapis.com/token",
}

# Password for the throwaway Steampipe database inside the check container.
DB_PASSWORD = secrets.token_urlsafe(18)


def sh(cmd: List[str], env: Optional[dict] = None, timeout: int = 1800, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, **(env or {})}, timeout=timeout, cwd=cwd)


class Engines:
    """Installs and drives Steampipe + Powerpipe in $HOME (inside the runner image)."""

    def __init__(self, steampipe: str, powerpipe: str, bundle: Optional[dict] = None):
        """With `bundle` (the image's bundle.json), use what the runner image installed
        at build time — exactly what jobs run — instead of downloading anything."""
        self.home = Path(os.environ.get("HOME", "/home/runner"))
        self.bundle = bundle
        self.bin = self.home / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.steampipe_version = steampipe
        self.powerpipe_version = powerpipe
        if bundle:
            self.sp, self.pp = str(self.bin / "sp"), str(self.bin / "pp")
            self.install_dir = self.home
        else:
            self.sp, self.pp = str(self.bin / "steampipe"), str(self.bin / "powerpipe")
            self.install_dir = self.home / ".steampipe"
        self.mods_workspace = self.home / "mods" if bundle else None
        self.env = {
            "STEAMPIPE_UPDATE_CHECK": "false",
            "STEAMPIPE_TELEMETRY": "none",
            "POWERPIPE_UPDATE_CHECK": "false",
            "POWERPIPE_TELEMETRY": "none",
            "STEAMPIPE_DATABASE_PASSWORD": DB_PASSWORD,
            "POWERPIPE_DATABASE": f"postgres://steampipe:{DB_PASSWORD}@127.0.0.1:9193/steampipe",
            "STEAMPIPE_INSTALL_DIR": str(self.install_dir),
        }

    def _download(self, url: str, member: str, dest: str) -> None:
        with tarfile.open(fileobj=io.BytesIO(http_get(url, timeout=300)), mode="r:gz") as tar:
            f = tar.extractfile(member)
            if f is None:
                raise RuntimeError(f"{member} not found in {url}")
            Path(dest).write_bytes(f.read())
        os.chmod(dest, 0o755)

    def install(self) -> None:
        if self.bundle:
            for b in (self.sp, self.pp):
                if not os.access(b, os.X_OK):
                    raise RuntimeError(f"{b} is not in the image")
            return
        sv, pv = vnorm(self.steampipe_version), vnorm(self.powerpipe_version)
        self._download(f"https://github.com/turbot/steampipe/releases/download/{sv}/steampipe_linux_amd64.tar.gz", "steampipe", self.sp)
        self._download(f"https://github.com/turbot/powerpipe/releases/download/{pv}/powerpipe.linux.amd64.tar.gz", "powerpipe", self.pp)

    def install_plugin(self, plugin: str, version: Optional[str]) -> Optional[str]:
        ref = f"{plugin}@{version.lstrip('v')}" if version else plugin
        if self.bundle:
            baked = self.install_dir / "plugins" / "hub.steampipe.io" / "plugins" / "turbot" / ref
            if not baked.is_dir():
                return f"{ref} is not in the image"
        else:
            out = sh([self.sp, "plugin", "install", ref], env=self.env, timeout=900)
            if out.returncode != 0:
                return (out.stderr or out.stdout).strip()[-500:]
        cfgdir = self.install_dir / "config"
        cfgdir.mkdir(parents=True, exist_ok=True)
        conn = FAKE_CONNECTIONS[plugin]
        if version:  # a version-pinned install is only usable as plugin = "<name>@<version>"
            conn = conn.replace(f'plugin = "{plugin}"', f'plugin = "{plugin}@{version.lstrip("v")}"', 1)
            conn = re.sub(rf'plugin(\s+)=\s+"{plugin}"', rf'plugin\1= "{plugin}@{version.lstrip("v")}"', conn, count=1)
        if plugin == "gcp":
            key = self.home / "fake-gcp.json"
            key.write_text(json.dumps(FAKE_GCP_KEY))
            conn = conn.replace("{FAKE_GCP}", str(key))
        (cfgdir / f"{plugin}.spc").write_text(conn)
        return None

    def start(self) -> Optional[str]:
        out = sh([self.sp, "service", "start", "--database-password", DB_PASSWORD], env=self.env, timeout=600)
        if out.returncode != 0:
            out = sh([self.sp, "service", "start"], env=self.env, timeout=600)
        return None if out.returncode == 0 else (out.stderr or out.stdout).strip()[-500:]

    def stop(self) -> None:
        sh([self.sp, "service", "stop", "--force"], env=self.env, timeout=120)

    def wait_ready(self, schemas: List[str], timeout: int = 600) -> Dict[str, str]:
        """Connections load in the background after `service start`. Wait until each
        schema has tables; return schema -> error for any that never became ready."""
        import psycopg

        deadline = time.time() + timeout
        pending = set(schemas)
        errors: Dict[str, str] = {}
        while pending and time.time() < deadline:
            try:
                with psycopg.connect(host="127.0.0.1", port=9193, dbname="steampipe", user="steampipe",
                                     password=DB_PASSWORD, autocommit=True, connect_timeout=10) as conn, conn.cursor() as cur:
                    for schema in list(pending):
                        cur.execute("SELECT count(*) FROM information_schema.tables WHERE table_schema = %s", (schema,))
                        if cur.fetchone()[0] > 0:
                            pending.discard(schema)
                            continue
                        try:  # Steampipe exposes per-connection load state (name varies by version)
                            cur.execute("SELECT state, error FROM steampipe_connection WHERE name = %s", (schema,))
                            row = cur.fetchone()
                            if row and row[0] == "error":
                                errors[schema] = row[1] or "connection failed to load"
                                pending.discard(schema)
                        except Exception:  # noqa: BLE001
                            pass
            except Exception:  # noqa: BLE001 — database still starting
                pass
            if pending:
                time.sleep(5)
        for schema in pending:
            errors[schema] = f"connection not ready after {timeout}s"
        return errors

    def query_each(self, queries: List[Tuple[str, str]], per_query_timeout: int = 60) -> Dict[str, str]:
        """Run each (key, sql) separately; return key -> error message ('' on success)."""
        import psycopg  # installed by the workflow into the runner container

        results: Dict[str, str] = {}
        conn = psycopg.connect(host="127.0.0.1", port=9193, dbname="steampipe", user="steampipe",
                               password=DB_PASSWORD, autocommit=True, connect_timeout=30)
        with conn:
            for key, sql in queries:
                try:
                    with conn.cursor() as cur:
                        cur.execute(f"SET statement_timeout = '{per_query_timeout}s'")
                        cur.execute(sql)
                        cur.fetchmany(1)
                    results[key] = ""
                except Exception as e:  # noqa: BLE001
                    results[key] = str(e).strip().splitlines()[0][:400] if str(e).strip() else type(e).__name__
        return results

    def describe(self, schema: str, timeout: int = 600) -> Dict[str, dict]:
        """Full table/column catalog for one connection, with the plugin's own descriptions
        (Steampipe stores them as Postgres comments, set shortly after the connection loads)."""
        import psycopg

        with psycopg.connect(host="127.0.0.1", port=9193, dbname="steampipe", user="steampipe",
                             password=DB_PASSWORD, autocommit=True) as conn, conn.cursor() as cur:
            deadline = time.time() + timeout
            while time.time() < deadline:
                try:
                    cur.execute("SELECT comments_set FROM steampipe_connection WHERE name = %s", (schema,))
                    row = cur.fetchone()
                    if row is None or row[0]:
                        break
                except Exception:  # noqa: BLE001 — older engines have no comments_set column
                    break
                time.sleep(5)
            cur.execute(
                "SELECT c.relname, obj_description(c.oid, 'pg_class') FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s AND c.relkind IN ('f', 'r', 'v')",
                (schema,))
            tables = {name: {"description": (desc or "").strip(), "columns": {}} for name, desc in cur.fetchall()}
            cur.execute(
                "SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), col_description(c.oid, a.attnum) "
                "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum",
                (schema,))
            for table, column, ctype, desc in cur.fetchall():
                if table in tables:
                    tables[table]["columns"][column] = {"type": ctype, "description": (desc or "").strip()}
        return tables

    def columns(self, schema: str) -> Dict[str, set]:
        import psycopg

        out: Dict[str, set] = {}
        with psycopg.connect(host="127.0.0.1", port=9193, dbname="steampipe", user="steampipe",
                             password=DB_PASSWORD, autocommit=True) as conn, conn.cursor() as cur:
            cur.execute("SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = %s", (schema,))
            for table, column in cur.fetchall():
                out.setdefault(table, set()).add(column)
        return out


def _walk_controls(node, out: List[dict]) -> None:
    """Collect control entries from Powerpipe's JSON export (structure varies by version)."""
    if isinstance(node, dict):
        if "control_id" in node or ("results" in node and "run_status" in node):
            out.append(node)
        for v in node.values():
            _walk_controls(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_controls(v, out)


def run_benchmarks(eng: Engines, res: Result, platform: str, mod: dict, version: Optional[str]) -> None:
    repo = repo_of(mod)
    name = mod.get("mod_name")
    ids = [b["id"] for b in mod.get("benchmarks") or [] if b.get("id")]
    if not ids:
        return
    baked = (eng.bundle or {}).get("mods", {}).get(f"github.com/{repo}")
    if eng.mods_workspace and baked:
        # Jobs run auto benchmarks from the image's mods workspace; test exactly that.
        work = eng.mods_workspace
        if version and vnorm(version) != vnorm(baked):
            res.add("error", "bundle", platform, name, f"config wants {version}, the image has {baked}")
    else:
        work = Path(tempfile.mkdtemp(prefix=f"pp-{name}-"))
        sh([eng.pp, "mod", "init"], env=eng.env, cwd=str(work))
        ref = f"github.com/{repo}@{version}" if version else f"github.com/{repo}"
        out = sh([eng.pp, "mod", "install", ref], env=eng.env, cwd=str(work), timeout=900)
        if out.returncode != 0:
            res.add("error", "benchmarks", platform, name, f"mod install failed: {(out.stderr or out.stdout).strip()[-400:]}")
            return

    # Existing benchmarks only (missing IDs are reported by the static check).
    listing = sh([eng.pp, "benchmark", "list", "--output", "json"], env=eng.env, cwd=str(work), timeout=600)
    known = set(re.findall(rf"{re.escape(name)}\.benchmark\.([A-Za-z0-9_]+)", listing.stdout))
    run_ids = [i for i in ids if i in known] if known else ids
    export = Path(tempfile.mkdtemp(prefix=f"pp-{name}-out-")) / "results.json"
    targets = [f"{name}.benchmark.{i}" for i in run_ids]
    out = sh([eng.pp, "benchmark", "run", *targets, "--output", "none", "--export", str(export), "--max-parallel", "20",
              "--timing=false", "--progress=false"], env=eng.env, cwd=str(work), timeout=5400)
    if not export.exists():
        res.add("error", "benchmarks", platform, name, f"benchmark run produced no results: {(out.stderr or out.stdout).strip()[-400:]}")
        return

    controls: List[dict] = []
    _walk_controls(json.loads(export.read_text(encoding="utf-8")), controls)
    seen: Dict[str, str] = {}
    for c in controls:
        cid = c.get("control_id") or c.get("name") or "?"
        err = c.get("run_error") or ""
        if not err:
            for r in c.get("results") or []:
                if isinstance(r, dict) and r.get("status") == "error":
                    err = r.get("reason") or ""
                    break
        seen.setdefault(cid, err)
    for cid, err in seen.items():
        kind = classify(err)
        res.count("benchmarks", f"controls_{kind}")
        if kind in ("schema", "quals"):
            res.add("error", "benchmarks", platform, cid, f"{kind}: {err[:300]}")
        elif kind == "other":
            res.add("warn", "benchmarks", platform, cid, f"unexpected error: {err[:300]}")
    res.count("benchmarks", "controls_total", len(seen))


def run_runtime(cfg: dict, platforms: List[str], canary: bool) -> Result:
    sys.path.insert(0, str(REPO))
    from app import discovery_query  # same SQL the app sends to the runner

    res = Result("runtime-canary" if canary else "runtime")
    p = pins(cfg)
    plugin_pins = {k: str(v) for k, v in (p.get("plugin_versions") or {}).items()}
    steampipe_v = latest_stable_tag("turbot/steampipe") if canary else str(p.get("query_engine_version"))
    powerpipe_v = latest_stable_tag("turbot/powerpipe") if canary else str(p.get("compliance_engine_version"))
    res.versions = {"steampipe": steampipe_v or "?", "powerpipe": powerpipe_v or "?"}

    # Pinned runs use the versions in the runner image's bundle.json (version numbers
    # only; the tools are downloaded from Turbot, exactly as jobs do).
    image_bundle = None if canary else load_bundle(BUNDLE_IMAGE_FILE)
    if image_bundle:
        steampipe_v, powerpipe_v = image_bundle.get("steampipe"), image_bundle.get("powerpipe")
        plugin_pins = {k: str(v) for k, v in (image_bundle.get("plugins") or {}).items()}
        res.versions = {"steampipe": steampipe_v, "powerpipe": powerpipe_v, "source": "runner image bundle.json"}
    eng = Engines(steampipe_v or "", powerpipe_v or "")
    try:
        eng.install()
    except Exception as e:  # noqa: BLE001
        res.add("error", "engines", "-", "install", f"could not install steampipe {steampipe_v} / powerpipe {powerpipe_v}: {e}")
        return res

    for plat in platforms:
        for plugin in PLATFORM_PLUGINS[plat]:
            version = (latest_stable_tag(f"turbot/steampipe-plugin-{plugin}") if canary else plugin_pins.get(plugin))
            res.versions[f"plugin:{plugin}"] = version or "latest"
            err = eng.install_plugin(plugin, version)
            if err:
                res.add("error", "engines", plat, f"plugin {plugin}@{version}", f"install failed: {err}")
    err = eng.start()
    if err:
        res.add("error", "engines", "-", "steampipe service", f"failed to start: {err}")
        return res
    for schema, msg in eng.wait_ready([pl for plat in platforms for pl in PLATFORM_PLUGINS[plat]]).items():
        res.add("error", "engines", "-", f"connection {schema}", msg[:400])
    if any(f.area == "engines" and f.level == "error" for f in res.findings):
        eng.stop()
        return res

    try:
        for plat in platforms:
            mods_cfg = (cfg.get("compliance_mods") or {}).get(plat) or {}
            cols = eng.columns(plat)
            res.count("schemas", f"{plat}_plugin_tables", len(cols))
            catalog_cols = dict(cols)  # the AI catalog also covers companion plugins (azuread)
            for extra in PLATFORM_PLUGINS[plat][1:]:
                catalog_cols.update(eng.columns(extra))

            # Discovery: every offered resource type, one query each, using the app's SQL.
            # The offered list is generated from the plugins at release, so a type that no
            # longer fits is a stale repo copy (refresh with `compat.py resource-types`).
            stale = " (repo list is stale; releases regenerate it)"
            types = list(load_resource_types(plat).keys())
            existing = [t for t in types if t in cols]
            for t in sorted(set(types) - set(cols)):
                res.add("warn", "discovery", plat, t, "resource type no longer exists in the plugin" + stale)
            queries = [(t, f"SELECT * FROM {discovery_query.build_table_select(plat, t)} AS q LIMIT 1") for t in existing]
            for table, msg in eng.query_each(queries).items():
                kind = classify(msg)
                res.count("discovery", f"{plat}_{kind}")
                if kind == "quals":
                    res.add("warn", "discovery", plat, table, f"can't be listed without required filters: {msg[:200]}" + stale)
                elif kind == "schema":
                    res.add("error", "discovery", plat, table, f"query error: {msg[:250]}")
                elif kind == "other":
                    res.add("warn", "discovery", plat, table, f"unexpected error: {msg[:250]}")
            if canary:
                new_tables = sorted(set(cols) - set(types))
                if new_tables:
                    res.add("info", "upstream", plat, "new tables",
                            f"{len(new_tables)} tables not offered for discovery, e.g. {', '.join(new_tables[:12])}")

            # Cost query.
            cost_sql = discovery_query.build_cost_query(plat)
            if not cost_sql.strip():
                res.add("info", "cost", plat, "cost query", "no cost data source for this cloud (skipped)")
                cost, kind = "", "ok"
            else:
                cost = eng.query_each([("cost", cost_sql)]).get("cost", "")
                kind = classify(cost)
            if kind in ("schema", "quals"):
                res.add("error", "cost", plat, "cost query", f"{kind}: {cost[:300]}")
            elif kind == "other":
                res.add("warn", "cost", plat, "cost query", f"unexpected error: {cost[:300]}")

            # AI Cloud Analyst schema catalogs vs the real plugin schema.
            catalog_file = SCHEMAS_DIR / f"{plat}_tables.json"
            if catalog_file.exists():
                catalog = json.loads(catalog_file.read_text(encoding="utf-8")).get("tables", {})
                # Releases regenerate the catalogs from the pinned plugins, so a stale
                # repo copy is a warning (refresh it with `compat.py catalogs`), not a failure.
                for table, info in catalog.items():
                    if table not in catalog_cols:
                        res.add("warn", "schemas", plat, table,
                                "catalog table does not exist in the plugin (repo copy is stale; releases regenerate it)")
                        continue
                    missing = sorted(set((info.get("columns") or {}).keys()) - catalog_cols[table])
                    if missing:
                        res.add("warn", "schemas", plat, table,
                                f"catalog columns not in plugin: {', '.join(missing[:10])} (repo copy is stale; releases regenerate it)")
                res.count("schemas", f"{plat}_catalog_tables", len(catalog))

            # Benchmarks.
            for key, mod in mods_cfg.items():
                if isinstance(mod, dict) and mod.get("github_url") and repo_of(mod).split("/")[-1].startswith(f"steampipe-mod-{plat}-"):
                    version = latest_stable_tag(repo_of(mod)) if canary else mod.get("version")
                    run_benchmarks(eng, res, plat, mod, vnorm(version) if version else None)
    finally:
        eng.stop()
    return res


# ─── catalogs ────────────────────────────────────────────────────────────────

def format_catalog(plat: str, versions: Dict[str, str], tables: Dict[str, dict]) -> str:
    """Stable, diff-friendly JSON: one line per column, tables sorted."""
    lines = ["{", f'  "plugin": {json.dumps(plat)},',
             f'  "generated_from": {json.dumps(versions, sort_keys=True)},', '  "tables": {']
    names = sorted(tables)
    for i, name in enumerate(names):
        t = tables[name]
        lines.append(f"    {json.dumps(name)}: {{")
        lines.append(f'      "description": {json.dumps(t["description"], ensure_ascii=False)},')
        lines.append('      "columns": {')
        cols = list(t["columns"].items())
        for j, (col, info) in enumerate(cols):
            sep = "," if j < len(cols) - 1 else ""
            lines.append(f"        {json.dumps(col)}: {json.dumps(info, ensure_ascii=False)}{sep}")
        lines.append("      }")
        lines.append("    }" + ("," if i < len(names) - 1 else ""))
    lines += ["  }", "}", ""]
    return "\n".join(lines)


def run_catalogs(cfg: dict, platforms: List[str], out_dir: Path) -> int:
    """Regenerate app/schemas/<platform>_tables.json from the pinned plugins."""
    p = pins(cfg)
    plugin_pins = {k: str(v) for k, v in (p.get("plugin_versions") or {}).items()}
    eng = Engines(str(p.get("query_engine_version")), str(p.get("compliance_engine_version")))
    eng.install()
    versions: Dict[str, Dict[str, str]] = {}
    for plat in platforms:
        versions[plat] = {"steampipe": eng.steampipe_version}
        for plugin in PLATFORM_PLUGINS[plat]:
            err = eng.install_plugin(plugin, plugin_pins.get(plugin))
            if err:
                print(f"plugin {plugin} install failed: {err}", file=sys.stderr)
                return 1
            versions[plat][plugin] = plugin_pins.get(plugin) or "latest"
    err = eng.start()
    if err:
        print(f"steampipe failed to start: {err}", file=sys.stderr)
        return 1
    try:
        schemas = [pl for plat in platforms for pl in PLATFORM_PLUGINS[plat]]
        failed = eng.wait_ready(schemas)
        if failed:
            print(f"connections not ready: {failed}", file=sys.stderr)
            return 1
        out_dir.mkdir(parents=True, exist_ok=True)
        for plat in platforms:
            tables: Dict[str, dict] = {}
            for plugin in PLATFORM_PLUGINS[plat]:
                tables.update(eng.describe(plugin))
            # Keep hand-written table descriptions (richer, better for search) where the
            # table still exists; columns always come from the plugin.
            current = SCHEMAS_DIR / f"{plat}_tables.json"
            if current.exists():
                for name, info in json.loads(current.read_text(encoding="utf-8")).get("tables", {}).items():
                    curated = (info.get("description") or "").strip()
                    if name in tables and len(curated) > len(tables[name]["description"]):
                        tables[name]["description"] = curated
            path = out_dir / f"{plat}_tables.json"
            path.write_text(format_catalog(plat, versions[plat], tables), encoding="utf-8")
            print(f"{plat}: {len(tables)} tables, {sum(len(t['columns']) for t in tables.values())} columns -> {path}")
    finally:
        eng.stop()
    return 0


# ─── resource types ──────────────────────────────────────────────────────────

RESOURCE_TYPE_OVERRIDES = REPO / "compat" / "resource_types_overrides.json"


def resource_type_file(plat: str, base: Path = SCHEMAS_DIR) -> Path:
    return base / f"{plat}_resource_types.json"


def load_resource_types(plat: str, base: Path = SCHEMAS_DIR) -> Dict[str, str]:
    """Offered discovery resource types {table: description} from the generated file."""
    path = resource_type_file(plat, base)
    return json.loads(path.read_text(encoding="utf-8")).get("resource_types", {}) if path.exists() else {}


def override_reason(table: str, overrides: dict) -> Optional[str]:
    """Why a table is excluded by name (not a resource), or None."""
    if table in (overrides.get("include") or {}):
        return None
    if table in (overrides.get("exclude") or {}):
        return overrides["exclude"][table]
    for rule in overrides.get("exclude_patterns") or []:
        if re.search(rule["pattern"], table):
            return rule["reason"]
    return None


def format_resource_types(plat: str, versions: Dict[str, str], offered: Dict[str, str], excluded: Dict[str, str]) -> str:
    """Stable, diff-friendly JSON: one line per table, sorted."""
    def block(name: str, items: Dict[str, str], last: bool) -> List[str]:
        keys = sorted(items)
        lines = [f'  "{name}": {{']
        for i, k in enumerate(keys):
            lines.append(f"    {json.dumps(k)}: {json.dumps(items[k], ensure_ascii=False)}" + ("," if i < len(keys) - 1 else ""))
        lines.append("  }" + ("" if last else ","))
        return lines
    return "\n".join(["{", f'  "plugin": {json.dumps(plat)},',
                      f'  "generated_from": {json.dumps(versions, sort_keys=True)},',
                      *block("resource_types", offered, False), *block("excluded", excluded, True), "}", ""])


def run_resource_types(cfg: dict, platforms: List[str], out_dir: Path) -> int:
    """Generate app/schemas/<platform>_resource_types.json: every plugin table that can be
    listed account-wide (tested with dummy credentials), minus tables that aren't resources."""
    sys.path.insert(0, str(REPO))
    from app import discovery_query

    overrides = json.loads(RESOURCE_TYPE_OVERRIDES.read_text(encoding="utf-8"))
    bundle = load_bundle(BUNDLE_IMAGE_FILE)
    p = pins(cfg)
    plugin_pins = {k: str(v) for k, v in ((bundle or {}).get("plugins") or p.get("plugin_versions") or {}).items()}
    eng = Engines(str((bundle or {}).get("steampipe") or p.get("query_engine_version")),
                  str((bundle or {}).get("powerpipe") or p.get("compliance_engine_version")))
    eng.install()
    for plat in platforms:
        err = eng.install_plugin(plat, plugin_pins.get(plat))
        if err:
            print(f"plugin {plat}: {err}", file=sys.stderr)
            return 1
    if eng.start():
        print("steampipe failed to start", file=sys.stderr)
        return 1
    try:
        failed = eng.wait_ready(platforms)
        if failed:
            print(f"connections not ready: {failed}", file=sys.stderr)
            return 1
        out_dir.mkdir(parents=True, exist_ok=True)
        for plat in platforms:
            tables = eng.describe(plat)  # discovery covers the cloud's own plugin (not azuread)
            offered: Dict[str, str] = {}
            excluded: Dict[str, str] = {}
            to_test = []
            for name in sorted(tables):
                reason = override_reason(name, overrides)
                if reason:
                    excluded[name] = reason
                else:
                    to_test.append(name)
            queries = [(t, f"SELECT * FROM {discovery_query.build_table_select(plat, t)} AS q LIMIT 1") for t in to_test]
            for table, msg in eng.query_each(queries).items():
                kind = classify(msg)
                if "deprecated" in msg.lower():
                    excluded[table] = "deprecated by the plugin"
                elif kind == "quals":
                    excluded[table] = "needs required filters (can't be listed account-wide)"
                elif kind == "schema":
                    excluded[table] = f"query error: {msg[:120]}"
                else:  # auth error (expected with dummy credentials), ok, or a plugin quirk
                    offered[table] = tables[table]["description"] or table
            versions = {"steampipe": eng.steampipe_version, plat: plugin_pins.get(plat) or "latest"}
            path = resource_type_file(plat, out_dir)
            path.write_text(format_resource_types(plat, versions, offered, excluded), encoding="utf-8")
            print(f"{plat}: {len(offered)} offered, {len(excluded)} excluded -> {path}")
    finally:
        eng.stop()
    return 0


# ─── report ──────────────────────────────────────────────────────────────────

ICON = {"error": "❌", "warn": "⚠️", "info": "ℹ️"}


def to_markdown(results: List[dict]) -> str:
    lines = ["# Qubiva compatibility check", ""]
    for r in results:
        errors = [f for f in r["findings"] if f["level"] == "error"]
        status = "❌ FAIL" if errors else "✅ PASS"
        lines += [f"## {r['mode']} — {status}", "", f"_Started {r['started']}_", ""]
        if r.get("versions"):
            lines.append("Versions: " + ", ".join(f"`{k}={v}`" for k, v in r["versions"].items()))
            lines.append("")
        if r.get("stats"):
            for area, s in r["stats"].items():
                lines.append(f"- **{area}**: " + ", ".join(f"{k}={v}" for k, v in s.items()))
            lines.append("")
        for level in ("error", "warn", "info"):
            items = [f for f in r["findings"] if f["level"] == level]
            if not items:
                continue
            lines += [f"### {ICON[level]} {level} ({len(items)})", "", "| area | cloud | item | detail |", "|---|---|---|---|"]
            for f in items[:200]:
                detail = f["message"].replace("|", "\\|").replace("\n", " ")
                lines.append(f"| {f['area']} | {f['platform']} | `{f['item']}` | {detail} |")
            if len(items) > 200:
                lines.append(f"| … | | | {len(items) - 200} more |")
            lines.append("")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("static", "runtime"):
        s = sub.add_parser(name)
        s.add_argument("--config", default=str(DEFAULT_CONFIG))
        s.add_argument("--json", help="write results JSON here")
        s.add_argument("--md", help="write a Markdown report here")
        if name == "static":
            s.add_argument("--upstream", action="store_true", help="also report newer upstream versions")
        else:
            s.add_argument("--platform", default=",".join(PLATFORMS))
            s.add_argument("--canary", action="store_true", help="use the latest upstream versions instead of the pins")
    r = sub.add_parser("report")
    r.add_argument("inputs", nargs="+")
    r.add_argument("--md", required=True)
    c = sub.add_parser("catalogs", help="regenerate the AI Cloud Analyst catalogs from the pinned plugins")
    c.add_argument("--config", default=str(DEFAULT_CONFIG))
    c.add_argument("--platform", default=",".join(PLATFORMS))
    c.add_argument("--out-dir", default=str(SCHEMAS_DIR))
    rt = sub.add_parser("resource-types", help="regenerate the offered discovery resource types from the plugins")
    rt.add_argument("--config", default=str(DEFAULT_CONFIG))
    rt.add_argument("--platform", default=",".join(PLATFORMS))
    rt.add_argument("--out-dir", default=str(SCHEMAS_DIR))
    args = ap.parse_args()

    if args.cmd in ("catalogs", "resource-types"):
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        run = run_catalogs if args.cmd == "catalogs" else run_resource_types
        return run(cfg, [p.strip() for p in args.platform.split(",") if p.strip()], Path(args.out_dir))

    if args.cmd == "report":
        results = [json.loads(Path(f).read_text(encoding="utf-8")) for f in args.inputs if Path(f).exists()]
        Path(args.md).write_text(to_markdown(results), encoding="utf-8")
        return 1 if any(f["level"] == "error" for r in results if not r["mode"].endswith("canary") for f in r["findings"]) else 0

    cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    if args.cmd == "static":
        res = run_static(cfg, args.upstream)
    else:
        if not shutil.which("git"):
            print("git is required", file=sys.stderr)
            return 2
        res = run_runtime(cfg, [p.strip() for p in args.platform.split(",") if p.strip()], args.canary)

    data = asdict(res)
    if args.json:
        Path(args.json).write_text(json.dumps(data, indent=2), encoding="utf-8")
    md = to_markdown([data])
    if args.md:
        Path(args.md).write_text(md, encoding="utf-8")
    print(md)
    return 1 if res.errors else 0


if __name__ == "__main__":
    sys.exit(main())
