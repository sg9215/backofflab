"""End-to-end demo pipeline (CI smoke test).

Runs the three bundled scenarios through the real CLI path and one
library rehearsal, verifies each verdict matches its expectation, and
writes a combined Markdown report to ``demo-output/``.

Expected verdicts:
- flaky-api           PASS
- agent-429-storm     PASS
- budget-violation    FAIL  (deliberately impossible budget — proves the
                             engine detects retry storms instead of
                             always reporting PASS)

Exit code 0 only when every verdict matches its expectation.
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
from backofflab.cli import EXIT_CHECKS_FAILED, EXIT_OK, main as cli_main  # noqa: E402
from backofflab.rehearsal import PolicyRunner  # noqa: E402
from backofflab.report import build_checks, render_markdown  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = REPO_ROOT / "demo-output"

SCENARIOS = [
    ("examples/scenarios/flaky-api.yaml", EXIT_OK),
    ("examples/scenarios/agent-429-storm.yaml", EXIT_OK),
    ("examples/scenarios/budget-violation.yaml", EXIT_CHECKS_FAILED),
]


def library_rehearsal_section() -> str:
    scenario = load_scenario(REPO_ROOT / "examples/scenarios/flaky-api.yaml")

    def exponential_retry(call, sleep):
        transient = (ScriptedFailure, ScriptedTimeout, RateLimitedError)
        for attempt in range(4):
            try:
                return call()
            except transient:
                if attempt == 3:
                    raise
                sleep(min(0.1 * (2**attempt), 1.0))
        raise ScriptedFailure("unreachable")

    result = Rehearsal(scenario, wall_seconds=30).run(exponential_retry)
    lines = [
        "## library rehearsal (user retry code)",
        "",
        f"- success: {result.success}",
        f"- attempts used: {result.attempts_used}",
        f"- recorded delays (never slept): {[round(d, 3) for d in result.delays]}",
        f"- total simulated backoff: {result.total_backoff:.3f}s",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    OUT_DIR.mkdir(exist_ok=True)
    report_parts = ["# backofflab demo pipeline", ""]
    all_ok = True

    for rel_path, expected_code in SCENARIOS:
        scenario_path = REPO_ROOT / rel_path
        scenario = load_scenario(scenario_path)
        results = [PolicyRunner(scenario).run(seed=scenario.seed + i) for i in range(scenario.repeat)]
        checks = build_checks(scenario, results)
        verdict = "PASS" if expected_code == EXIT_OK else "FAIL"
        code = cli_main(["rehearse", str(scenario_path)])
        matched = code == expected_code
        all_ok = all_ok and matched
        status = "OK" if matched else "MISMATCH"
        print(f"demo: {scenario.name}: exit={code} expected={expected_code} [{status}]")
        report_parts.append(render_markdown(scenario, results, checks))
        report_parts.append("")

    report_parts.append(library_rehearsal_section())

    out_path = OUT_DIR / "demo-backofflab-report.md"
    out_path.write_text("\n".join(report_parts), encoding="utf-8")
    print(f"demo report written to {out_path}")

    if not all_ok:
        print("demo: at least one scenario did not produce its expected verdict")
        return 1
    print("demo: all scenarios behaved as designed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
