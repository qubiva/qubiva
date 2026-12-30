"""Log viewer stream: finished runs are sent once (all phases, correct headings),
live two-phase runs never repeat lines, stored logs are read completely and sent in chunks."""
import pytest

import app.log_streamer as ls
from app.log_persistence import LogPersistenceService
from app.log_streamer import CloudWatchLogStreamer, FINISHED_STATES


class FakeSocket:
    def __init__(self):
        self.messages, self.closed = [], None

    async def send_text(self, text):
        self.messages.append(text)

    async def close(self, code=1000):
        self.closed = code

    def lines(self):
        return [line for m in self.messages for line in m.split("\n")]

    def content(self):
        return [line for line in self.lines() if not line.startswith("Qubiva: >")]


class FakeDb:
    def __init__(self, doc):
        self.doc = doc

    async def find_document(self, collection, query):
        return self.doc


class FakeStore:
    """Stands in for LogPersistenceService.query_log_blocks."""
    def __init__(self, blocks):
        self.blocks = blocks

    async def query_log_blocks(self, request_id):
        return [{"phase": b["phase"], "lines": list(b["lines"])} for b in self.blocks]


PLAN = [f"plan line {i}" for i in range(3)]
APPLY = [f"apply line {i}" for i in range(4)]


def streamer(doc, blocks):
    s = CloudWatchLogStreamer(FakeDb(doc), FakeStore(blocks))

    async def no_k8s():
        raise AssertionError("a finished run must not touch Kubernetes")
    s._ensure_k8s_client = no_k8s
    return s


@pytest.mark.parametrize("state", sorted(FINISHED_STATES))
async def test_finished_runs_send_the_stored_log_once_and_never_a_pod(state):
    doc = {"state": state, "plan_logs": "iac-x:iac-runner", "logs": "iac-x-a:iac-runner"}
    ws = FakeSocket()
    await streamer(doc, [{"phase": "plan", "lines": PLAN}, {"phase": "apply", "lines": APPLY}]).stream_logs(ws, "r1")
    assert ws.content() == PLAN + APPLY            # every line exactly once, in order
    assert ws.closed == 1000
    info = [x for x in ws.lines() if x.startswith("Qubiva: >")]
    assert info[0].endswith("--- Plan phase ---") and info[1].endswith("--- Apply phase ---")
    assert ws.lines().index(info[1]) == 1 + len(PLAN) + 0  # apply heading right after the plan lines
    assert info[-1] == f"Qubiva: > Run {state}."


async def test_single_phase_and_old_unlabelled_runs_get_no_headings():
    for blocks in ([{"phase": "plan", "lines": PLAN}], [{"phase": None, "lines": PLAN + APPLY}]):
        ws = FakeSocket()
        await streamer({"state": "completed"}, blocks).stream_logs(ws, "r1")
        assert [x for x in ws.lines() if x.startswith("Qubiva: >")] == ["Qubiva: > Run completed."]


async def test_nothing_stored_says_so():
    ws = FakeSocket()
    await streamer({"state": "completed"}, []).stream_logs(ws, "r1")
    assert "No stored logs" in ws.lines()[0] and ws.closed == 1000


async def test_stored_lines_are_sent_in_chunks_not_one_message_per_line():
    many = [f"line {i}" for i in range(1234)]
    ws = FakeSocket()
    await streamer({"state": "benchmark failed"}, [{"phase": None, "lines": many}]).stream_logs(ws, "r1")
    assert ws.content() == many
    assert len(ws.messages) == 3 + 1  # 500 + 500 + 234 lines, then "Run benchmark failed."


async def test_skip_lines_never_resends_what_the_viewer_already_has():
    # live two-phase: the plan (3 lines) was replayed, then the apply pod vanished
    ws = FakeSocket()
    s = streamer({"state": "in progress"}, [{"phase": "plan", "lines": PLAN}, {"phase": "apply", "lines": APPLY}])
    sent = await s._stream_persisted_logs(ws, "r1", skip_lines=len(PLAN))
    assert ws.content() == APPLY and sent == len(APPLY)
    assert not any("Plan phase" in x for x in ws.lines())


async def test_older_bytes_repr_blobs_are_unpacked():
    ws = FakeSocket()
    await streamer({"state": "completed"}, [{"phase": None, "lines": ["b'one\\ntwo\\n'", "three"]}]).stream_logs(ws, "r1")
    assert ws.content() == ["one", "two", "three"]


async def test_partial_logs_fallback_when_loki_has_nothing():
    s = CloudWatchLogStreamer(FakeDb({"state": "completed", "partial_logs": "a\nb\n"}), FakeStore([]))
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    assert ws.content() == ["a", "b"]


async def test_full_logs_of_a_finished_run_come_from_storage_with_all_phases():
    s = streamer({"state": "completed", "logs": "iac-x-a:iac-runner"},
                 [{"phase": "plan", "lines": PLAN}, {"phase": "apply", "lines": APPLY}])
    assert (await s.get_full_logs("r1")).split("\n") == PLAN + APPLY


# --- waiting for the container before following its log ---------------------------

class _NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _pod(state, phase="Pending", name="iac-runner"):
    s = {"running": None, "terminated": None, "waiting": None}
    if state == "running":
        s["running"] = _NS()
    elif state == "terminated":
        s["terminated"] = _NS()
    else:
        s["waiting"] = _NS(reason=state)
    return _NS(status=_NS(phase=phase, container_statuses=[_NS(name=name, state=_NS(**s))]))


class FakeV1:
    def __init__(self, sequence):
        self.sequence, self.calls = list(sequence), 0

    async def read_namespaced_pod(self, name, namespace):
        self.calls += 1
        return self.sequence[min(self.calls - 1, len(self.sequence) - 1)]


async def test_follow_waits_while_the_container_is_still_being_created():
    v1 = FakeV1([_pod("ContainerCreating"), _pod("ContainerCreating"), _pod("running", "Running")])
    ws = FakeSocket()
    await CloudWatchLogStreamer(FakeDb({}), None)._wait_for_container(v1, "p", "iac-runner", ws, interval=0)
    assert v1.calls == 3
    assert ws.lines() == ["Qubiva: > Waiting for the runner to start..."]  # said once


@pytest.mark.parametrize("pod", [_pod("running", "Running"), _pod("terminated", "Succeeded"), _pod("ErrImagePull")])
async def test_follow_starts_at_once_when_running_finished_or_stuck(pod):
    v1 = FakeV1([pod])
    ws = FakeSocket()
    await CloudWatchLogStreamer(FakeDb({}), None)._wait_for_container(v1, "p", "iac-runner", ws, interval=0)
    assert v1.calls == 1 and ws.messages == []


async def test_follow_wait_gives_up_after_the_timeout():
    v1 = FakeV1([_pod("ContainerCreating")])
    ws = FakeSocket()
    await CloudWatchLogStreamer(FakeDb({}), None)._wait_for_container(v1, "p", None, ws, timeout=0, interval=0)
    assert v1.calls == 1


# --- Loki reads -------------------------------------------------------------------

class FakeLoki:
    """query_range in pages: honours start and limit like Loki does."""
    def __init__(self, entries):
        self.entries, self.calls = entries, 0  # [(ts, line, phase)]

    async def get(self, url, params):
        self.calls += 1
        start, limit = int(params["start"]), int(params["limit"])
        rows = [e for e in self.entries if e[0] >= start][:limit]
        streams = {}
        for ts, line, phase in rows:
            streams.setdefault(phase, []).append([str(ts), line])
        result = [{"stream": ({"phase": p} if p else {}), "values": v} for p, v in streams.items()]

        class R:
            status_code = 200

            def json(self_inner):
                return {"data": {"result": result}}
        return R()


async def test_long_logs_are_read_page_by_page_and_grouped_by_phase(monkeypatch):
    now_ns = 1_900_000_000 * 10**9
    entries = [(now_ns - 10**9 + i, f"p{i}", "plan") for i in range(7000)]
    entries += [(now_ns - 10**8 + i, f"a{i}", "apply") for i in range(3000)]
    svc = LogPersistenceService.__new__(LogPersistenceService)
    svc.loki_url = "http://loki"
    loki = FakeLoki(entries)
    svc._get_client = lambda: loki

    class FixedNow:
        @staticmethod
        def now(tz=None):
            from datetime import datetime, timezone
            return datetime.fromtimestamp(now_ns / 1e9, timezone.utc)
    import app.log_persistence as lp
    monkeypatch.setattr(lp, "datetime", FixedNow)

    blocks = await svc.query_log_blocks("r1")
    assert [b["phase"] for b in blocks] == ["plan", "apply"]
    assert len(blocks[0]["lines"]) == 7000 and len(blocks[1]["lines"]) == 3000
    assert blocks[0]["lines"][-1] == "p6999" and blocks[1]["lines"][0] == "a0"
    assert loki.calls >= 3  # more than one page
    assert (await svc.query_logs("r1")).count("\n") == 9999


# --- Loki failing part way: never shown as the whole log ----------------------------

NOW_NS = 1_900_000_000 * 10**9


class FlakyLoki(FakeLoki):
    """FakeLoki that answers 503 for chosen calls (1-based), or for every call from one on."""
    def __init__(self, entries, fail_calls=(), fail_from=None):
        super().__init__(entries)
        self.fail_calls, self.fail_from = set(fail_calls), fail_from

    async def get(self, url, params):
        n = self.calls + 1
        if n in self.fail_calls or (self.fail_from is not None and n >= self.fail_from):
            self.calls = n

            class R:
                status_code, text = 503, "unavailable"
            return R()
        return await super().get(url, params)


def loki_service(monkeypatch, loki):
    svc = LogPersistenceService.__new__(LogPersistenceService)
    svc.loki_url = "http://loki"
    svc.RETRY_DELAYS = (0, 0)
    svc._get_client = lambda: loki

    class FixedNow:
        @staticmethod
        def now(tz=None):
            from datetime import datetime, timezone
            return datetime.fromtimestamp(NOW_NS / 1e9, timezone.utc)
    import app.log_persistence as lp
    monkeypatch.setattr(lp, "datetime", FixedNow)
    return svc


SIX_THOUSAND = [(NOW_NS - 10**9 + i, f"l{i}", None) for i in range(6000)]


async def test_a_failed_page_is_not_the_end_of_the_log(monkeypatch):
    # DOT's case: the first 5000 lines, then Loki answers 503 for the rest, every time
    svc = loki_service(monkeypatch, FlakyLoki(SIX_THOUSAND, fail_from=2))
    rows, complete = await svc.read_log_entries("r1")
    assert len(rows) == 5000 and complete is False


async def test_a_page_that_fails_once_is_retried(monkeypatch):
    loki = FlakyLoki(SIX_THOUSAND, fail_calls={2})
    rows, complete = await loki_service(monkeypatch, loki).read_log_entries("r1")
    assert len(rows) == 6000 and complete is True and loki.calls == 3


async def test_incomplete_loki_uses_the_mongodb_copy_when_it_is_whole(monkeypatch):
    svc = loki_service(monkeypatch, FlakyLoki(SIX_THOUSAND, fail_from=2))
    whole = "\n".join(f"l{i}" for i in range(6000))      # well under the copy's size limit
    s = CloudWatchLogStreamer(FakeDb({"state": "completed", "partial_logs": whole}), svc)
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    assert ws.content() == [f"l{i}" for i in range(6000)]
    assert not any("incomplete" in x for x in ws.lines())


async def test_incomplete_and_no_whole_copy_says_so_in_viewer_and_download(monkeypatch):
    from app.log_persistence import PARTIAL_LOGS_MAX_CHARS
    svc = loki_service(monkeypatch, FlakyLoki(SIX_THOUSAND, fail_from=2))
    cut = "x" * PARTIAL_LOGS_MAX_CHARS                     # a copy this long may have been cut
    s = streamer({"state": "completed", "partial_logs": cut}, [])
    s.log_persistence = svc
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    info = [x for x in ws.lines() if x.startswith("Qubiva: >")]
    assert len(ws.content()) == 5000
    assert "incomplete" in info[0] and "first 5,000 lines" in info[0]
    assert "incomplete" in info[-2] and info[-1] == "Qubiva: > Run completed."   # said again at the end
    s.log_persistence = loki_service(monkeypatch, FlakyLoki(SIX_THOUSAND, fail_from=2))   # a fresh read for the download
    text = (await s.get_full_logs("r1")).split("\n")
    assert "incomplete" in text[0] and "incomplete" in text[-1] and len(text) == 5002


async def test_loki_down_and_no_copy_is_not_reported_as_no_logs(monkeypatch):
    svc = loki_service(monkeypatch, FlakyLoki(SIX_THOUSAND, fail_from=1))
    s = streamer({"state": "completed"}, [])
    s.log_persistence = svc
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    assert any("Could not read this run's stored log" in x for x in ws.lines())
    assert not any("No stored logs" in x for x in ws.lines())


async def test_only_the_end_of_a_long_log_is_stored_says_so():
    from app.log_persistence import PARTIAL_LOGS_MAX_CHARS
    cut = "\n".join(["y" * 99] * (PARTIAL_LOGS_MAX_CHARS // 100 + 1))
    s = CloudWatchLogStreamer(FakeDb({"state": "completed", "partial_logs": cut}), FakeStore([]))
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    assert any("only its end is stored" in x for x in ws.lines())


class ShortRangeLoki(FakeLoki):
    """A Loki whose max_query_length is 30 days: it refuses (400) any longer search."""
    async def get(self, url, params):
        if NOW_NS - int(params["start"]) > 31 * 86400 * 10**9:
            self.calls += 1

            class R:
                status_code, text = 400, "the query time range exceeds the limit (limit: 30d1h)"
            return R()
        return await super().get(url, params)


async def test_a_refused_long_search_is_not_the_store_failing(monkeypatch):
    # nothing stored for this run, and Loki won't search 91 days back: there is simply no log
    loki = ShortRangeLoki([])
    rows, complete = await loki_service(monkeypatch, loki).read_log_entries("r1")
    assert rows == [] and complete is True
    assert loki.calls == 3            # 7 days, 30 days, then one refused 91-day try: no retries
    s = streamer({"state": "completed"}, [])
    s.log_persistence = loki_service(monkeypatch, ShortRangeLoki([]))
    ws = FakeSocket()
    await s.stream_logs(ws, "r1")
    assert any("No stored logs" in x for x in ws.lines())
    assert not any("not responding" in x for x in ws.lines())


async def test_a_log_within_the_short_range_is_read_whole(monkeypatch):
    rows, complete = await loki_service(monkeypatch, ShortRangeLoki(SIX_THOUSAND)).read_log_entries("r1")
    assert len(rows) == 6000 and complete is True


def test_ls_module_exports_the_finished_states_the_page_uses():
    page_states = {'completed', 'benchmark succeeded', 'benchmark failed', 'execution failed', 'failed',
                   'timed out', 'cancelled', 'rejected', 'approval_timed_out'}
    assert ls.FINISHED_STATES == page_states
