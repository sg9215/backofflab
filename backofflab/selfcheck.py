"""Offline engine invariants (``backofflab selfcheck``).

These checks exercise the engine end-to-end without any network, files
from disk, or subprocesses. CI runs this after pytest as an independent
smoke layer. A failure here means the engine core is broken.
"""

from __future__ import annotations

import random
from typing import List

from .errors import PolicyError, RateLimitedError, ScriptedFailure
from .policies import ExponentialPolicy, apply_retry_after_floor
from .rehearsal import PolicyRunner, Rehearsal
from .report import build_checks, verdict_for
from .scenario import (
    AssertsConfig,
    PolicyConfig,
    Scenario,
    TimelineStep,
    validate_scenario_data,
)


def run_selfcheck() -> List[str]:
    """Run all invariants; return a list of human-readable failures."""
    failures: List[str] = []

    # 1. Determinism: identical seeds produce identical delay sequences.
    scenario = Scenario(
        timeline=[TimelineStep(outcome="failure"), TimelineStep(outcome="failure"),
                  TimelineStep(outcome="success")],
        name="selfcheck-determinism",
        policy=PolicyConfig(kind="exponential", base=0.1, multiplier=2.0,
                            max_delay=1.0, jitter="full", max_attempts=5),
    )
    runner = PolicyRunner(scenario)
    a = runner.run(seed=123).delays
    b = runner.run(seed=123).delays
    if a != b:
        failures.append(f"determinism broken: same seed gave {a} and {b}")

    # 2. Policy bounds: with jitter on, delays never exceed max_delay.
    rng = random.Random(7)
    policy = ExponentialPolicy(base=1.0, multiplier=8.0, max_delay=2.0, jitter="full", rng=rng)
    worst = max(policy.next_delay(i) for i in range(50))
    if worst > 2.0 + 1e-9:
        failures.append(f"jittered delay exceeded max_delay: {worst}")

    # 3. Retry-After floor: honored delay is at least the hint.
    err = RateLimitedError("rl", retry_after=5.0)
    floor = apply_retry_after_floor(0.1, err)
    if floor < 5.0 - 1e-9:
        failures.append(f"retry_after floor ignored: got {floor}, expected >= 5.0")

    # 4. Declarative path end-to-end: a failing budget must FAIL verdict.
    declarative = validate_scenario_data({
        "name": "selfcheck-declarative",
        "timeline": [
            {"outcome": "rate_limited", "retry_after": 0.2},
            {"outcome": "rate_limited", "retry_after": 0.2},
            "success",
        ],
        "policy": {"kind": "exponential", "base": 0.05, "jitter": "none",
                   "honor_retry_after": True, "max_attempts": 3},
        "asserts": {"eventually_succeeds": True, "retry_after_honored": True,
                    "no_immediate_retry": True,
                    "total_backoff_max": 0.01},  # intentionally impossible
        "seed": 9,
    })
    results = [PolicyRunner(declarative).run() for _ in range(declarative.repeat)]
    checks = build_checks(declarative, results)
    if verdict_for(checks) != "FAIL":
        failures.append("declarative path: impossible budget did not FAIL the verdict")
    if not any(c.name == "retry_after_honored" and c.passed for c in checks):
        failures.append("declarative path: retry_after_honored did not pass with honor_retry_after=True")
    if not any(c.name == "no_immediate_retry" and c.passed for c in checks):
        failures.append("declarative path: no_immediate_retry did not pass for a waiting policy")

    # 5. Rehearsal harness records sleeps from user code without sleeping.
    harness_scenario = Scenario(
        timeline=[TimelineStep(outcome="failure"), TimelineStep(outcome="success")],
        name="selfcheck-harness",
    )

    def simple_retry(call, sleep):
        for attempt in range(5):
            try:
                return call()
            except ScriptedFailure:
                sleep(0.1 * (attempt + 1))
        raise ScriptedFailure("gave up")

    res = Rehearsal(harness_scenario, wall_seconds=10.0).run(simple_retry)
    if not res.success or res.delays != [0.1]:
        failures.append(f"harness: unexpected result success={res.success} delays={res.delays}")

    # 6. SleepRecorder refuses negative and non-finite delays.
    from .rehearsal import SleepRecorder
    recorder = SleepRecorder(wall_seconds=5.0)
    for bad in (-0.5, float("nan"), float("inf")):
        try:
            recorder(bad)
            failures.append(f"SleepRecorder accepted {bad!r}")
        except PolicyError:
            pass

    # 7. Validation rejects hostile payloads.
    for hostile in (
        {"timeline": ["nonsense"]},
        {"timeline": [{"outcome": "success", "retry_after": 5}]},
        {"timeline": ["success"], "unexpected_key": 1},
        {"timeline": [1, 2, 3]},
    ):
        try:
            validate_scenario_data(hostile)
            failures.append(f"validation accepted hostile payload {hostile!r}")
        except Exception:
            pass

    return failures
