"""Command-line interface.

Commands:
- ``check SCENARIO``      validate a scenario file without running it
- ``rehearse SCENARIO``   run the rehearsal and enforce its assertions
- ``selfcheck``           offline engine invariants (used by CI)

Exit codes: 0 = all checks passed, 1 = rehearsal ran but at least one
check failed, 2 = bad input (unreadable/invalid scenario or flags).
This makes backofflab safe to gate CI pipelines.

The CLI performs no network access and never spawns subprocesses.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional, Sequence

from . import __version__
from .errors import BackoffLabError, PolicyError, ScenarioError
from .policies import MAX_DELAY_LIMIT, JITTER_MODES
from .rehearsal import PolicyRunner, RehearsalResult
from .report import build_checks, render_json, render_markdown, sanitize_text, verdict_for
from .scenario import (
    MAX_ATTEMPTS,
    MAX_REPEAT,
    MAX_RETRY_AFTER,
    PolicyConfig,
    Scenario,
    load_scenario,
)
from .selfcheck import run_selfcheck

EXIT_OK = 0
EXIT_CHECKS_FAILED = 1
EXIT_BAD_INPUT = 2


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="backofflab",
        description="Rehearse deterministic failure timelines against retry logic.",
    )
    parser.add_argument("--version", action="version", version=f"backofflab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    check = sub.add_parser("check", help="validate a scenario file without running it")
    check.add_argument("scenario", help="path to a YAML or JSON scenario")

    rehearse = sub.add_parser("rehearse", help="run a rehearsal and enforce its assertions")
    rehearse.add_argument("scenario", help="path to a YAML or JSON scenario")
    rehearse.add_argument(
        "--policy", choices=("fixed", "exponential"), help="override the policy kind"
    )
    rehearse.add_argument("--base", type=float, help="base delay in seconds")
    rehearse.add_argument("--multiplier", type=float, help="exponential multiplier (>= 1.0)")
    rehearse.add_argument(
        "--max-delay", type=float, dest="max_delay", help="delay cap in seconds"
    )
    rehearse.add_argument("--jitter", choices=JITTER_MODES, help="jitter mode")
    rehearse.add_argument(
        "--honor-retry-after",
        dest="honor_retry_after",
        action="store_true",
        default=None,
        help="wait at least the scripted Retry-After value after rate limits",
    )
    rehearse.add_argument(
        "--no-honor-retry-after",
        dest="honor_retry_after",
        action="store_false",
        help="ignore Retry-After hints when computing delays",
    )
    rehearse.add_argument(
        "--max-attempts", type=int, dest="max_attempts", help="attempts budget (1..%d)" % MAX_ATTEMPTS
    )
    rehearse.add_argument("--seed", type=int, help="base seed (default: scenario seed)")
    rehearse.add_argument("--repeat", type=int, help="runs to execute (default: scenario repeat)")
    rehearse.add_argument("--report", help="write a JSON report to this path")
    rehearse.add_argument("--markdown", help="write a Markdown report to this path")

    sub.add_parser("selfcheck", help="run offline engine invariants")
    return parser


def _apply_policy_overrides(cfg: PolicyConfig, args: argparse.Namespace) -> PolicyConfig:
    if args.policy is not None:
        cfg.kind = args.policy
    if args.base is not None:
        if not (0.0 < args.base <= MAX_RETRY_AFTER):
            raise PolicyError(f"--base must be > 0 and <= {MAX_RETRY_AFTER}, got {args.base}")
        cfg.base = args.base
    if args.multiplier is not None:
        if args.multiplier < 1.0:
            raise PolicyError(f"--multiplier must be >= 1.0, got {args.multiplier}")
        cfg.multiplier = args.multiplier
    if args.max_delay is not None:
        if not (0.0 < args.max_delay <= MAX_RETRY_AFTER):
            raise PolicyError(f"--max-delay must be > 0 and <= {MAX_RETRY_AFTER}, got {args.max_delay}")
        cfg.max_delay = args.max_delay
    if args.jitter is not None:
        cfg.jitter = args.jitter
    if args.honor_retry_after is not None:
        cfg.honor_retry_after = args.honor_retry_after
    if args.max_attempts is not None:
        if not (1 <= args.max_attempts <= MAX_ATTEMPTS):
            raise PolicyError(f"--max-attempts must be between 1 and {MAX_ATTEMPTS}")
        cfg.max_attempts = args.max_attempts
    return cfg


def _write_text(path: str, text: str, what: str) -> None:
    out = Path(path)
    if out.is_dir():
        raise BackoffLabError(f"{what} path is a directory: {out}")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise BackoffLabError(f"cannot write {what} to {out}: {exc}") from exc


def _cmd_check(args: argparse.Namespace) -> int:
    scenario = load_scenario(args.scenario)
    policy_note = (
        f"policy {scenario.policy.kind} (base={scenario.policy.base}, "
        f"jitter={scenario.policy.jitter}, max_attempts={scenario.policy.max_attempts})"
        if scenario.policy
        else "no policy block (use --policy on rehearse or add policy:)"
    )
    n_asserts = sum(
        1
        for v in vars(scenario.asserts).values()
        if v is not None
    )
    print(f"OK: scenario {scenario.name!r} is valid")
    print(f"    timeline steps: {len(scenario.timeline)}; {policy_note}")
    print(f"    assertions: {n_asserts}; repeat: {scenario.repeat}; seed: {scenario.seed}")
    return EXIT_OK


def _cmd_rehearse(args: argparse.Namespace) -> int:
    scenario: Scenario = load_scenario(args.scenario)

    # Policy resolution: scenario block -> CLI overrides. If neither a
    # scenario policy nor any override exists, fail with clear guidance.
    if scenario.policy is None and (
        args.policy is None
        and args.base is None
        and args.multiplier is None
        and args.max_delay is None
        and args.jitter is None
    ):
        raise ScenarioError(
            "scenario has no 'policy:' block and no policy flags were given; "
            "add a policy block or pass --policy/--base/--jitter"
        )
    if scenario.policy is None:
        scenario.policy = PolicyConfig()
    scenario.policy = _apply_policy_overrides(scenario.policy, args)

    if args.seed is not None:
        if not (0 <= args.seed <= 2**31 - 1):
            raise PolicyError(f"--seed must be between 0 and 2^31-1, got {args.seed}")
        scenario.seed = args.seed
    if args.repeat is not None:
        if not (1 <= args.repeat <= MAX_REPEAT):
            raise PolicyError(f"--repeat must be between 1 and {MAX_REPEAT}")
        scenario.repeat = args.repeat
    # jitter_spread_min was validated against the original repeat; if the
    # CLI lowers repeat below 2 the spread check would be meaningless.
    if scenario.asserts.jitter_spread_min is not None and scenario.repeat < 2:
        raise PolicyError(
            "scenario asserts jitter_spread_min; --repeat must stay >= 2"
        )

    runner = PolicyRunner(scenario)
    results: List[RehearsalResult] = [
        runner.run(seed=scenario.seed + i) for i in range(scenario.repeat)
    ]
    checks = build_checks(scenario, results)
    verdict = verdict_for(checks)

    for c in checks:
        print(f"  [{'PASS' if c.passed else 'FAIL'}] {c.name}: {sanitize_text(c.detail)}")
    # Sanitized: scenario names are untrusted and must not inject ANSI
    # escapes or control characters into CI logs / terminals.
    print(f"verdict: {verdict} ({sanitize_text(scenario.name, 80)}, {len(results)} run(s))")

    if args.report:
        _write_text(args.report, render_json(scenario, results, checks) + "\n", "JSON report")
        print(f"json report: {args.report}")
    if args.markdown:
        _write_text(args.markdown, render_markdown(scenario, results, checks) + "\n", "Markdown report")
        print(f"markdown report: {args.markdown}")

    return EXIT_OK if verdict == "PASS" else EXIT_CHECKS_FAILED


def _cmd_selfcheck(_args: argparse.Namespace) -> int:
    failures = run_selfcheck()
    if failures:
        for line in failures:
            print(f"  [FAIL] {line}", file=sys.stderr)
        print(f"selfcheck: {len(failures)} failure(s)")
        return EXIT_CHECKS_FAILED
    print("selfcheck: all invariants hold")
    return EXIT_OK


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "rehearse":
            return _cmd_rehearse(args)
        if args.command == "selfcheck":
            return _cmd_selfcheck(args)
        parser.error(f"unknown command {args.command!r}")
        return EXIT_BAD_INPUT  # pragma: no cover - parser.error exits
    except BackoffLabError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_BAD_INPUT


if __name__ == "__main__":
    sys.exit(main())
