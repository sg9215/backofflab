# Security Policy

## Security model

backofflab is an offline rehearsal tool: it reads scenario files,
replays scripted outcomes in-process, and writes reports. It never
opens network sockets, never spawns subprocesses, and never executes
code contained in scenario files or user data.

### Trust boundaries

| Input | Trust level | Handling |
|---|---|---|
| Scenario files (YAML/JSON) | untrusted | strict validation, hard caps, safe parsing only |
| Error/payload strings inside scenarios | untrusted data | carried inertly; HTML-escaped in Markdown reports; ASCII-safe in JSON |
| Report output paths | user-operated | written only where the operator points the CLI; directories rejected |
| Code under test (library harness) | operator-owned | runs in the operator's own process, bounded by the wall-clock guard |

### Hardening decisions

1. **Parsing**: a safe YAML loader subclass (safe_load semantics plus
   duplicate-key and complex-key rejection); JSON via :mod:`json` with
   the same duplicate-key rejection. Input capped at 1 MiB before
   parsing. YAML anchor/alias counts capped at 32 — alias expansion is
   the memory-amplification vector in otherwise-safe YAML ("billion
   laughs" family). Duplicate mapping keys are rejected rather than
   silently shadowed, in BOTH YAML and JSON. Deep-nesting payloads
   surface as a clean `ScenarioError` in both formats (RecursionError
   is converted, never allowed to crash the process), and complex
   (unhashable) YAML keys are rejected.
2. **Numeric hygiene**: every numeric field is checked finite and
   range-bounded. NaN and Infinity are rejected at every input path.
   Extreme exponents in delay math are clamped to `max_delay` instead
   of raising OverflowError (regression-tested).
3. **Fail-closed schema**: unknown keys are rejected at every level
   (root, timeline step, policy, asserts). A typo can never silently
   change the meaning of a rehearsal.
4. **Termination guarantees**: timeline capped at 10,000 steps,
   attempts capped at 1,000, repeats capped at 1,000, recorded sleeps
   capped at 100,000 and 3,600s magnitude, and a wall-clock guard that
   wraps BOTH injected callables. The guard's exception derives from
   `BaseException` deliberately, so `except Exception` in the code
   under test cannot swallow it.
5. **No execution surfaces**: no `eval`, no `exec`, no
   `subprocess`, no `shell=True`, no dynamic imports, no network
   modules imported anywhere in the package. The CLI intentionally
   does not load user Python files. Terminal output is sanitized
   against ANSI/control-character injection from scenario names.
6. **Report integrity**: scenario-derived strings are control-stripped,
   length-capped and HTML-escaped for Markdown; table pipes are escaped
   against structure injection. JSON reports round-trip under hostile
   payloads (tested).

### What backofflab does NOT protect against

- Bugs in the code under test itself — the harness records what your
  retry logic does; it cannot make it correct.
- Transport-layer failures (bad TLS, wrong URLs) — pair with a normal
  integration test for that layer.
- Code under test that blocks inside a single long operation without
  touching the injected `call`/`sleep` callables — the wall-clock
  guard is a tripwire evaluated at those callables, not a preemption
  watchdog.
- Report files opened in HTML-rendering viewers other than standard
  Markdown renderers; the escaping covers standard Markdown contexts.

## Reporting a vulnerability

Open a GitHub issue on this repository describing the malformed input
or behavior, including a minimal scenario file and the seed. Please do
not include real credentials in reproducers — backofflab needs none,
and none should ever appear in fixtures.
