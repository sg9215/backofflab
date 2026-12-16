"""Result checks and report rendering.

``build_checks`` turns scenario assertions + structural invariants into
a list of named check results with PASS/FAIL and a human detail line.
Renderers emit JSON (machine) and Markdown (human) reports; the
Markdown renderer sanitizes scenario names and error text so a hostile
scenario cannot inject Markdown/HTML into the report file.
"""

from __future__ import annotations

import html
import json
import math
from dataclasses import dataclass
from statistics import mean, stdev
from typing import List, Optional, Sequence

from .rehearsal import RehearsalResult
from .scenario import Scenario

CONTROL_CHARS = "".join(chr(c) for c in range(0, 32)) + chr(127)


@dataclass
class Check:
    """One named PASS/FAIL check with a detail line."""

    name: str
    passed: bool
    detail: str

    def as_dict(self) -> dict:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


def sanitize_text(text: str, max_chars: int = 160) -> str:
    """Strip control characters and cap length (anti-injection for reports
    and terminal output)."""
    cleaned = "".join(ch for ch in text if ch not in CONTROL_CHARS)
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 1] + "…"
    return cleaned


def _md_escape(text: str, max_chars: int = 160) -> str:
    """Escape text for safe inclusion in a Markdown report.

    Scenario-derived strings are untrusted data: HTML/Markdown markup is
    escaped so a hostile scenario cannot inject markup, and table pipes
    are escaped so it cannot restructure the report tables.
    """
    cleaned = sanitize_text(text, max_chars)
    return html.escape(cleaned, quote=True).replace("|", "\\|")


def _format_delays(delays: Sequence[float]) -> str:
    if not delays:
        return "(no sleeps recorded)"
    return ", ".join(f"{d:.3f}" for d in delays)


def _cv(values: Sequence[float]) -> float:
    """Coefficient of variation; 0.0 when there is no spread to measure."""
    if len(values) < 2:
        return 0.0
    m = mean(values)
    if m <= 0:
        return 0.0
    return stdev(values) / m


def build_checks(
    scenario: Scenario, results: List[RehearsalResult]
) -> List[Check]:
    """Evaluate all scenario assertions against the rehearsal results.

    ``results`` has one entry per requested repetition (>= 1). Checks
    that reference spread or totals evaluate across all runs.
    """
    if not results:
        raise ValueError(
            "build_checks requires at least one RehearsalResult "
            "(scenario validation guarantees repeat >= 1; library callers "
            "must pass every run they performed)"
        )
    checks: List[Check] = []
    asserts = scenario.asserts

    # Structural invariant, always enforced: every run either succeeded
    # or recorded a terminal error. A silent, empty result is a bug.
    for i, res in enumerate(results):
        ok = res.attempts_used > 0 or bool(res.end_error)
        checks.append(
            Check(
                name=f"run_{i}_has_attempts",
                passed=ok,
                detail=(
                    f"run {i}: {res.attempts_used} attempt(s) recorded"
                    if ok
                    else f"run {i}: no attempts were recorded — the rehearsal produced nothing"
                ),
            )
        )

    if asserts.eventually_succeeds is not None:
        ok = all(r.success for r in results) if asserts.eventually_succeeds else all(
            not r.success for r in results
        )
        passed = [r.success for r in results]
        checks.append(
            Check(
                name="eventually_succeeds",
                passed=ok,
                detail=(
                    f"{sum(passed)}/{len(results)} run(s) succeeded "
                    f"(expected {'all' if asserts.eventually_succeeds else 'none'} to succeed)"
                ),
            )
        )

    if asserts.attempts_max is not None:
        worst = max(r.attempts_used for r in results)
        checks.append(
            Check(
                name="attempts_max",
                passed=worst <= asserts.attempts_max,
                detail=f"worst run used {worst} attempt(s); limit is {asserts.attempts_max}",
            )
        )

    if asserts.attempts_exactly is not None:
        counts = sorted({r.attempts_used for r in results})
        ok = all(r.attempts_used == asserts.attempts_exactly for r in results)
        checks.append(
            Check(
                name="attempts_exactly",
                passed=ok,
                detail=f"attempt counts across runs: {counts}; expected exactly "
                f"{asserts.attempts_exactly} in every run",
            )
        )

    if asserts.total_backoff_max is not None:
        worst = max(r.total_backoff for r in results)
        checks.append(
            Check(
                name="total_backoff_max",
                passed=worst <= asserts.total_backoff_max,
                detail=f"worst total backoff {worst:.3f}s; budget is "
                f"{asserts.total_backoff_max:.3f}s",
            )
        )

    if asserts.total_backoff_min is not None:
        best = min(r.total_backoff for r in results)
        checks.append(
            Check(
                name="total_backoff_min",
                passed=best >= asserts.total_backoff_min,
                detail=f"best total backoff {best:.3f}s; required minimum is "
                f"{asserts.total_backoff_min:.3f}s (guard against hammering the peer)",
            )
        )

    if asserts.delays_within is not None:
        lo, hi = asserts.delays_within
        offenders: List[str] = []
        for r in results:
            for d in r.delays:
                if not (lo <= d <= hi):
                    offenders.append(f"{d:.3f}s")
        checks.append(
            Check(
                name="delays_within",
                passed=not offenders,
                detail=(
                    f"all {sum(len(r.delays) for r in results)} delay(s) within "
                    f"[{lo:.3f}, {hi:.3f}]s"
                    if not offenders
                    else f"delay(s) outside [{lo:.3f}, {hi:.3f}]s: {', '.join(offenders[:8])}"
                ),
            )
        )

    if asserts.no_immediate_retry is not None:
        # Precise pairing semantics: an attempt "followed by another
        # attempt" (any non-final attempt) must have a recorded positive
        # wait directly after it. Sleeps before the first call are not
        # retry delays and cannot satisfy this.
        violations: List[str] = []
        for r in results:
            for rec in r.attempts[:-1]:
                if rec.outcome == "success":
                    continue
                attributed = r.sleeps_by_attempt.get(rec.index, [])
                if not attributed or any(d <= 0 for d in attributed):
                    violations.append(
                        f"seed {r.seed} attempt #{rec.index + 1} ({rec.outcome}) was "
                        "followed by another attempt without a recorded positive wait"
                    )
        ok = not violations if asserts.no_immediate_retry else bool(violations)
        checks.append(
            Check(
                name="no_immediate_retry",
                passed=ok,
                detail=(
                    "every failed attempt followed by a retry recorded a positive wait first"
                    if ok
                    else f"immediate retry detected: {'; '.join(violations[:8])}"
                ),
            )
        )

    if asserts.retry_after_honored is not None:
        # Retry-After applies to the wait BEFORE the next attempt: every
        # rate_limited attempt that is followed by another attempt must
        # record waits >= its Retry-After hint.
        violations: List[str] = []
        for r in results:
            for rec in r.attempts[:-1]:
                if rec.retry_after <= 0:
                    continue
                attributed = r.sleeps_by_attempt.get(rec.index, [])
                if not attributed:
                    violations.append(
                        f"seed {r.seed} attempt #{rec.index + 1} had Retry-After "
                        f"{rec.retry_after:.3f}s but retried without any recorded wait"
                    )
                else:
                    for d in attributed:
                        if d + 1e-9 < rec.retry_after:
                            violations.append(
                                f"seed {r.seed} attempt #{rec.index + 1} waited "
                                f"{d:.3f}s but Retry-After was {rec.retry_after:.3f}s"
                            )
        ok = not violations if asserts.retry_after_honored else bool(violations)
        checks.append(
            Check(
                name="retry_after_honored",
                passed=ok,
                detail=(
                    "every rate_limited attempt followed by a retry waited at least "
                    "its scripted Retry-After value"
                    if ok
                    else f"Retry-After violations: {'; '.join(violations[:8])}"
                ),
            )
        )

    if asserts.jitter_spread_min is not None:
        # Compare per-attempt-index delays across runs (same seed offsets
        # but different rng streams). Requires len(results) >= 2, which
        # scenario validation already enforces.
        by_index: dict = {}
        for r in results:
            for i, d in enumerate(r.delays):
                by_index.setdefault(i, []).append(d)
        observed_cvs = {i: _cv(vals) for i, vals in by_index.items() if len(vals) >= 2}
        worst_index = min(observed_cvs, key=lambda k: observed_cvs[k]) if observed_cvs else None
        worst_cv = observed_cvs[worst_index] if worst_index is not None else 0.0
        ok = worst_cv >= asserts.jitter_spread_min
        checks.append(
            Check(
                name="jitter_spread_min",
                passed=ok,
                detail=(
                    f"lowest per-index delay spread across {len(results)} runs is "
                    f"{worst_cv:.3f}; required >= {asserts.jitter_spread_min:.3f} "
                    "(near-zero spread means jitter is effectively off)"
                    if ok
                    else "delays are identical across runs — jitter is not active "
                    f"(lowest spread {worst_cv:.3f} < {asserts.jitter_spread_min:.3f})"
                ),
            )
        )

    return checks


def verdict_for(checks: Sequence[Check]) -> str:
    return "PASS" if checks and all(c.passed for c in checks) else "FAIL"


def render_json(
    scenario: Scenario, results: Sequence[RehearsalResult], checks: Sequence[Check]
) -> str:
    payload = {
        "tool": "backofflab",
        "scenario": sanitize_text(scenario.name),
        "runs": [r.as_dict() for r in results],
        "checks": [c.as_dict() for c in checks],
        "verdict": verdict_for(checks),
    }
    return json.dumps(payload, indent=2, sort_keys=True)


def render_markdown(
    scenario: Scenario, results: Sequence[RehearsalResult], checks: Sequence[Check]
) -> str:
    name = _md_escape(scenario.name, 80)
    lines: List[str] = []
    lines.append(f"# backofflab report — {name}")
    lines.append("")
    lines.append(f"**Verdict: {verdict_for(checks)}** — {len(results)} run(s), seed base {scenario.seed}")
    lines.append("")
    lines.append("| check | result | detail |")
    lines.append("|---|---|---|")
    for c in checks:
        flag = "PASS" if c.passed else "FAIL"
        lines.append(f"| {c.name} | {flag} | {_md_escape(c.detail)} |")
    lines.append("")
    for i, r in enumerate(results):
        lines.append(f"## run {i + 1} (seed {r.seed})")
        lines.append("")
        outcome = "succeeded" if r.success else "failed"
        tail = f" — {(_md_escape(r.end_error, 120))}" if r.end_error else ""
        lines.append(
            f"{r.attempts_used} attempt(s), {outcome}{tail}; "
            f"total backoff {r.total_backoff:.3f}s"
        )
        lines.append("")
        lines.append("| attempt | outcome | delay after (s) | note |")
        lines.append("|---|---|---|---|")
        for rec in r.attempts:
            delay = "—" if rec.delay_after is None else f"{rec.delay_after:.3f}"
            note = ""
            if rec.retry_after > 0:
                note = f"Retry-After {rec.retry_after:.3f}s"
            if rec.error:
                note = (note + "; " if note else "") + rec.error
            lines.append(f"| {rec.index + 1} | {rec.outcome} | {delay} | {_md_escape(note)} |")
        lines.append("")
    return "\n".join(lines)
