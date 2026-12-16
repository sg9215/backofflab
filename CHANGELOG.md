# Changelog

All notable changes to this project are documented in this file.
The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.0.0] - 2026-12-16

### Added
- Declarative failure-timeline scenarios in YAML/JSON with strict,
  fail-closed validation (caps on size, timeline length, aliases,
  numeric ranges; duplicate-key, NaN/Infinity and unknown-key rejection).
- `ReplayCall` engine: ordered scripted outcomes with exhaust handling.
- Library harness `Rehearsal`: injects `call`/`sleep` into user retry
  code; sleeps are recorded, never performed; wall-clock guard derives
  from BaseException so it cannot be swallowed by the code under test.
- Built-in policies: fixed and exponential with none/equal/full jitter,
  seeded `random.Random` for byte-identical determinism, Retry-After
  floor support, overflow-safe exponent clamping.
- Nine assertions: eventually_succeeds, attempts_max, attempts_exactly,
  total_backoff_max, total_backoff_min, delays_within,
  no_immediate_retry, retry_after_honored, jitter_spread_min.
- CLI: `check`, `rehearse`, `selfcheck`; JSON and Markdown reports;
  CI-friendly exit codes 0/1/2.
- 160 offline pytest tests including a dedicated adversarial file
  (alias bombs, deep nesting, hostile strings, infinite loops, CLI abuse).
- Demo pipeline (`demo/run_demo.py`) writing `demo-output/` reports,
  including a deliberately failing scenario to demonstrate honest FAIL
  reporting.

### Fixed (independent security review, pre-release)
- Deeply nested JSON scenarios surface as a clean `ScenarioError`
  (exit 2) instead of a raw `RecursionError` traceback (exit 1).
- Complex (unhashable) YAML mapping keys are rejected cleanly instead
  of crashing with a raw `TypeError`.
- Duplicate JSON keys are rejected like duplicate YAML keys (fail
  closed) instead of being silently shadowed.
- Harness sleeps are paired to attempts via an ordered event log: a
  retry loop that never sleeps now fails `no_immediate_retry` and
  `retry_after_honored` instead of passing vacuously, and a sleep
  requested before the first call no longer mispairs with attempt 0
  (reported separately as leading strays).
- Scenario names in terminal verdict lines are sanitized against
  ANSI/control-character injection.
- `kind: fixed` with an explicit non-none `jitter` is rejected instead
  of silently ignored.
- Nameless scenarios adopt the filename stem as documented; the alias
  pre-scan no longer misreads a bare `*` inside quoted strings as an
  alias; `build_checks` rejects an empty result list with a clear
  error; the wall-clock guard is documented as a tripwire, not a
  preemption watchdog.
