<p align="center"><img src="assets/banner.png" alt="backofflab" width="880"></p>

# BackoffLab

**Rehearse failures before they happen — deterministic timelines for retry logic, offline.**

BackoffLab replays a declarative failure timeline (timeouts, 5xx blips, 429s with
Retry-After hints) against your retry code or a built-in backoff policy, records
every simulated sleep instead of performing it, and enforces assertions on the
result: attempt budgets, delay bounds, total-backoff budgets, Retry-After
compliance and jitter spread. Same scenario + same seed = byte-identical run.

<p align="center">
  <a href="https://github.com/sg9215/backofflab/actions/workflows/ci.yml"><img src="https://github.com/sg9215/backofflab/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/license-MIT-blue" alt="License: MIT">
  <img src="https://img.shields.io/badge/python-3.10%2B-blue" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/dependencies-1%20%28pyyaml%29-blue" alt="Dependencies: 1 (pyyaml)">
  <img src="https://img.shields.io/badge/tests-160-brightgreen" alt="Tests: 160 passing">
</p>

## Why

Retry and backoff code is some of the least-tested logic in production
systems, because the honest way to exercise it is slow and flaky:

- Running real backoff means real sleeps — a 5-attempt exponential curve
  with base 1s costs 31 wall-clock seconds per test.
- Disabling the waits for tests (the most common workaround) removes the
  actual logic under test from the loop.
- Network-level fault proxies (Toxiproxy, WireMock, MockServer) are
  powerful but heavyweight: extra processes, sockets, Docker, and
  inherently non-deterministic timing.
- Jitter is random by design, so jitter bounds are rarely asserted at
  all — regressions that silently disable jitter go unnoticed.

BackoffLab attacks the problem at the logic layer instead of the network
layer: the timeline is data, sleeps are recorded (never performed), and
every assertion is evaluated deterministically from a seed.

## What makes it different

| | BackoffLab | Toxiproxy / WireMock | VCR-style record/replay |
|---|---|---|---|
| Layer under test | retry/backoff logic | network transport | HTTP request/response |
| Needs sockets/processes | no | yes | recorded cassettes |
| Deterministic | yes (seeded) | no | partially |
| Sleeps performed | never | n/a | n/a |
| Jitter-spread assertion | built-in | no | no |
| Retry-After compliance check | built-in | no | no |
| Runs in | milliseconds, in-process | seconds, with infra | with fixtures |

No other tool in this portfolio (or the wider Python ecosystem checked
during research) provides seeded, offline, in-process failure-timeline
rehearsals with retry-budget assertions.

## Features

- **Declarative timelines** — YAML/JSON: `timeout`, `failure`,
  `rate_limited` (with Retry-After), `success`, in any order.
- **Two ways to test** — the library harness drives *your* retry code
  (dependency-injected `call`/`sleep`); the CLI drives built-in
  fixed/exponential policies with none/equal/full jitter.
- **Nine assertions** — eventually-succeeds, attempts max/exact, total
  backoff budget (max *and* min), delay bounds, no-immediate-retry,
  Retry-After compliance, and jitter spread across seeded runs.
- **Deterministic** — every run derives from `seed + run_index`;
  identical seeds produce identical delay sequences.
- **CI-friendly** — `PASS`/`FAIL` verdict, exit codes 0/1/2, JSON and
  Markdown reports.
- **Hardened input handling** — 1 MiB input cap, 10k timeline cap,
  YAML alias-bomb rejection, duplicate-key rejection, NaN/Infinity
  rejection, unknown-key rejection (fail closed).

## Architecture

```
scenario.yaml ──► scenario.py (strict validation, caps, safe_load)
                     │
                     ▼
              timeline.py  ReplayCall  ──── scripted outcomes in order
                     │
        ┌────────────┴────────────┐
        ▼                         ▼
 rehearsal.py                policies.py
 Rehearsal (your code,       fixed/exponential + jitter
 injected call/sleep,        (seeded rng, Retry-After floor)
 wall-clock guard)
        │                         │
        └────────────┬────────────┘
                     ▼
                RehearsalResult (attempts, recorded delays)
                     │
                     ▼
               report.py ──► checks (9 assertions) ──► verdict
                                  │
                        JSON / Markdown reports
```

Dependencies: **1 runtime dependency (PyYAML)**. Everything else is
stdlib. Python 3.10+.

## Installation

```bash
git clone https://github.com/sg9215/backofflab.git
cd backofflab
pip install pyyaml        # the only runtime dependency
# optional, for tests:
pip install pytest
```

No compiled extensions, no services, no network access at runtime.

## Usage

### CLI — rehearse a built-in policy against a timeline

```bash
python3 -m backofflab check examples/scenarios/flaky-api.yaml
python3 -m backofflab rehearse examples/scenarios/flaky-api.yaml --markdown report.md
```

Output (excerpt):

```
  [PASS] run_0_has_attempts: run 0: 3 attempt(s) recorded
  [PASS] eventually_succeeds: 3/3 run(s) succeeded (expected all to succeed)
  [PASS] total_backoff_max: worst total backoff 0.149s; budget is 4.000s
  [PASS] no_immediate_retry: no zero-delay retries detected
verdict: PASS (flaky-api, 3 run(s))
```

Override the policy from flags without touching the file:

```bash
python3 -m backofflab rehearse examples/scenarios/agent-429-storm.yaml \
    --policy exponential --base 0.25 --jitter equal --honor-retry-after
```

### Library — rehearse your own retry code

```python
from backofflab import Rehearsal, ScriptedFailure, ScriptedTimeout, load_scenario

TRANSIENT = (ScriptedFailure, ScriptedTimeout,)

def exponential_retry(call, sleep):
    """call() replays the timeline; sleep() records, never sleeps."""
    for attempt in range(4):
        try:
            return call()
        except TRANSIENT:
            delay = min(0.1 * (2 ** attempt), 1.0)
            sleep(delay)
    raise ScriptedFailure("gave up")

scenario = load_scenario("examples/scenarios/flaky-api.yaml")
result = Rehearsal(scenario, wall_seconds=30).run(exponential_retry)

print(result.success)        # True
print(result.delays)         # [0.1, 0.2] — simulated, not slept
print(result.total_backoff)  # 0.300
```

A runnable version lives in `examples/basic_rehearsal.py`.

### A scenario file

```yaml
name: agent-429-storm
timeline:
  - outcome: rate_limited
    error: "429 too many requests"
    retry_after: 1.0
  - outcome: rate_limited
    retry_after: 0.5
  - success
policy:
  kind: exponential
  base: 0.25
  jitter: equal
  honor_retry_after: true
  max_attempts: 4
asserts:
  eventually_succeeds: true
  retry_after_honored: true
  total_backoff_max: 6.0
seed: 7
repeat: 4
```

The full schema with every assertion explained:
[references/retry-testing-guide.md](references/retry-testing-guide.md).

### Configuration

No config file by design — scenarios are self-contained. The CLI
inherits defaults from the scenario's `policy:`/`asserts:` blocks and
overrides from flags. Agents integrating the skill should read
[SKILL.md](SKILL.md).

## Security model

- **Offline by construction.** The engine imports no network modules,
  never spawns subprocesses, and never executes code from scenario
  files. The CLI deliberately does not load user Python — rehearsing
  first-party code is the library harness's job, in your test process.
- **Scenario files are untrusted data.** Parsing is hardened:
  `yaml.safe_load` only, input capped at 1 MiB *before* parsing,
  YAML anchor/alias bombs rejected (the memory-amplification vector),
  duplicate mapping keys rejected, NaN/Infinity rejected, unknown keys
  rejected, timeline capped at 10k steps.
- **Unbreakable harness.** The wall-clock guard wraps both injected
  callables and its exception derives from `BaseException`, so code
  under test cannot swallow it with `except Exception`. Recorded sleeps
  are capped (count and magnitude) against runaway loops.
- **Report integrity.** Scenario-derived strings are HTML-escaped in
  Markdown reports and table-pipe-escaped against structure injection;
  JSON reports are ASCII-safe and round-trip cleanly.
- **No secrets.** No credentials anywhere, nothing to leak; the tool
  transmits nothing anywhere.

Details and hardening decisions: [SECURITY.md](SECURITY.md).

## Testing

```bash
python -m pytest tests/ -q          # 160 tests, offline, ~3s
python3 -m backofflab selfcheck     # engine invariants
python3 demo/run_demo.py            # end-to-end pipeline -> demo-output/
python3 examples/basic_rehearsal.py # library walkthrough
```

The suite includes a dedicated adversarial file (`tests/test_adversarial.py`):
alias bombs, deep-nesting payloads, oversized timelines, hostile control
characters, prompt-injection-shaped error text, infinite user loops (with
and without sleeps), and CLI abuse paths. Every discovered bug during
development has a pinned regression test.

## Known limitations

- Built-in policies cover fixed and exponential curves; custom curves
  belong in the library harness with your own delay function.
- The harness tests logic, not the transport: it will not catch a bad
  TLS configuration or a wrong URL. Pair it with one integration test
  against a sandbox, not a proxy farm.
- Scenario names and error texts are capped (120 / 500 chars); longer
  narratives belong in your docs, not the fixture.
- Python 3.10+ only (dataclass slots-free usage, `str | Path` unions).

## License

MIT — see [LICENSE](LICENSE).

## Contributing

Bug reports with a minimal scenario file + seed are the highest-value
contributions: determinism means they reproduce everywhere. See
[CONTRIBUTING.md](CONTRIBUTING.md).
