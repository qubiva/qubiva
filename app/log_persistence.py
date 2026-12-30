"""
Log persistence service using Loki for runner job log storage and retrieval.

Supports per-job-type configurable retention with automatic cleanup.
Job types: terraform, discovery (each with independent retention period).
"""
import asyncio
import logging
import os
import time
import httpx
from datetime import datetime, timezone, timedelta
from typing import Optional

logger = logging.getLogger('uvicorn.error')


# Map request_type values (from MongoDB) to job_type categories for retention
REQUEST_TYPE_TO_JOB_TYPE = {
    'terraform_run': 'terraform',
    'query_run': 'discovery',
    'discovery_run': 'discovery',
    'benchmark_run': 'discovery',
}

# The MongoDB copy of a run's log (requests.partial_logs) keeps at most this many characters,
# the end of the log. A copy shorter than this is the whole log; one this long may be cut.
PARTIAL_LOGS_MAX_CHARS = 512000


def tail_for_partial_logs(text: str) -> str:
    """The part of a log stored in requests.partial_logs."""
    return text[-PARTIAL_LOGS_MAX_CHARS:] if len(text) > PARTIAL_LOGS_MAX_CHARS else text


def partial_logs_is_whole(text: str) -> bool:
    """True when a stored partial_logs copy cannot have been cut."""
    return len(text or "") < PARTIAL_LOGS_MAX_CHARS


DEFAULT_RETENTION_DAYS = {
    'terraform': 90,
    'discovery': 30,
    'default': 30,
}


class LogPersistenceService:
    """
    Manages log storage in Loki for runner job logs.

    Push: Store pod logs after job completes/fails
    Query: Retrieve historical logs by request_id
    Retention: Periodic cleanup based on per-type config
    """

    def __init__(self, config_manager=None):
        self.loki_url = os.environ.get(
            'LOKI_URL', 'http://loki.qubiva.svc.cluster.local:3100'
        )
        self.config_manager = config_manager
        self._client = None

    def _get_client(self):
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    def get_retention_days(self, job_type: str) -> int:
        """Get retention days for a specific job type.

        Resolution order:
        1. Environment variable: LOG_RETENTION_DAYS_TERRAFORM, etc.
        2. app_config.json: system.log_retention.terraform, etc.
        3. Built-in defaults
        """
        # 1. Check env var: LOG_RETENTION_DAYS_TERRAFORM
        env_key = f"LOG_RETENTION_DAYS_{job_type.upper()}"
        env_val = os.environ.get(env_key)
        if env_val:
            try:
                return int(env_val)
            except ValueError:
                pass

        # 2. Check app_config
        if self.config_manager:
            try:
                system_config = self.config_manager.get_config('system')
                retention = system_config.get('log_retention', {})
                if job_type in retention:
                    return int(retention[job_type])
                if 'default' in retention:
                    return int(retention['default'])
            except Exception:
                pass

        # 3. Built-in defaults
        return DEFAULT_RETENTION_DAYS.get(job_type, DEFAULT_RETENTION_DAYS['default'])

    def get_all_retention_config(self) -> dict:
        """Return retention config for all job types. Used by UI/API."""
        return {
            jt: self.get_retention_days(jt)
            for jt in ['terraform', 'discovery']
        }

    @staticmethod
    def resolve_job_type(request_type: str) -> str:
        """Map a request_type (from MongoDB) to a job_type category."""
        return REQUEST_TYPE_TO_JOB_TYPE.get(request_type, 'default')

    async def push_logs(self, request_id: str, job_type: str, project_name: str,
                        log_text: str, timestamp_ns: Optional[int] = None,
                        phase: Optional[str] = None) -> bool:
        """Push log text to Loki with structured labels.

        phase ("plan" / "apply") marks which pod of a two-phase Terraform run the
        lines came from, so the log viewer can head each part correctly.
        """
        if not log_text or not log_text.strip():
            logger.debug(f"No logs to push for request {request_id}")
            return False

        if timestamp_ns is None:
            timestamp_ns = int(time.time() * 1e9)

        labels = {
            "app": "qubiva",
            "job_type": job_type,
            "request_id": request_id,
            "project": project_name,
        }
        if phase:
            labels["phase"] = phase
        payload = {
            "streams": [
                {
                    "stream": labels,
                    "values": []
                }
            ]
        }

        lines = log_text.split('\n')
        for i, line in enumerate(lines):
            if line.strip():
                line_ts = str(timestamp_ns + i)
                payload["streams"][0]["values"].append([line_ts, line])

        if not payload["streams"][0]["values"]:
            return False

        try:
            client = self._get_client()
            resp = await client.post(
                f"{self.loki_url}/loki/api/v1/push",
                json=payload,
                headers={"Content-Type": "application/json"}
            )
            if resp.status_code in (200, 204):
                logger.info(f"Pushed {len(payload['streams'][0]['values'])} log lines to Loki for request {request_id}")
                return True
            else:
                logger.error(f"Loki push failed ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            logger.error(f"Failed to push logs to Loki for {request_id}: {e}")
            return False

    # Loki caps one query at 5000 entries by default; read in pages of this size.
    PAGE_SIZE = 5000
    # Safety stop for a runaway log (well beyond the 50,000 lines read from a pod).
    MAX_LINES = 200000
    # Pauses before retrying a failed page (so three tries in all).
    RETRY_DELAYS = (0.5, 1.5)

    class Refused(Exception):
        """Loki answered but refused the query (4xx), e.g. a time range longer than its
        max_query_length. Not the store failing: retrying won't help, and nothing is lost."""

    async def _query_page(self, client, request_id: str, start_ns: int, end_ns: int):
        """One Loki page: (timestamp_ns, line, phase) tuples in time order, None when the store
        failed (5xx, so it may work on a retry), or Refused when Loki refused the query (4xx)."""
        params = {
            "query": f'{{app="qubiva", request_id="{request_id}"}}',
            "direction": "forward",
            "limit": self.PAGE_SIZE,
            "start": str(start_ns),
            "end": str(end_ns),
        }
        resp = await client.get(f"{self.loki_url}/loki/api/v1/query_range", params=params)
        if 400 <= resp.status_code < 500:
            raise self.Refused(f"{resp.status_code}: {resp.text[:200]}")
        if resp.status_code != 200:
            logger.warning(f"Loki query failed ({resp.status_code}): {resp.text[:200]}")
            return None
        rows = []
        for stream in resp.json().get("data", {}).get("result", []):
            phase = (stream.get("stream") or {}).get("phase")
            for ts, line in stream.get("values", []):
                rows.append((int(ts), line, phase))
        rows.sort(key=lambda r: r[0])
        return rows

    async def _query_page_retrying(self, client, request_id: str, start_ns: int, end_ns: int):
        """One page, retried on an error or timeout. Rows ([] = nothing in the range), or
        None when every try failed. A failure is never taken for the end of the log."""
        for attempt in range(len(self.RETRY_DELAYS) + 1):
            try:
                page = await self._query_page(client, request_id, start_ns, end_ns)
            except self.Refused:
                raise
            except Exception as e:
                logger.warning(f"Loki query error for {request_id}: {e}")
                page = None
            if page is not None:
                return page
            if attempt < len(self.RETRY_DELAYS):
                await asyncio.sleep(self.RETRY_DELAYS[attempt])
        return None

    async def read_log_entries(self, request_id: str):
        """All stored lines of a run, in order, as (timestamp_ns, line, phase), and whether
        that is the whole log: (rows, complete).

        Reads page by page (a single query stops at 5000 lines), trying the last 7 days
        first (fast), then wider. complete is False when a page still failed after its
        retries, or the log hit MAX_LINES; rows are then only the start of the log.
        """
        try:
            client = self._get_client()
            end_ns = int(datetime.now(timezone.utc).timestamp() * 1e9)
            failed = False
            for days_back in (7, 30, 91):  # Loki refuses one query longer than its max_query_length
                start_ns = end_ns - int(days_back * 86400 * 1e9)
                try:
                    page = await self._query_page_retrying(client, request_id, start_ns, end_ns)
                except self.Refused as e:
                    # this Loki won't search that far back: the narrower ranges were all it holds
                    logger.info(f"Loki refused a {days_back}-day search for {request_id} ({e}); not searching further")
                    break
                if page is None:
                    failed = True
                    continue  # try a wider range; if all fail, nothing is known
                if not page:
                    continue
                rows = list(page)
                while len(page) >= self.PAGE_SIZE:
                    if len(rows) >= self.MAX_LINES:
                        return rows, False
                    try:
                        page = await self._query_page_retrying(client, request_id, rows[-1][0] + 1, end_ns)
                    except self.Refused:
                        page = None
                    if page is None:
                        logger.warning(f"Loki failed part way through the log of {request_id}: "
                                       f"read {len(rows)} lines, the rest is missing")
                        return rows, False
                    rows.extend(page)
                return rows, True
            return [], not failed
        except Exception as e:
            logger.error(f"Failed to query logs from Loki for {request_id}: {e}")
            return [], False

    async def query_log_entries(self, request_id: str) -> list:
        """All stored lines of a run, in order, as (timestamp_ns, line, phase)."""
        return (await self.read_log_entries(request_id))[0]

    @staticmethod
    def _blocks(rows) -> list:
        blocks = []
        for _, line, phase in rows:
            if blocks and blocks[-1]["phase"] == phase:
                blocks[-1]["lines"].append(line)
            else:
                blocks.append({"phase": phase, "lines": [line]})
        return blocks

    async def read_log_blocks(self, request_id: str):
        """(blocks, complete): stored lines grouped by phase, in order, and whether that is
        the whole log. Blocks: [{"phase": "plan"|"apply"|None, "lines": [...]}]."""
        rows, complete = await self.read_log_entries(request_id)
        return self._blocks(rows), complete

    async def query_log_blocks(self, request_id: str) -> list:
        """Stored lines grouped by phase, in order: [{"phase": "plan"|"apply"|None, "lines": [...]}]."""
        return (await self.read_log_blocks(request_id))[0]

    async def query_logs(self, request_id: str) -> Optional[str]:
        """Full stored log text of a run (all phases, in order), or None."""
        rows = await self.query_log_entries(request_id)
        return '\n'.join(line for _, line, _ in rows) if rows else None

    async def delete_old_logs(self, job_type: str, retention_days: int) -> bool:
        """Delete logs older than retention_days for a specific job type using Loki Delete API."""
        try:
            client = self._get_client()
            cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)

            # Delete all logs older than cutoff (from epoch start to cutoff)
            params = {
                "query": f'{{app="qubiva", job_type="{job_type}"}}',
                "start": "2020-01-01T00:00:00Z",
                "end": cutoff.strftime("%Y-%m-%dT%H:%M:%SZ"),
            }

            resp = await client.post(
                f"{self.loki_url}/loki/api/v1/delete",
                params=params,
            )

            if resp.status_code in (200, 204):
                logger.info(f"Scheduled deletion of {job_type} logs older than {retention_days} days")
                return True
            else:
                logger.warning(f"Loki delete request failed ({resp.status_code}): {resp.text}")
                return False
        except Exception as e:
            logger.error(f"Failed to delete old {job_type} logs: {e}")
            return False

    async def enforce_retention(self):
        """Run retention enforcement for all job types. Called by scheduler daily."""
        job_types = ['terraform', 'discovery']
        for job_type in job_types:
            days = self.get_retention_days(job_type)
            await self.delete_old_logs(job_type, days)
            logger.info(f"Retention enforced for {job_type}: {days} days")

    async def is_available(self) -> bool:
        """Check if Loki is reachable."""
        try:
            client = self._get_client()
            resp = await client.get(f"{self.loki_url}/ready", timeout=5.0)
            return resp.status_code == 200
        except Exception:
            return False

    async def close(self):
        """Close HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None
