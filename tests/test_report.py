"""Report checks and renderer tests."""

import json

import pytest

from backofflab.rehearsal import PolicyRunner, Rehearsal
from backofflab.errors import RateLimitedError, ScriptedFailure
from backofflab.report import build_checks, render_json, render_markdown, verdict_for
from backofflab.scenario import validate_scenario_data


def _run(spec):
    s = validate_scenario_data(spec)
    results = [PolicyRunner(s).run(seed=s.seed + i) for i in range(s.repeat)]
    return s, results, build_checks(s, results)


BASE = {
    "name": "report-test",
    "timeline": ["failure", "success"],
    "policy": {"kind": "fixed", "base": 0.1, "max_attempts": 3},
}


def test_verdict_pass_when_all_checks_pass():
    s, results, checks = _run({**BASE, "asserts": {"eventually_succeeds": True}})
    assert verdict_for(checks) == "PASS"


def test_verdict_fail_on_any_failure():
    s, results, checks = _run({**BASE, "asserts": {"eventually_succeeds": False}})
    assert verdict_for(checks) == "FAIL"


def test_attempts_max_failing():
    s, results, checks = _run({**BASE, "asserts": {"attempts_max": 1}})
    check = next(c for c in checks if c.name == "attempts_max")
    assert check.passed is False
    assert "2 attempt(s)" in check.detail


def test_attempts_exactly_passing():
    s, results, checks = _run({**BASE, "asserts": {"attempts_exactly": 2}})
    check = next(c for c in checks if c.name == "attempts_exactly")
    assert check.passed is True


def test_total_backoff_max():
    s, results, checks = _run({**BASE, "asserts": {"total_backoff_max": 0.05}})
    check = next(c for c in checks if c.name == "total_backoff_max")
    assert check.passed is False
    s, results, checks = _run({**BASE, "asserts": {"total_backoff_max": 5.0}})
    check = next(c for c in checks if c.name == "total_backoff_max")
    assert check.passed is True


def test_total_backoff_min_guard():
    s, results, checks = _run({**BASE, "asserts": {"total_backoff_min": 0.5}})
    check = next(c for c in checks if c.name == "total_backoff_min")
    assert check.passed is False


def test_delays_within_bounds():
    s, results, checks = _run({**BASE, "asserts": {"delays_within": [0.05, 0.2]}})
    check = next(c for c in checks if c.name == "delays_within")
    assert check.passed is True
    s, results, checks = _run({**BASE, "asserts": {"delays_within": [0.2, 0.5]}})
    check = next(c for c in checks if c.name == "delays_within")
    assert check.passed is False


def test_no_immediate_retry_fails_on_hammer_loop():
    """Regression (review Finding 4): a retry loop that NEVER sleeps must
    fail no_immediate_retry instead of passing vacuously."""
    s = validate_scenario_data(
        {"name": "hammer", "timeline": ["failure", "failure", "success"],
         "asserts": {"no_immediate_retry": True}}
    )

    def hammer(call, sleep):
        for attempt in range(10):
            try:
                return call()
            except ScriptedFailure:
                pass  # retries immediately, never waits
        raise ScriptedFailure("gave up")

    result = Rehearsal(s).run(hammer)
    checks = build_checks(s, [result])
    check = next(c for c in checks if c.name == "no_immediate_retry")
    assert check.passed is False


def test_no_immediate_retry_passes_with_waits():
    s = validate_scenario_data(
        {"name": "waiter", "timeline": ["failure", "success"],
         "asserts": {"no_immediate_retry": True}}
    )

    def waiter(call, sleep):
        try:
            return call()
        except ScriptedFailure:
            sleep(0.25)
            return call()

    result = Rehearsal(s).run(waiter)
    checks = build_checks(s, [result])
    check = next(c for c in checks if c.name == "no_immediate_retry")
    assert check.passed is True


def test_zero_delay_retry_fails_check():
    """A recorded zero wait followed by a retry is still an immediate retry."""
    s = validate_scenario_data(
        {"name": "zero", "timeline": ["failure", "success"],
         "asserts": {"no_immediate_retry": True}}
    )

    def zero_wait(call, sleep):
        try:
            return call()
        except ScriptedFailure:
            sleep(0.0)
            return call()

    result = Rehearsal(s).run(zero_wait)
    checks = build_checks(s, [result])
    check = next(c for c in checks if c.name == "no_immediate_retry")
    assert check.passed is False


def test_leading_sleep_does_not_pair_with_attempt_zero():
    """Regression (review Finding 4): a sleep requested before the first
    call must not be attributed to attempt 0 (no false FAIL of
    retry_after_honored)."""
    s = validate_scenario_data(
        {"name": "lead", "timeline": [{"outcome": "rate_limited", "retry_after": 1.0}, "success"],
         "asserts": {"retry_after_honored": True}}
    )

    def jittered_pipeline(call, sleep):
        sleep(0.1)  # pre-processing wait, NOT a retry delay
        try:
            return call()
        except RateLimitedError as exc:
            sleep(exc.retry_after)
            return call()

    result = Rehearsal(s).run(jittered_pipeline)
    assert result.stray_leading_sleeps == [pytest.approx(0.1)]
    assert result.sleeps_by_attempt[0] == [pytest.approx(1.0)]
    checks = build_checks(s, [result])
    check = next(c for c in checks if c.name == "retry_after_honored")
    assert check.passed is True


def test_harness_retry_after_violation_detected():
    """A harness retry code ignoring Retry-After must FAIL the check."""
    s = validate_scenario_data(
        {"name": "rude", "timeline": [{"outcome": "rate_limited", "retry_after": 1.0}, "success"],
         "asserts": {"retry_after_honored": True}}
    )

    def rude(call, sleep):
        try:
            return call()
        except RateLimitedError:
            sleep(0.05)  # way below the hint
            return call()

    result = Rehearsal(s).run(rude)
    checks = build_checks(s, [result])
    check = next(c for c in checks if c.name == "retry_after_honored")
    assert check.passed is False
    assert "0.050" in check.detail or "Retry-After was 1.000" in check.detail


def test_retry_after_honored_pass_and_fail():
    ok = {
        "name": "ra-ok",
        "timeline": [{"outcome": "rate_limited", "retry_after": 1.0}, "success"],
        "policy": {"kind": "fixed", "base": 0.1, "honor_retry_after": True, "max_attempts": 2},
        "asserts": {"retry_after_honored": True},
    }
    _, _, checks = _run(ok)
    assert next(c for c in checks if c.name == "retry_after_honored").passed is True

    bad = {
        "name": "ra-bad",
        "timeline": [{"outcome": "rate_limited", "retry_after": 1.0}, "success"],
        "policy": {"kind": "fixed", "base": 0.1, "honor_retry_after": False, "max_attempts": 2},
        "asserts": {"retry_after_honored": True},
    }
    _, _, checks = _run(bad)
    assert next(c for c in checks if c.name == "retry_after_honored").passed is False


def test_jitter_spread_detects_active_jitter():
    spec = {
        "name": "jit",
        "timeline": ["failure", "success"],
        "policy": {"kind": "exponential", "base": 0.1, "jitter": "full", "max_attempts": 2},
        "repeat": 5,
        "asserts": {"jitter_spread_min": 0.05},
    }
    _, _, checks = _run(spec)
    check = next(c for c in checks if c.name == "jitter_spread_min")
    assert check.passed is True


def test_jitter_spread_flags_missing_jitter():
    spec = {
        "name": "nojit",
        "timeline": ["failure", "success"],
        "policy": {"kind": "exponential", "base": 0.1, "jitter": "none", "max_attempts": 2},
        "repeat": 3,
        "asserts": {"jitter_spread_min": 0.05},
    }
    _, _, checks = _run(spec)
    check = next(c for c in checks if c.name == "jitter_spread_min")
    assert check.passed is False


def test_markdown_report_is_sanitized():
    spec = {
        "name": "evil'><img src=x onerror=alert(1)>\x08more",
        "timeline": [{"outcome": "failure", "error": "boom\x1b[31mred\x1b[0m"}],
        "policy": {"kind": "fixed", "base": 0.1, "max_attempts": 1},
    }
    s = validate_scenario_data(spec)
    results = [PolicyRunner(s).run()]
    checks = build_checks(s, results)
    md = render_markdown(s, results, checks)
    assert "\x08" not in md
    assert "\x1b" not in md
    assert "<img" not in md  # name control chars and brackets stripped/capped safely


def test_json_report_roundtrip():
    s, results, checks = _run(
        {**BASE, "repeat": 2, "asserts": {"eventually_succeeds": True}}
    )
    doc = json.loads(render_json(s, results, checks))
    assert doc["verdict"] == "PASS"
    assert len(doc["runs"]) == 2
    assert all("delays" in run for run in doc["runs"])
    assert doc["checks"]


def test_json_report_is_finite():
    s, results, checks = _run({**BASE})
    doc = json.loads(render_json(s, results, checks))
    text = render_json(s, results, checks)
    assert "NaN" not in text
    assert "Infinity" not in text


def test_every_run_has_attempts_check():
    _, _, checks = _run({**BASE})
    assert any(c.name == "run_0_has_attempts" and c.passed for c in checks)
