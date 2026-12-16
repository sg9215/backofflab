"""CLI behavior and exit-code tests (runs via subprocess-free main())."""

import json

import pytest

from backofflab.cli import main

GOOD_SCENARIO = """
name: cli-good
timeline:
  - failure
  - success
policy:
  kind: fixed
  base: 0.1
  max_attempts: 3
asserts:
  eventually_succeeds: true
  total_backoff_max: 5.0
"""

FAILING_SCENARIO = """
name: cli-failing
timeline:
  - failure
  - failure
  - failure
  - failure
policy:
  kind: fixed
  base: 0.1
  max_attempts: 2
asserts:
  eventually_succeeds: true
"""

JITTER_SCENARIO = """
name: cli-jitter
timeline:
  - failure
  - success
policy:
  kind: exponential
  base: 0.1
  jitter: full
  max_attempts: 2
repeat: 4
asserts:
  jitter_spread_min: 0.05
"""


@pytest.fixture()
def good_scenario(tmp_path):
    p = tmp_path / "good.yaml"
    p.write_text(GOOD_SCENARIO, encoding="utf-8")
    return p


@pytest.fixture()
def failing_scenario(tmp_path):
    p = tmp_path / "failing.yaml"
    p.write_text(FAILING_SCENARIO, encoding="utf-8")
    return p


@pytest.fixture()
def jitter_scenario(tmp_path):
    p = tmp_path / "jitter.yaml"
    p.write_text(JITTER_SCENARIO, encoding="utf-8")
    return p


def test_check_valid_scenario(good_scenario, capsys):
    code = main(["check", str(good_scenario)])
    assert code == 0
    out = capsys.readouterr().out
    assert "valid" in out


def test_check_invalid_scenario(tmp_path, capsys):
    p = tmp_path / "bad.yaml"
    p.write_text("timeline: [nonsense]\n", encoding="utf-8")
    code = main(["check", str(p)])
    assert code == 2
    assert "error:" in capsys.readouterr().err


def test_check_missing_file(tmp_path, capsys):
    code = main(["check", str(tmp_path / "ghost.yaml")])
    assert code == 2


def test_rehearse_pass_exit_zero(good_scenario, capsys):
    code = main(["rehearse", str(good_scenario)])
    assert code == 0
    out = capsys.readouterr().out
    assert "verdict: PASS" in out
    assert "[PASS] eventually_succeeds" in out


def test_rehearse_failing_assert_exit_one(failing_scenario, capsys):
    code = main(["rehearse", str(failing_scenario)])
    assert code == 1
    out = capsys.readouterr().out
    assert "verdict: FAIL" in out


def test_rehearse_missing_scenario_policy(tmp_path, capsys):
    p = tmp_path / "nopolicy.yaml"
    p.write_text("timeline: [failure, success]\n", encoding="utf-8")
    code = main(["rehearse", str(p)])
    assert code == 2
    assert "policy" in capsys.readouterr().err.lower()


def test_rehearse_policy_flags_on_scenario_without_policy(tmp_path, capsys):
    p = tmp_path / "flags.yaml"
    p.write_text("timeline: [failure, success]\n", encoding="utf-8")
    code = main(["rehearse", str(p), "--policy", "fixed", "--base", "0.1",
                 "--max-attempts", "2"])
    assert code == 0
    assert "verdict: PASS" in capsys.readouterr().out


def test_rehearse_report_and_markdown_written(good_scenario, tmp_path, capsys):
    report = tmp_path / "out" / "report.json"
    md = tmp_path / "out" / "report.md"
    code = main(["rehearse", str(good_scenario), "--report", str(report),
                 "--markdown", str(md)])
    assert code == 0
    doc = json.loads(report.read_text(encoding="utf-8"))
    assert doc["verdict"] == "PASS"
    assert md.read_text(encoding="utf-8").startswith("# backofflab report")


def test_rehearse_report_to_directory_fails(tmp_path, good_scenario, capsys):
    target = tmp_path / "dir"
    target.mkdir()
    code = main(["rehearse", str(good_scenario), "--report", str(target)])
    assert code == 2


def test_rehearse_jitter_assert_passes(jitter_scenario, capsys):
    code = main(["rehearse", str(jitter_scenario)])
    assert code == 0
    assert "jitter_spread_min" in capsys.readouterr().out


def test_rehearse_flag_reducing_repeat_below_two_rejected(jitter_scenario, capsys):
    code = main(["rehearse", str(jitter_scenario), "--repeat", "1"])
    assert code == 2
    assert "repeat" in capsys.readouterr().err


def test_rehearse_invalid_flag_values(tmp_path, good_scenario, capsys):
    code = main(["rehearse", str(good_scenario), "--base", "0"])
    assert code == 2
    code = main(["rehearse", str(good_scenario), "--max-attempts", "0"])
    assert code == 2
    # argparse rejects unknown choice values with SystemExit(2)
    with pytest.raises(SystemExit) as exc:
        main(["rehearse", str(good_scenario), "--jitter", "sometimes"])
    assert exc.value.code == 2


def test_cli_deep_json_exit_code_2(tmp_path, capsys):
    """Regression (review Finding 1): hostile deep JSON must exit 2 with a
    clean error, never a raw RecursionError traceback with exit 1."""
    p = tmp_path / "deep.json"
    p.write_text('{"timeline": ' + "[" * 200_000 + "]" * 200_000 + "}", encoding="utf-8")
    code = main(["check", str(p)])
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "Traceback" not in err


def test_cli_complex_yaml_keys_exit_code_2(tmp_path, capsys):
    """Regression (review Finding 2): unhashable YAML mapping keys must
    exit 2 with a clean error, never a raw TypeError traceback."""
    p = tmp_path / "complexkey.yaml"
    p.write_text("? [a, b]\n: value\ntimeline: [success]\n", encoding="utf-8")
    code = main(["check", str(p)])
    assert code == 2
    err = capsys.readouterr().err
    assert err.startswith("error:")
    assert "Traceback" not in err


def test_cli_rehearse_stdout_is_sanitized(tmp_path, capsys):
    """Regression (review Finding 6): hostile names cannot inject ANSI
    escapes into the verdict line."""
    p = tmp_path / "evil.yaml"
    p.write_text(
        'name: "ansi\\x1b[31mINJECTED\\x1b[0m"\n'  # YAML double-quote: real ESC bytes
        "timeline: [failure, success]\n"
        "policy: {kind: fixed, base: 0.1, max_attempts: 2}\n",
        encoding="utf-8",
    )
    code = main(["rehearse", str(p)])
    assert code == 0
    out = capsys.readouterr().out
    verdict_line = [ln for ln in out.splitlines() if ln.startswith("verdict:")][0]
    assert "\x1b" not in verdict_line
    assert "INJECTED" in verdict_line  # text survives as inert data


def test_selfcheck_passes(capsys):
    code = main(["selfcheck"])
    assert code == 0
    assert "all invariants hold" in capsys.readouterr().out


def test_no_command_exits_nonzero():
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code != 0


def test_version_flag():
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
