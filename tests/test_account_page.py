"""Cloud account page numbers: the benchmark score, and discovery findings."""
from app.benchmark_results import aggregate_benchmark_results
from app.discovery_analyzer import account_insights


def _bench(ok, alarm, error, skip=0):
    return {"title": "CIS", "summary": {"status": {"ok": ok, "alarm": alarm, "error": error, "skip": skip, "info": 0}}}


def test_score_leaves_out_checks_that_could_not_run():
    s = aggregate_benchmark_results(_bench(ok=4, alarm=12, error=50))["summary"]
    assert s["compliance_score"] == 25.0          # 4 of 16 evaluated, not 4 of 66
    assert s["total_applicable"] == 16 and s["error"] == 50


def test_no_score_when_nothing_was_evaluated():
    assert aggregate_benchmark_results(_bench(ok=0, alarm=0, error=0, skip=3))["summary"]["compliance_score"] is None
    every_check_errored = aggregate_benchmark_results(_bench(ok=0, alarm=0, error=9))
    assert every_check_errored["credential_error"] and every_check_errored["summary"]["compliance_score"] is None


def _run(day, resources, cost, cost_available=True):
    return {"discovered_at": f"2026-12-{day:02d}T10:00:00", "total_resources": resources, "total_cost": cost,
            "cost_available": cost_available, "status": "success"}


def test_no_findings_means_no_notices():
    history = [_run(d, 10, 5.0) for d in range(1, 6)]
    found = account_insights(history)
    assert found["notices"] == []                  # no all-clear filler


def test_missing_cost_is_not_a_zero_cost():
    # steady $100, then a discovery with no cost data (recorded as 0): not a cost drop
    history = [_run(d, 10, 100.0 + d % 2) for d in range(1, 7)] + [_run(7, 10, 0.0, cost_available=False)]
    found = account_insights(history)
    assert found["anomalies"]["cost_anomalies"] == []
    assert not any("Cost" in n["title"] for n in found["notices"])
    assert found["discoveries"] == 7 and found["discoveries_with_cost"] == 6


def test_resource_jump_is_a_plain_notice():
    history = [_run(d, 10 + d % 2, 5.0) for d in range(1, 9)] + [_run(9, 60, 5.0)]
    notices = account_insights(history)["notices"]
    assert len(notices) == 1 and notices[0]["level"] in ("warn", "danger")
    assert notices[0]["title"].startswith("Resource count rose to 60")
    assert not any(ch in notices[0]["title"] for ch in "⚠✅\U0001f4c8")   # words, not emoji


def test_cost_notices_are_plain_numbers():
    # the billing currency isn't collected, so no symbol is guessed
    history = [_run(d, 10, 100.0 + d % 2) for d in range(1, 9)] + [_run(9, 10, 900.0)]
    notices = [n for n in account_insights(history)["notices"] if n["title"].startswith("Cost")]
    assert notices and notices[0]["title"].startswith("Cost rose to 900.00, against an average of")
    assert not any(sym in n["title"] for n in notices for sym in "$€£₹")


def test_fewer_than_two_discoveries_has_nothing_to_say():
    found = account_insights([_run(1, 10, 5.0)])
    assert found["notices"] == [] and found["trends"] == {"cost": None, "resources": None}
