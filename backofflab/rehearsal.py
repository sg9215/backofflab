"""Rehearsal runners.

Two complementary runners:

- :class:`Rehearsal` — harness for testing YOUR retry code. Your
  callable receives ``(call, sleep)``: ``call()`` replays the scripted
  timeline and ``sleep(seconds)`` records a backoff delay without ever
  sleeping for real. A wall-clock guard aborts rehearsals whose code
  spins or sleeps for real.

- :class:`PolicyRunner` — runs a built-in policy (from the scenario's
  ``policy:`` block or CLI flags) against the timeline, bounded by
  ``max_attempts``, so it always terminates.

Both produce a :class:`RehearsalResult` with per-attempt records and
the recorded sleep delays. All sleeps are recorded, never performed:
a rehearsal cannot take longer than the code under test itself.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, List, Optional

from .errors import BackoffLabError, PolicyError, WallClockExceeded
from .policies import ExponentialPolicy, FixedPolicy, apply_retry_after_floor
from .scenario import PolicyConfig, Scenario
from .timeline import ReplayCall

DEFAULT_WALL_SECONDS = 60.0
MAX_SLEEP_SECONDS = 3600.0
MAX_RECORDED_EVENTS = 100_000  # hard stop against unbounded loops


@dataclass
class AttemptRecord:
    """One call against the timeline and the delay that followed it."""

    index: int
    outcome: str                 # success | failure | timeout | rate_limited
    error: str                   # exception text, or "" on success
    retry_after: float = 0.0     # >0 only for rate_limited steps with a hint
    delay_after: Optional[float] = None  # sleep recorded after this attempt

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "outcome": self.outcome,
            "error": self.error,
            "retry_after": self.retry_after,
            "delay_after": self.delay_after,
        }


@dataclass
class RehearsalResult:
    """Outcome of one rehearsal run."""

    scenario_name: str
    attempts: List[AttemptRecord]
    delays: List[float]
    success: bool
    result_value: Any = None
    end_error: str = ""
    seed: int = 0
    # Attempt index -> sleeps requested directly after that attempt.
    # PolicyRunner fills this implicitly; the harness fills it from the
    # ordered event log (a sleep is attributed to the most recent call).
    sleeps_by_attempt: dict = field(default_factory=dict)
    # Sleeps requested before the first call: they are real recorded
    # waits (counted in totals and bounds) but are NOT retry delays and
    # never pair with attempt 0.
    stray_leading_sleeps: List[float] = field(default_factory=list)

    @property
    def attempts_used(self) -> int:
        return len(self.attempts)

    @property
    def total_backoff(self) -> float:
        return sum(self.delays)

    def as_dict(self) -> dict:
        return {
            "scenario": self.scenario_name,
            "seed": self.seed,
            "success": self.success,
            "attempts_used": self.attempts_used,
            "total_backoff_seconds": self.total_backoff,
            "delays": list(self.delays),
            "end_error": self.end_error,
            "stray_leading_sleeps": list(self.stray_leading_sleeps),
            "attempts": [a.as_dict() for a in self.attempts],
        }


class SleepRecorder:
    """Collects requested backoff delays without ever sleeping.

    Doubles as the wall-clock guard: every recorded sleep checks the
    elapsed rehearsal time, so user code that loops (or sleeps for
    real via its own timer) is aborted instead of hanging the process.
    When ``event_log`` is provided, every validated sleep is appended
    to it as ``(\"sleep\", delay)`` for exact attempt pairing.
    """

    def __init__(self, wall_seconds: float = DEFAULT_WALL_SECONDS,
                 event_log: Optional[List] = None):
        if wall_seconds <= 0 or not math.isfinite(wall_seconds):
            raise PolicyError("wall_seconds must be a positive finite number")
        self.wall_seconds = wall_seconds
        self.delays: List[float] = []
        self._event_log = event_log if event_log is not None else []
        self._start = time.monotonic()

    def check_wall_clock(self) -> None:
        """Raise WallClockExceeded when the rehearsal's time budget is spent."""
        if time.monotonic() - self._start > self.wall_seconds:
            raise WallClockExceeded(
                f"rehearsal exceeded its {self.wall_seconds}s wall-clock guard; "
                "the code under test is looping or sleeping for real"
            )

    def __call__(self, seconds: float) -> None:
        if len(self.delays) >= MAX_RECORDED_EVENTS:
            raise WallClockExceeded(
                f"more than {MAX_RECORDED_EVENTS} sleeps requested; aborting the rehearsal"
            )
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise PolicyError(f"sleep() expects a number, got {type(seconds).__name__}")
        delay = float(seconds)
        if not math.isfinite(delay) or delay < 0:
            raise PolicyError(
                f"sleep() expects a finite delay >= 0, got {seconds!r} "
                "(negative or NaN delays mean broken backoff math)"
            )
        if delay > MAX_SLEEP_SECONDS:
            raise PolicyError(
                f"sleep() delay {delay}s exceeds the {MAX_SLEEP_SECONDS}s cap; "
                "broken backoff math would otherwise poison the report"
            )
        self.delays.append(delay)
        self._event_log.append(("sleep", delay))
        self.check_wall_clock()


class Rehearsal:
    """Run user retry code against a scripted timeline.

    ``fn`` must have signature ``fn(call, sleep) -> Any`` where ``call``
    is the scripted operation and ``sleep`` records backoff delays.
    """

    def __init__(self, scenario: Scenario, wall_seconds: float = DEFAULT_WALL_SECONDS):
        self.scenario = scenario
        self.wall_seconds = wall_seconds

    def run(self, fn: Callable[[ReplayCall, Callable[[float], None]], Any]) -> RehearsalResult:
        if not callable(fn):
            raise PolicyError("fn must be callable with signature fn(call, sleep)")
        events: List = []
        replay = ReplayCall.from_scenario(self.scenario)
        replay._event_log = events
        sleep = SleepRecorder(self.wall_seconds, event_log=events)
        result_value: Any = None
        end_error = ""
        success = False

        # Wall-clock guard wraps BOTH injected callables: user code that
        # loops without ever sleeping must still be aborted, so every
        # scripted call checks the elapsed budget too.
        def guarded_call() -> Any:
            sleep.check_wall_clock()
            return replay()

        try:
            result_value = fn(guarded_call, sleep)
            success = True
        except WallClockExceeded:
            raise
        except BackoffLabError as exc:
            end_error = f"{type(exc).__name__}: {exc}"
        except Exception as exc:  # noqa: BLE001 - harness records user-code errors
            end_error = f"{type(exc).__name__}: {exc}"

        sleeps_by_attempt, stray_leading = _pair_events(events)
        records = _records_from_replay(replay, sleep, sleeps_by_attempt)
        return RehearsalResult(
            scenario_name=self.scenario.name,
            attempts=records,
            delays=list(sleep.delays),
            success=success,
            result_value=result_value,
            end_error=end_error,
            seed=self.scenario.seed,
            sleeps_by_attempt=sleeps_by_attempt,
            stray_leading_sleeps=stray_leading,
        )


def _pair_events(events: List) -> "tuple[dict, List[float]]":
    """Attribute every recorded sleep to the most recent scripted call.

    A sleep that occurs before the first call cannot be a retry delay;
    it is returned separately as a leading stray instead of being
    mispaired with attempt 0.
    """
    sleeps_by_attempt: dict = {}
    stray_leading: List[float] = []
    last_call_index = None
    for event in events:
        if event[0] == "call":
            last_call_index = event[1]
        else:
            delay = event[1]
            if last_call_index is None:
                stray_leading.append(delay)
            else:
                sleeps_by_attempt.setdefault(last_call_index, []).append(delay)
    return sleeps_by_attempt, stray_leading


def _records_from_replay(
    call: ReplayCall, sleep: SleepRecorder, sleeps_by_attempt: dict
) -> List[AttemptRecord]:
    """Reconstruct per-attempt records from the ReplayCall transcript."""
    records: List[AttemptRecord] = []
    outcomes: List[str] = getattr(call, "_outcome_log", [])
    errors: List[str] = getattr(call, "_error_log", [])
    retry_afters: List[float] = getattr(call, "_retry_after_log", [])
    for i, outcome in enumerate(outcomes):
        attributed = sleeps_by_attempt.get(i, [])
        delay_after = sum(attributed) if attributed else None
        records.append(
            AttemptRecord(
                index=i,
                outcome=outcome,
                error=errors[i] if i < len(errors) else "",
                retry_after=retry_afters[i] if i < len(retry_afters) else 0.0,
                delay_after=delay_after,
            )
        )
    return records


class PolicyRunner:
    """Run a built-in policy against a scripted timeline.

    Deterministic: delays derive from ``random.Random(seed)``. When
    ``honor_retry_after`` is set, the delay after a rate_limited step is
    raised to at least the scripted Retry-After value.
    """

    def __init__(self, scenario: Scenario, policy: Optional[PolicyConfig] = None):
        self.scenario = scenario
        self.policy = policy if policy is not None else scenario.policy
        if self.policy is None:
            raise PolicyError(
                "no policy available: pass one, or add a 'policy:' block to the scenario"
            )

    def _build_policy(self, seed: int):
        rng = random.Random(seed)
        cfg = self.policy
        if cfg.kind == "fixed":
            return FixedPolicy(delay=cfg.base, rng=rng)
        return ExponentialPolicy(
            base=cfg.base,
            multiplier=cfg.multiplier,
            max_delay=cfg.max_delay,
            jitter=cfg.jitter,
            rng=rng,
        )

    def run(self, seed: Optional[int] = None) -> RehearsalResult:
        cfg = self.policy
        actual_seed = self.scenario.seed if seed is None else seed
        policy = self._build_policy(actual_seed)
        call = ReplayCall.from_scenario(self.scenario)
        records: List[AttemptRecord] = []
        delays: List[float] = []
        success = False
        end_error = ""

        for attempt_index in range(cfg.max_attempts):
            try:
                payload = call()
            except BackoffLabError as exc:
                retry_after = getattr(exc, "retry_after", 0.0)
                outcome = getattr(exc, "_outcome_name", "failure")
                records.append(
                    AttemptRecord(
                        index=attempt_index,
                        outcome=outcome,
                        error=f"{type(exc).__name__}: {exc}",
                        retry_after=retry_after,
                    )
                )
                end_error = f"{type(exc).__name__}: {exc}"
                # The delay that would follow THIS failure. No sleep is
                # recorded after the final permitted attempt because no
                # further attempt would happen.
                if attempt_index < cfg.max_attempts - 1:
                    delay = policy.next_delay(attempt_index, exc)
                    if cfg.honor_retry_after:
                        delay = apply_retry_after_floor(delay, exc)
                    delays.append(delay)
                    records[-1].delay_after = delay
                continue

            # Success.
            records.append(AttemptRecord(index=attempt_index, outcome="success", error=""))
            success = True
            break

        # Implicit pairing mirrors the harness semantics: a failed
        # attempt's recorded delay is the sleep directly after it.
        sleeps_by_attempt = {
            rec.index: [rec.delay_after]
            for rec in records
            if rec.delay_after is not None
        }

        return RehearsalResult(
            scenario_name=self.scenario.name,
            attempts=records,
            delays=delays,
            success=success,
            end_error=end_error,
            seed=actual_seed,
            sleeps_by_attempt=sleeps_by_attempt,
        )
