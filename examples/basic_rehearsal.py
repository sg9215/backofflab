"""Library usage: rehearse YOUR retry code against a scripted timeline.

Your retry function receives two callables:

- ``call()``       replays the scripted timeline (raises scripted errors)
- ``sleep(sec)``   records a backoff delay without ever sleeping for real

Run it:

    python examples/basic_rehearsal.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backofflab import (  # noqa: E402
    RateLimitedError,
    Rehearsal,
    ScriptedFailure,
    ScriptedTimeout,
    load_scenario,
)

TRANSIENT = (ScriptedFailure, ScriptedTimeout, RateLimitedError)


def exponential_retry(call, sleep):
    """The retry logic under test: exponential backoff, capped, 4 tries."""
    for attempt in range(4):
        try:
            return call()
        except TRANSIENT:
            if attempt == 3:
                raise
            delay = min(0.1 * (2**attempt), 1.0)
            sleep(delay)
    raise ScriptedFailure("unreachable")


def main() -> None:
    scenario = load_scenario("examples/scenarios/flaky-api.yaml")
    result = Rehearsal(scenario, wall_seconds=30).run(exponential_retry)

    print(f"success          : {result.success}")
    print(f"attempts used    : {result.attempts_used}")
    print(f"recorded delays  : {[round(d, 3) for d in result.delays]}")
    print(f"total backoff    : {result.total_backoff:.3f}s (simulated, not slept)")

    for record in result.attempts:
        note = f" -> sleep {record.delay_after:.3f}s" if record.delay_after is not None else ""
        print(f"  attempt {record.index + 1}: {record.outcome}{note}")


if __name__ == "__main__":
    main()
