#!/usr/bin/env python3
"""
Runs discovery one resource type at a time against the local Steampipe service,
so a single failing table (missing permission, throttling, a table that needs
filters) no longer fails the whole discovery.

  run_discovery.py <queries.json> <out.json> [--workers N] [--timeout SECONDS]

queries.json: [{"resource_type": "...", "sql": "..."}, ...]
out.json:     {"columns": [...], "rows": [...], "failed": [{"resource_type", "error"}]}
              — same "columns"/"rows" shape as `steampipe query --output json`,
              plus the list of resource types that failed.
Exit code 0 when at least one resource type succeeded (or none were requested),
2 when every resource type failed.
"""
import argparse
import json
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg

COLUMNS = ["resource_type", "resource_id", "resource_name", "region", "tags", "account_id"]


def db_password(sp: str) -> str:
    out = subprocess.run([sp, "service", "status", "--show-password"], capture_output=True, text=True, timeout=60)
    m = re.search(r"Password:\s*(\S+)", out.stdout)
    if not m:
        raise RuntimeError(f"could not read the query engine password: {out.stdout or out.stderr}")
    return m.group(1)


def connect(password: str):
    return psycopg.connect(host="127.0.0.1", port=9193, dbname="steampipe", user="steampipe",
                           password=password, autocommit=True, connect_timeout=30)


def wait_for_connections(password: str, timeout: int = 600) -> None:
    """Plugin connections load in the background after `service start`; unlike
    `steampipe query`, a plain Postgres client does not wait for them."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with connect(password) as conn, conn.cursor() as cur:
                cur.execute("SELECT name, state FROM steampipe_connection")
                pending = [n for n, s in cur.fetchall() if s not in ("ready", "error", "disabled")]
            if not pending:
                return
            print(f"Waiting for connections to load: {', '.join(pending)}", flush=True)
        except psycopg.errors.UndefinedTable:
            return  # engine without connection state: nothing to wait for
        except Exception as e:  # noqa: BLE001 — database still starting
            print(f"Waiting for the query engine: {str(e).strip()[:200]}", flush=True)
        time.sleep(5)
    print(f"Connections still loading after {timeout}s; continuing", flush=True)


def run_one(password: str, item: dict, timeout: int):
    try:
        with connect(password) as conn, conn.cursor() as cur:
            cur.execute(f"SET statement_timeout = '{int(timeout)}s'")
            cur.execute(item["sql"])
            names = [d.name for d in cur.description]
            return [dict(zip(names, row)) for row in cur.fetchall()], None
    except Exception as e:  # noqa: BLE001 — every failure is recorded, none is fatal
        msg = (str(e).strip().splitlines() or [type(e).__name__])[0]
        return [], msg[:500]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("queries")
    ap.add_argument("out")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=600, help="per resource type, seconds")
    ap.add_argument("--sp", default="sp", help="query engine binary (runner.sh installs it as 'sp')")
    args = ap.parse_args()

    with open(args.queries, encoding="utf-8") as f:
        items = json.load(f)
    password = db_password(args.sp) if items else ""
    if items:
        wait_for_connections(password)

    rows, failed = [], []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for item, (got, err) in zip(items, pool.map(lambda i: run_one(password, i, args.timeout), items)):
            if err:
                failed.append({"resource_type": item["resource_type"], "error": err})
                print(f"  {item['resource_type']}: FAILED — {err[:200]}", flush=True)
            else:
                rows.extend(got)

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"columns": [{"name": c} for c in COLUMNS], "rows": rows, "failed": failed}, f, default=str)
    print(f"Discovered {len(rows)} resources from {len(items) - len(failed)}/{len(items)} resource types "
          f"({len(failed)} failed)", flush=True)
    return 2 if items and len(failed) == len(items) else 0


if __name__ == "__main__":
    sys.exit(main())
