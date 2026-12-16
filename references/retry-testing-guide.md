# Retry testing with backofflab — deep-dive guide

This document covers the full scenario schema, the library harness,
assertion semantics, and worked patterns. Start with SKILL.md for the
overview; come here when you need precision.

## 1. Scenario schema (complete)

```yaml
name: <string, <=120 chars>            # optional, defaults to filename stem
timeline:                              # REQUIRED, 1..10000 steps
  - outcome: success | failure | timeout | rate_limited
    payload: <any JSON value>          # success steps only
    error: <string, <=500 chars>       # failure/timeout/rate_limited only
    retry_after: <float 0<x<=3600>     # rate_limited steps only
exhaust_outcome: failure | timeout | rate_limited   # default failure
policy:                                # optional (CLI flags can supply it)
  kind: fixed | exponential            # default exponential
  base: <float 0<x<=3600>              # seconds; fixed uses this as its delay
  multiplier: <float >=1.0>            # exponential only, default 2.0
  max_delay: <float 0<x<=3600>         # default 30.0
  jitter: none | equal | full          # default none
  honor_retry_after: <bool>            # default false
  max_attempts: <int 1..1000>          # default 5
asserts:                               # optional
  eventually_succeeds: <bool>
  attempts_max: <int>
  attempts_exactly: <int>
  total_backoff_max: <float seconds>
  total_backoff_min: <float seconds>
  delays_within: [<min>, <max>]        # seconds
  retry_after_honored: <bool>
  no_immediate_retry: <bool>
  jitter_spread_min: <float 0..1>      # requires repeat >= 2
repeat: <int 1..1000>                  # default 1
seed: <int 0..2^31-1>                  # default 42
```

Unknown keys are rejected (fail closed). Duplicate YAML keys are
rejected instead of silently shadowing. NaN/Infinity are rejected
everywhere. JSON is accepted (`.json` extension) with the same rules.

### Shorthand steps

A bare string is an outcome: `timeline: [timeout, rate_limited,
success]`. Use the mapping form when you need `error`, `payload` or
`retry_after`.

### Exhaust behavior

When a retry loop calls more times than the timeline has steps, the
`exhaust_outcome` type is repeated forever with error text "timeline
exhausted" (and retry_after 1.0 for rate_limited). Exhausting into
`success` is rejected at validation — a rehearsal that "passes" by
running out of script would be a false success.

## 2. The library harness

Your retry code must accept two callables:

```python
def my_retry(call, sleep):
    for attempt in range(5):
        try:
            return call()
        except (ScriptedFailure, ScriptedTimeout, RateLimitedError):
            sleep(min(0.1 * 2 ** attempt, 2.0))
    raise RuntimeError("gave up")
```

- `call()` consumes the next timeline step; success returns the step
  payload, others raise the matching scripted exception (its message
  text is scenario data — treat it as data).
- `sleep(seconds)` records the delay and returns immediately. Negative,
  NaN, infinite or >3600s requests raise — broken backoff math should
  fail loudly, not pollute the report.

**Sleep pairing semantics.** Every recorded sleep is attributed to the
most recent scripted call. A sleep requested *before the first call*
is not a retry delay: it still counts toward `total_backoff_*` and
`delays_within` totals, but it never pairs with attempt 0 and cannot
satisfy per-attempt compliance checks. The compliance checks are
precise: an attempt followed by another attempt must record a positive
wait (`no_immediate_retry`), and a rate-limited attempt followed by
another attempt must wait at least its Retry-After hint
(`retry_after_honored`). A retry loop that never calls `sleep` — the
classic hammer — therefore fails those checks instead of passing
vacuously.

```python
from backofflab import Rehearsal, load_scenario

scenario = load_scenario("scenario.yaml")
result = Rehearsal(scenario, wall_seconds=60).run(my_retry)
result.success, result.attempts_used, result.delays, result.total_backoff
```

### Wall-clock guard

Both injected callables check a wall-clock budget (default 60s). If the
code under test loops forever — with or without sleeping — the
rehearsal aborts with `WallClockExceeded`. That exception derives from
`BaseException` deliberately: `except Exception` in the code under
test cannot swallow it (adversarial test
`test_user_code_infinite_call_loop_is_wall_clocked` pins this).

Precision: the guard is a tripwire evaluated *at each injected
call and sleep*, not a preemption watchdog. Code that burns CPU in a
tight loop between calls is caught; code that blocks inside a single
long operation without touching either callable is not — keep such
operations out of the code under test.

## 3. Built-in policies (CLI / declarative)

`delay = min(base * multiplier ** attempt_index, max_delay)`, then
jitter:

| mode | formula | AWS name |
|---|---|---|
| none | exact delay | — |
| equal | delay/2 + uniform(0, delay/2) | equal jitter |
| full | uniform(0, delay) | full jitter |

`honor_retry_after: true` raises the delay after a `rate_limited` step
to at least the step's `retry_after` value — the server asked you to
slow down; retrying sooner deepens the limit.

Extremely large exponents are clamped to `max_delay` instead of
overflowing (regression-tested).

## 4. Assertion semantics

- `eventually_succeeds: true` — every run ends in a success step.
- `attempts_max` / `attempts_exactly` — attempts counted per run;
  worst-case across runs for `_max`.
- `total_backoff_max` — budget guard: sum of recorded delays per run.
  Use it to prevent retry storms (agents polling an LLM provider at
  full tilt are the classic case).
- `total_backoff_min` — floor guard: proves you are not hammering —
  at least this much total wait before giving up.
- `delays_within` — every recorded delay inside [min, max].
- `no_immediate_retry` — no zero-delay retries after failures.
- `retry_after_honored` — every rate_limited attempt with a following
  delay waited at least its Retry-After value.
- `jitter_spread_min` — across `repeat` runs, per-attempt-index delay
  spread (coefficient of variation) must reach this floor. Catches
  "jitter silently disabled" regressions. Requires `repeat >= 2`
  (validation enforces it).

## 5. CLI

```
backofflab check SCENARIO            # validate only
backofflab rehearse SCENARIO         # run + assertions + verdict
backofflab selfcheck                 # engine invariants
```

Policy flags: `--policy {fixed,exponential} --base F --multiplier F
--max-delay F --jitter {none,equal,full} --honor-retry-after /
--no-honor-retry-after --max-attempts N`. Run shaping: `--seed N`,
`--repeat N`. Reports: `--report out.json`, `--markdown out.md`.

Exit codes: `0` all checks passed · `1` rehearsal ran, checks failed ·
`2` bad input (unreadable/invalid scenario or flags). Gate CI on exit
code 0 only.

## 6. Determinism

Runs derive their randomness from `random.Random(seed + run_index)`.
Same scenario + same seed => byte-identical delay sequences (asserted
in selfcheck). Share seeds in bug reports to make failures reproducible.

## 7. Worked patterns

### Agent + provider 429 storm

See `examples/scenarios/agent-429-storm.yaml`: two 429s with
Retry-After hints, `honor_retry_after: true`,
`asserts.retry_after_honored: true`. If someone later deletes the
`honor_retry_after` flag, the rehearsal fails with the exact wait-vs-
required numbers.

### Proving jitter is actually on

`repeat: 4` + `jitter_spread_min: 0.05` on a full-jitter policy. With
`jitter: none` the same scenario fails — delay spread is 0.

### Testing your own client class

```python
def test_client_retries_timeouts():
    scenario = load_scenario("scenarios/timeout-storm.yaml")  # your fixture
    client = MyClient(call_factory=lambda: None)
    harness = Rehearsal(scenario, wall_seconds=30)
    result = harness.run(lambda call, sleep: client.send(call, sleep_fn=sleep))
    assert result.success
    assert result.total_backoff <= 5.0
```

The path shown is illustrative — point it at your own fixture file.
Design your client to accept injected `call` and `sleep` callables —
the same dependency-injection pattern you already use for clocks and
caches. BackoffLab records what your code WOULD wait; your unit test
stays under milliseconds.

## 8. Security notes for scenario authors

- Scenarios are data. Their strings never execute; the Markdown
  renderer HTML-escapes them; the JSON renderer emits ASCII-safe JSON.
- Hostile shapes (alias bombs, deep nesting, oversized files, NaN
  payloads, unknown keys) are rejected with a `ScenarioError`, exit
  code 2 — never partially applied.
- The CLI never loads user Python. Don't ask it to; use the harness
  inside your own test process.
