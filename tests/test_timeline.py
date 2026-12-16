"""ReplayCall timeline behavior tests."""

import pytest

from backofflab.errors import RateLimitedError, ScriptedFailure, ScriptedTimeout
from backofflab.scenario import validate_scenario_data
from backofflab.timeline import ReplayCall


def _call(timeline, exhaust="failure"):
    s = validate_scenario_data({"timeline": timeline, "exhaust_outcome": exhaust})
    return ReplayCall.from_scenario(s)


def test_success_returns_payload():
    call = _call([{"outcome": "success", "payload": {"id": 9}}, "success"])
    assert call() == {"id": 9}
    assert call() is None


def test_failure_raises_scripted_message():
    call = _call([{"outcome": "failure", "error": "db connection reset"}])
    with pytest.raises(ScriptedFailure, match="db connection reset"):
        call()


def test_timeout_raises():
    call = _call([{"outcome": "timeout", "error": "read timed out"}])
    with pytest.raises(ScriptedTimeout, match="read timed out"):
        call()


def test_rate_limited_carries_retry_after():
    call = _call([{"outcome": "rate_limited", "error": "slow down", "retry_after": 3.5}])
    with pytest.raises(RateLimitedError) as exc:
        call()
    assert exc.value.retry_after == 3.5


def test_sequence_is_ordered():
    call = _call(["failure", "timeout", "success"])
    outcomes = []
    for _ in range(3):
        try:
            outcomes.append(("success", call()))
        except ScriptedFailure:
            outcomes.append(("failure", None))
        except ScriptedTimeout:
            outcomes.append(("timeout", None))
    assert [o for o, _ in outcomes] == ["failure", "timeout", "success"]


def test_exhaust_repeats_failure_by_default():
    call = _call(["failure"])
    for _ in range(5):
        with pytest.raises(ScriptedFailure):
            call()
    assert call.calls_made == 5
    # First call consumed the scripted step; later calls are exhaust steps.
    assert "timeline exhausted" in call._error_log[-1]


def test_exhaust_rate_limited_has_floor_hint():
    call = _call(["failure"], exhaust="rate_limited")
    with pytest.raises(ScriptedFailure):
        call()  # consume the scripted step
    with pytest.raises(RateLimitedError) as second:
        call()  # exhaust step
    assert second.value.retry_after == 1.0


def test_exhaust_timeout():
    call = _call(["success"], exhaust="timeout")
    call()  # consume the scripted success step
    with pytest.raises(ScriptedTimeout, match="timeline exhausted"):
        call()


def test_calls_made_counts_all():
    call = _call(["success", "failure"])
    call()
    try:
        call()
    except ScriptedFailure:
        pass
    assert call.calls_made == 2


def test_empty_timeline_rejected():
    with pytest.raises(ValueError):
        ReplayCall([], "failure")


def test_transcript_matches_calls():
    call = _call(["rate_limited", "success"])
    try:
        call()
    except RateLimitedError:
        pass
    call()
    assert call._outcome_log == ["rate_limited", "success"]
    assert call._retry_after_log[0] == 0.0
    assert call._error_log[1] == ""
