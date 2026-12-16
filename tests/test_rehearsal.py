"""Rehearsal harness and PolicyRunner tests."""

import pytest

from backofflab.errors import (
    PolicyError,
    RateLimitedError,
    ScriptedFailure,
    ScriptedTimeout,
    WallClockExceeded,
)
from backofflab.rehearsal import PolicyRunner, Rehearsal, SleepRecorder
from backofflab.scenario import PolicyConfig, TimelineStep, Scenario, validate_scenario_data


def _scenario(timeline, **kwargs):
    return validate_scenario_data({"timeline": timeline, **kwargs})


# ---------------------------------------------------------------- PolicyRunner


def test_runner_success_immediately():
    s = _scenario(["success"], policy={"kind": "fixed", "base": 0.1})
    r = PolicyRunner(s).run()
    assert r.success is True
    assert r.attempts_used == 1
    assert r.delays == []


def test_runner_retries_then_succeeds():
    s = _scenario(
        ["failure", "failure", "success"],
        policy={"kind": "fixed", "base": 0.1, "max_attempts": 3},
    )
    r = PolicyRunner(s).run()
    assert r.success is True
    assert r.attempts_used == 3
    assert r.delays == [0.1, 0.1]


def test_runner_stops_at_max_attempts():
    s = _scenario(
        ["failure", "failure", "failure", "failure"],
        policy={"kind": "fixed", "base": 0.1, "max_attempts": 2},
    )
    r = PolicyRunner(s).run()
    assert r.success is False
    assert r.attempts_used == 2
    assert len(r.delays) == 1  # delay only between attempts, none after the last


def test_runner_exponential_delays_recorded():
    s = _scenario(
        ["failure", "failure", "success"],
        policy={"kind": "exponential", "base": 0.1, "multiplier": 2.0,
                "jitter": "none", "max_attempts": 3},
    )
    r = PolicyRunner(s).run()
    assert r.delays == [0.1, 0.2]


def test_runner_honor_retry_after_floor():
    s = _scenario(
        [{"outcome": "rate_limited", "retry_after": 2.0}, "success"],
        policy={"kind": "fixed", "base": 0.1, "honor_retry_after": True, "max_attempts": 2},
    )
    r = PolicyRunner(s).run()
    assert r.delays[0] == pytest.approx(2.0)


def test_runner_ignores_retry_after_when_disabled():
    s = _scenario(
        [{"outcome": "rate_limited", "retry_after": 2.0}, "success"],
        policy={"kind": "fixed", "base": 0.1, "honor_retry_after": False, "max_attempts": 2},
    )
    r = PolicyRunner(s).run()
    assert r.delays[0] == pytest.approx(0.1)


def test_runner_retry_after_applies_per_attempt():
    s = _scenario(
        [
            {"outcome": "rate_limited", "retry_after": 2.0},
            {"outcome": "failure"},
            "success",
        ],
        policy={"kind": "fixed", "base": 0.5, "honor_retry_after": True, "max_attempts": 3},
    )
    r = PolicyRunner(s).run()
    # attempt 0 (rate limited): floor 2.0; attempt 1 (failure): plain 0.5
    assert r.delays == [pytest.approx(2.0), pytest.approx(0.5)]


def test_runner_deterministic_with_seed():
    s = _scenario(
        ["failure", "failure", "success"],
        policy={"kind": "exponential", "base": 0.1, "jitter": "full", "max_attempts": 3},
    )
    a = PolicyRunner(s).run(seed=5).delays
    b = PolicyRunner(s).run(seed=5).delays
    assert a == b


def test_runner_no_policy_raises():
    s = _scenario(["failure"])
    with pytest.raises(PolicyError, match="no policy"):
        PolicyRunner(s).run()


def test_runner_requires_policy_argument_or_scenario_block():
    s = _scenario(["failure"], policy={"kind": "fixed", "base": 0.2})
    explicit = PolicyConfig(kind="fixed", base=0.3, max_attempts=2)
    r = PolicyRunner(s, policy=explicit).run()
    assert r.delays == [0.3]  # explicit argument wins


def test_runner_overflows_extreme_exponent_safely():
    # multiplier^attempt_index would overflow float range; policy must
    # clamp to max_delay instead of crashing (regression test).
    s = _scenario(
        ["failure"] * 10,
        policy={"kind": "exponential", "base": 0.5, "multiplier": 10.0,
                "max_delay": 1.5, "jitter": "none", "max_attempts": 4},
    )
    r = PolicyRunner(s).run()
    assert all(d <= 1.5 for d in r.delays)


def test_runner_end_error_recorded():
    s = _scenario(
        [{"outcome": "timeout", "error": "socket died"}],
        policy={"kind": "fixed", "base": 0.1, "max_attempts": 1},
    )
    r = PolicyRunner(s).run()
    assert r.success is False
    assert "ScriptedTimeout" in r.end_error
    assert "socket died" in r.end_error


def test_runner_max_attempts_caps_infinite_timeline():
    s = _scenario(["failure"] * 50, policy={"kind": "fixed", "base": 0.01, "max_attempts": 3})
    r = PolicyRunner(s).run()
    assert r.attempts_used == 3


# ---------------------------------------------------------------- Rehearsal harness


def test_harness_user_retry_code_succeeds():
    s = _scenario(["failure", "failure", "success"])

    def my_retry(call, sleep):
        for attempt in range(5):
            try:
                return call()
            except ScriptedFailure:
                sleep(0.1 * (2**attempt))
        raise ScriptedFailure("gave up")

    r = Rehearsal(s).run(my_retry)
    assert r.success is True
    assert r.delays == [0.1, 0.2]
    assert r.result_value is None  # success step has no payload


def test_harness_returns_user_value():
    s = _scenario([{"outcome": "success", "payload": "hello"}])

    def direct(call, sleep):
        return call()

    r = Rehearsal(s).run(direct)
    assert r.result_value == "hello"


def test_harness_records_user_error():
    s = _scenario(["failure", "failure", "failure"])

    def giving_up(call, sleep):
        for _ in range(2):
            try:
                call()
            except ScriptedFailure:
                sleep(0.01)
        raise RuntimeError("application gave up")

    r = Rehearsal(s).run(giving_up)
    assert r.success is False
    assert "RuntimeError" in r.end_error
    assert "application gave up" in r.end_error


def test_harness_captures_gave_up_scripted_error():
    s = _scenario(["failure"] * 3, exhaust_outcome="failure")

    def bounded(call, sleep):
        for _ in range(2):
            try:
                return call()
            except ScriptedFailure:
                sleep(0.05)
        raise ScriptedFailure("retries exhausted")

    r = Rehearsal(s).run(bounded)
    assert r.success is False
    assert "retries exhausted" in r.end_error


def test_harness_records_sleeps_from_rate_limited_handling():
    s = _scenario([{"outcome": "rate_limited", "retry_after": 1.0}, "success"])

    def respecting(call, sleep):
        try:
            return call()
        except RateLimitedError as exc:
            sleep(exc.retry_after)
            return call()

    r = Rehearsal(s).run(respecting)
    assert r.success is True
    assert r.delays == [pytest.approx(1.0)]
    assert r.attempts[0].retry_after == pytest.approx(1.0)


def test_harness_wall_clock_guard_trips():
    s = _scenario(["failure"] * 3)

    def spin(call, sleep):
        while True:
            sleep(0.01)

    with pytest.raises(WallClockExceeded):
        Rehearsal(s, wall_seconds=0.05).run(spin)


def test_harness_rejects_non_callable():
    s = _scenario(["success"])
    with pytest.raises(PolicyError, match="callable"):
        Rehearsal(s).run("not a function")


def test_harness_sleep_rejects_negative():
    s = _scenario(["success"])

    def broken(call, sleep):
        sleep(-1.0)

    r = Rehearsal(s).run(broken)
    assert r.success is False
    assert "PolicyError" in r.end_error


def test_harness_sleep_rejects_nan():
    s = _scenario(["success"])

    def broken(call, sleep):
        sleep(float("nan"))

    r = Rehearsal(s).run(broken)
    assert r.success is False
    assert "PolicyError" in r.end_error


def test_harness_zero_delay_allowed_but_flagged_by_asserts():
    s = _scenario(["failure", "success"])

    def hammer(call, sleep):
        try:
            call()
        except ScriptedFailure:
            sleep(0.0)  # immediate retry
            return call()

    r = Rehearsal(s).run(hammer)
    assert r.success is True
    assert r.delays == [0.0]


def test_sleep_recorder_wall_seconds_validation():
    with pytest.raises(PolicyError):
        SleepRecorder(wall_seconds=0)
    with pytest.raises(PolicyError):
        SleepRecorder(wall_seconds=float("nan"))


def test_runner_attempts_records_delays_align():
    s = _scenario(
        ["failure", "timeout", "success"],
        policy={"kind": "fixed", "base": 0.2, "max_attempts": 3},
    )
    r = PolicyRunner(s).run()
    assert [rec.delay_after for rec in r.attempts] == [0.2, 0.2, None]
    assert [rec.outcome for rec in r.attempts] == ["failure", "timeout", "success"]
