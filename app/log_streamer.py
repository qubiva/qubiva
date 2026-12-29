import asyncio
import logging
import os
from typing import Optional
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect
from kubernetes_asyncio import client as k8s_client, config as k8s_config

from app.log_persistence import partial_logs_is_whole

logger = logging.getLogger('uvicorn.error')
logger.setLevel(logging.DEBUG)

# States after which a run's pods are done: show the stored log once and stop.
FINISHED_STATES = {
    "completed", "benchmark succeeded", "benchmark failed", "execution failed", "failed",
    "timed out", "cancelled", "rejected", "approval_timed_out",
}

# Stored logs are sent in chunks of lines (joined by "\n") rather than one message per line.
CHUNK_LINES = 500

PHASE_HEADINGS = {"plan": "--- Plan phase ---", "apply": "--- Apply phase ---"}

# Said before and after a stored log that is not the whole log, and instead of one that
# could not be read at all. Never shown as if it were complete.
CUT_BY_STORE = ("This log is incomplete: the log store failed while it was being read. "
                "Showing the first {n} lines. Try again in a minute.")
CUT_TAIL_ONLY = "This log is incomplete: only its end is stored. Showing the last {n} lines."
UNREADABLE = "Could not read this run's stored log: the log store is not responding. Try again in a minute."


class CloudWatchLogStreamer:
    """
    Log streamer using Kubernetes pod logs instead of CloudWatch.
    Keeps the same class name for backward compatibility.
    """

    def __init__(self, db_manager, log_persistence=None):
        self.db_manager = db_manager
        self.log_persistence = log_persistence
        self.max_retries = 12
        self.retry_delay = 5
        self.namespace = os.getenv('K8S_NAMESPACE', 'default')
        self._k8s_initialized = False
        self._k8s_cfg = None  # fixed Configuration for in-cluster auth workaround

    async def _read_persisted(self, request_id: str):
        """Stored log as (blocks, problem). blocks: [{"phase": "plan"|"apply"|None, "lines": [...]}],
        in order. problem: None when the blocks are the whole log, otherwise what to tell
        the reader (incomplete, or unreadable when there are no blocks).

        Loki first. The MongoDB partial_logs copy is written at once (Loki has an indexing
        delay) and works without Loki, but keeps only the end of a long log: it replaces a
        Loki read only when Loki has nothing, or when Loki's read broke off and the copy is
        provably whole and at least as long.
        """
        blocks, complete = [], True
        if self.log_persistence:
            try:
                if hasattr(self.log_persistence, "read_log_blocks"):
                    blocks, complete = await self.log_persistence.read_log_blocks(request_id)
                else:
                    blocks = await self.log_persistence.query_log_blocks(request_id)
            except Exception as e:
                logger.warning(f"Failed to query persisted logs for {request_id}: {e}")
                blocks, complete = [], False
        if blocks and complete:
            return blocks, None

        copy = None
        try:
            doc = await self.db_manager.find_document("requests", {"request_id": request_id})
            copy = (doc or {}).get("partial_logs") or None
        except Exception as e:
            logger.warning(f"Failed to query partial_logs from MongoDB for {request_id}: {e}")
        copy_lines = copy.split('\n') if copy else []
        copy_whole = bool(copy) and partial_logs_is_whole(copy)

        if blocks:  # Loki broke off part way
            loki_count = sum(len(b["lines"]) for b in blocks)
            if copy_whole and len(copy_lines) >= loki_count:
                return [{"phase": None, "lines": copy_lines}], None
            return blocks, CUT_BY_STORE.format(n=f"{loki_count:,}")
        if copy:
            tail_note = None if copy_whole else CUT_TAIL_ONLY.format(n=f"{len(copy_lines):,}")
            return [{"phase": None, "lines": copy_lines}], tail_note
        return [], (None if complete else UNREADABLE)

    async def _query_persisted_blocks(self, request_id: str) -> list:
        """Stored logs as [{"phase": "plan"|"apply"|None, "lines": [...]}], in order."""
        return (await self._read_persisted(request_id))[0]

    async def _query_persisted_logs(self, request_id: str) -> Optional[str]:
        """Full stored log text (all phases, in order), or None. A log that is not complete
        starts and ends with a line saying so; one that could not be read is that line alone."""
        blocks, problem = await self._read_persisted(request_id)
        lines = [line for b in blocks for line in b["lines"]]
        if problem:
            note = f"Qubiva: > {problem}"
            return '\n'.join([note] + lines + [note]) if lines else note
        return '\n'.join(lines) if lines else None

    @staticmethod
    def _expand(lines):
        """Drop blank lines and unpack bytes-repr blobs stored by older code (b'...\\n...')."""
        for line in lines:
            if not line:
                continue
            if line.startswith("b'") or line.startswith('b"'):
                try:
                    import ast
                    raw = ast.literal_eval(line)
                    if isinstance(raw, bytes):
                        yield from (r for r in raw.decode('utf-8', errors='replace').split('\n') if r)
                        continue
                except Exception:
                    pass
            yield line

    async def _send_lines(self, websocket: WebSocket, lines) -> int:
        """Send lines in chunks (one WebSocket message per CHUNK_LINES lines). Returns lines sent."""
        sent, chunk = 0, []
        for line in lines:
            chunk.append(line)
            if len(chunk) >= CHUNK_LINES:
                await websocket.send_text('\n'.join(chunk))
                sent += len(chunk)
                chunk = []
        if chunk:
            await websocket.send_text('\n'.join(chunk))
            sent += len(chunk)
        return sent

    async def _stream_persisted_logs(self, websocket: WebSocket, request_id: str,
                                     skip_lines: int = 0) -> int:
        """Send the stored log once, with phase headings when it has more than one phase.

        skip_lines: lines the viewer already received (e.g. the plan phase replayed
        before following the apply pod), so they are not sent twice.
        Returns the number of log lines sent (0 = nothing stored).
        """
        return (await self._send_persisted(websocket, request_id, skip_lines))[0]

    async def _send_persisted(self, websocket: WebSocket, request_id: str, skip_lines: int = 0):
        """(lines sent, told): as _stream_persisted_logs; told is True when the reader was
        already told why there is nothing (the store could not be read).
        An incomplete log is said to be so before its lines and again after them."""
        try:
            blocks, problem = await self._read_persisted(request_id)
            blocks = [{"phase": b["phase"], "lines": list(self._expand(b["lines"]))} for b in blocks]
            blocks = [b for b in blocks if b["lines"]]
            if not blocks:
                if problem:
                    await self.send_info_message(websocket, problem)
                return 0, bool(problem)
            if problem:
                await self.send_info_message(websocket, problem)
            headed = len({b["phase"] for b in blocks if b["phase"]}) > 1
            sent = 0
            for block in blocks:
                lines = block["lines"]
                if skip_lines:
                    drop = min(skip_lines, len(lines))
                    lines, skip_lines = lines[drop:], skip_lines - drop
                    if not lines:
                        continue
                    headed_now = headed and drop == 0
                else:
                    headed_now = headed
                if headed_now and block["phase"] in PHASE_HEADINGS:
                    await self.send_info_message(websocket, PHASE_HEADINGS[block["phase"]])
                sent += await self._send_lines(websocket, lines)
            if problem:
                await self.send_info_message(websocket, problem)   # the viewer opens at the end
            return sent, False
        except Exception as e:
            logger.warning(f"Failed to stream persisted logs for {request_id}: {e}")
            return 0, False

    async def get_full_logs(self, request_id: str) -> Optional[str]:
        """Return full logs for a request: the stored log for finished runs (all
        phases), otherwise the live pod (if any) or persisted storage."""
        doc = await self.db_manager.find_document("requests", {"request_id": request_id})
        if (doc or {}).get("state") in FINISHED_STATES:
            stored = await self._query_persisted_logs(request_id)
            if stored:
                return stored
        try:
            await self._ensure_k8s_client()
        except Exception:
            return await self._query_persisted_logs(request_id)

        pod_name, container_name = await self.get_log_stream_details(request_id)
        if pod_name:
            _api = k8s_client.ApiClient(configuration=self._k8s_cfg) if self._k8s_cfg else k8s_client.ApiClient()
            v1 = k8s_client.CoreV1Api(api_client=_api)
            try:
                kwargs = {
                    'name': pod_name,
                    'namespace': self.namespace,
                    'follow': False,
                    'tail_lines': 50000,
                }
                if container_name:
                    kwargs['container'] = container_name

                log_text = await v1.read_namespaced_pod_log(**kwargs)
                if log_text:
                    return log_text
            except Exception:
                # Pod may be gone; fall back to persisted logs.
                pass
            finally:
                try:
                    await v1.api_client.close()
                except Exception:
                    pass

        return await self._query_persisted_logs(request_id)

    async def _ensure_k8s_client(self):
        """Lazy-initialize K8s client"""
        if not self._k8s_initialized:
            try:
                try:
                    k8s_config.load_incluster_config()
                except k8s_config.ConfigException:
                    await k8s_config.load_kube_config()
                # kubernetes-python-client v29+ bug: auth_settings() checks
                # api_key['BearerToken'] but load_incluster_config() writes
                # api_key['authorization'], so no auth header is sent (system:anonymous).
                # Fix: wrap the refresh hook to keep both keys in sync.
                cfg = k8s_client.Configuration.get_default_copy()
                if 'authorization' in cfg.api_key and 'BearerToken' not in cfg.api_key:
                    orig_hook = cfg.refresh_api_key_hook

                    def _make_hook(h):
                        def _hook(c):
                            if h:
                                h(c)
                            if 'authorization' in c.api_key:
                                c.api_key['BearerToken'] = c.api_key['authorization']
                        return _hook
                    cfg.refresh_api_key_hook = _make_hook(orig_hook)
                    cfg.refresh_api_key_hook(cfg)
                self._k8s_cfg = cfg
                self._k8s_initialized = True
            except k8s_config.ConfigException:
                logger.warning("No Kubernetes config found — live log streaming disabled")
                self._k8s_initialized = False

    async def get_log_stream_details(self, request_id):
        """Get pod name and container name from request document"""
        document = await self.db_manager.find_document("requests", {"request_id": request_id})
        if document and "logs" in document and document["logs"]:
            # Format: "pod_name:container_name" or just "pod_name"
            parts = document["logs"].split(":")
            pod_name = parts[0]
            container_name = parts[1] if len(parts) > 1 else None
            return pod_name, container_name
        return None, None

    async def _wait_for_container(self, v1, pod_name: str, container_name: Optional[str], websocket: WebSocket,
                                  timeout: float = 300, interval: float = 1.0):
        """Wait until the pod's container is running or finished, so following its log works.

        Returns at once if it already is; also returns when the container is stuck
        (e.g. image pull errors) or the pod is gone — the follow then reports why.
        """
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        told = False
        while True:
            try:
                pod = await v1.read_namespaced_pod(name=pod_name, namespace=self.namespace)
            except Exception:
                return  # pod gone or API error: let the follow handle it
            statuses = (pod.status and pod.status.container_statuses) or []
            status = next((s for s in statuses if not container_name or s.name == container_name),
                          statuses[0] if statuses else None)
            state = status.state if status else None
            if state and (state.running or state.terminated):
                return
            waiting = state.waiting if state else None
            if waiting and waiting.reason and waiting.reason not in ("ContainerCreating", "PodInitializing"):
                return  # e.g. ErrImagePull, CrashLoopBackOff
            if (pod.status and pod.status.phase) in ("Succeeded", "Failed") or loop.time() > deadline:
                return
            if not told:
                await self.send_info_message(websocket, "Waiting for the runner to start...")
                told = True
            await asyncio.sleep(interval)

    async def send_info_message(self, websocket: WebSocket, message: str):
        await websocket.send_text(f"Qubiva: > {message}")

    async def _finish_from_storage(self, websocket: WebSocket, request_id: str, state: str,
                                   skip_lines: int = 0):
        """A finished run: send the stored log once (no pod), then close."""
        sent, told = await self._send_persisted(websocket, request_id, skip_lines=skip_lines)
        if not sent and not skip_lines and not told:
            await self.send_info_message(websocket, "No stored logs were found for this run.")
        await self.send_info_message(websocket, f"Run {state}.")
        await websocket.close(code=1000)

    async def stream_logs(self, websocket: WebSocket, request_id: str):
        try:
            doc = await self.db_manager.find_document("requests", {"request_id": request_id})
            state = (doc or {}).get("state", "")

            # Finished run (any outcome): its pods are done, so the stored log is the
            # complete record. Send it once and stop — never also replay a pod.
            if state in FINISHED_STATES:
                await self._finish_from_storage(websocket, request_id, state)
                return

            await self._ensure_k8s_client()

            # Two-phase run (plan → approval → apply) with the apply still running:
            # replay the stored plan phase, then follow the apply pod live.
            replayed = 0
            if doc and doc.get("plan_logs"):
                await self.send_info_message(websocket, PHASE_HEADINGS["plan"])
                replayed = await self._stream_persisted_logs(websocket, request_id)
                await self.send_info_message(websocket, PHASE_HEADINGS["apply"])

            # If the run is queued, wait for it to leave that state before
            # attempting pod log streaming — no point retrying for a pod that
            # hasn't been scheduled yet.
            while True:
                current_doc = await self.db_manager.find_document("requests", {"request_id": request_id})
                current_state = (current_doc or {}).get("state", "")
                if current_state != "queued":
                    break
                await self.send_info_message(websocket, "Run is queued — waiting for workspace to become available...")
                await asyncio.sleep(5)

            # If already in a terminal state, show any persisted logs then exit.
            # This path is hit both when a queued run is cancelled before starting
            # AND when the page is refreshed for an already-finished run.
            # We try Loki first then fall back to the MongoDB partial_logs field
            # so logs are visible even in environments without a Loki instance.
            current_doc = await self.db_manager.find_document("requests", {"request_id": request_id})
            current_state = (current_doc or {}).get("state", "")
            if current_state in FINISHED_STATES:
                await self._finish_from_storage(websocket, request_id, current_state, skip_lines=replayed)
                return

            pod_name, container_name = None, None
            for attempt in range(self.max_retries):
                pod_name, container_name = await self.get_log_stream_details(request_id)
                if pod_name:
                    await self.send_info_message(websocket, f"Connected to pod logs: {pod_name}")
                    break

                if attempt < self.max_retries - 1:
                    await self.send_info_message(websocket, f"Logs are not ready. Retrying in {self.retry_delay} seconds... (Attempt {attempt + 1}/{self.max_retries})")
                    await asyncio.sleep(self.retry_delay)
                else:
                    streamed = await self._stream_persisted_logs(websocket, request_id, skip_lines=replayed)
                    if streamed:
                        await self.send_info_message(websocket, "Log streaming completed.")
                        await websocket.close(code=1000)
                        return

                    await self.send_info_message(websocket, "Logs are not available after multiple retries. Please refresh the page or try again later.")
                    return

            # Stream logs from Kubernetes pod
            _api = k8s_client.ApiClient(configuration=self._k8s_cfg) if self._k8s_cfg else k8s_client.ApiClient()
            v1 = k8s_client.CoreV1Api(api_client=_api)
            # A follow request made while the container is still being created can stay
            # silent until the container exits, so the live tail would show nothing.
            await self._wait_for_container(v1, pod_name, container_name, websocket)
            try:
                kwargs = {
                    'name': pod_name,
                    'namespace': self.namespace,
                    'follow': True,
                    '_preload_content': False,
                }
                if container_name:
                    kwargs['container'] = container_name

                resp = await v1.read_namespaced_pod_log(**kwargs)

                # Check HTTP status — with _preload_content=False, a 404
                # returns the error JSON as stream content instead of raising.
                resp_status = getattr(resp, 'status', 200)
                if resp_status >= 400:
                    raise k8s_client.ApiException(status=resp_status, reason="Pod not found")

                async for line in resp.content:
                    if isinstance(line, bytes):
                        line = line.decode('utf-8')
                    line = line.rstrip('\n')
                    if line:
                        # Safety net: detect K8s error JSON that slipped through
                        if line.startswith('{"kind":"Status"') and '"NotFound"' in line:
                            raise k8s_client.ApiException(status=404, reason="Pod not found")
                        await websocket.send_text(line)

            except Exception as e:
                error_str = str(e)
                if 'not found' in error_str.lower() or '404' in error_str:
                    # Pod has been cleaned up — try persisted logs from Loki
                    streamed = await self._stream_persisted_logs(websocket, request_id, skip_lines=replayed)
                    if not streamed:
                        await self.send_info_message(websocket, "Pod has been cleaned up and no persisted logs found in Loki.")
                elif 'waiting to start' in error_str.lower() or 'is not ready' in error_str.lower():
                    await self.send_info_message(websocket, f"Container is starting up. Details: {error_str}")
                else:
                    await self.send_info_message(websocket, f"Error streaming logs: {error_str}")

            await self.send_info_message(websocket, "Log streaming completed.")
            await websocket.close(code=1000)
            await v1.api_client.close()
        except WebSocketDisconnect:
            logger.info(f"WebSocket disconnected while streaming logs for request {request_id}")
        except Exception as e:
            logger.error(f"Error in log streamer: {str(e)}")
            try:
                await self.send_info_message(websocket, f"Log streaming error: {str(e)}")
            except Exception:
                pass
