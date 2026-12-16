"""Scenario loading and validation tests."""

import json

import pytest

from backofflab.errors import ScenarioError
from backofflab.scenario import (
    MAX_ALIASES,
    MAX_FILE_BYTES,
    MAX_TIMELINE_STEPS,
    load_scenario,
    validate_scenario_data,
)

VALID = {
    "name": "api-flaky",
    "timeline": ["timeout", "rate_limited", "success"],
    "exhaust_outcome": "failure",
    "policy": {
        "kind": "exponential",
        "base": 0.1,
        "multiplier": 2.0,
        "max_delay": 2.0,
        "jitter": "full",
        "honor_retry_after": True,
        "max_attempts": 5,
    },
    "asserts": {"eventually_succeeds": True, "no_immediate_retry": True},
    "repeat": 3,
    "seed": 7,
}


def test_minimal_valid_scenario():
    s = validate_scenario_data({"timeline": ["success"]})
    assert len(s.timeline) == 1
    assert s.name == "scenario"
    assert s.policy is None
    assert s.repeat == 1
    assert s.seed == 42


def test_full_valid_scenario():
    s = validate_scenario_data(VALID)
    assert s.name == "api-flaky"
    assert s.repeat == 3
    assert s.seed == 7
    assert s.policy.jitter == "full"
    assert s.policy.honor_retry_after is True
    assert [step.outcome for step in s.timeline] == ["timeout", "rate_limited", "success"]


def test_shorthand_and_dict_steps_mix():
    s = validate_scenario_data(
        {"timeline": ["failure", {"outcome": "rate_limited", "retry_after": 1.5}, "success"]}
    )
    assert s.timeline[1].retry_after == 1.5
    assert s.timeline[2].payload is None


def test_success_payload_preserved():
    s = validate_scenario_data({"timeline": [{"outcome": "success", "payload": {"ok": 1}}]})
    assert s.timeline[0].payload == {"ok": 1}


def test_missing_timeline_rejected():
    with pytest.raises(ScenarioError, match="missing required key 'timeline'"):
        validate_scenario_data({"name": "x"})


def test_unknown_top_level_key_rejected():
    with pytest.raises(ScenarioError, match="unknown key"):
        validate_scenario_data({"timeline": ["success"], "hax": True})


def test_unknown_outcome_rejected():
    with pytest.raises(ScenarioError, match="unknown outcome"):
        validate_scenario_data({"timeline": ["explode"]})


def test_non_string_timeline_rejected():
    with pytest.raises(ScenarioError, match="must be a list"):
        validate_scenario_data({"timeline": "success"})


def test_non_mapping_step_rejected():
    with pytest.raises(ScenarioError, match="string outcome or a mapping"):
        validate_scenario_data({"timeline": [42]})


def test_step_unknown_key_rejected():
    with pytest.raises(ScenarioError, match="unknown key"):
        validate_scenario_data({"timeline": [{"outcome": "failure", "url": "http://x"}]})


def test_step_missing_outcome_rejected():
    with pytest.raises(ScenarioError, match="missing required key 'outcome'"):
        validate_scenario_data({"timeline": [{"payload": 1}]})


def test_retry_after_only_on_rate_limited():
    with pytest.raises(ScenarioError, match="only valid on rate_limited"):
        validate_scenario_data({"timeline": [{"outcome": "failure", "retry_after": 1}]})


def test_payload_only_on_success():
    with pytest.raises(ScenarioError, match="only valid on success"):
        validate_scenario_data({"timeline": [{"outcome": "failure", "payload": 1}]})


def test_retry_after_bounds():
    for bad in (0.0, -1.0, 3601.0):
        with pytest.raises(ScenarioError):
            validate_scenario_data(
                {"timeline": [{"outcome": "rate_limited", "retry_after": bad}]}
            )
    s = validate_scenario_data({"timeline": [{"outcome": "rate_limited", "retry_after": 3600}]})
    assert s.timeline[0].retry_after == 3600


def test_nan_retry_after_rejected(tmp_path):
    # Unquoted .nan / .inf are genuine YAML float specials.
    for literal in (".nan", ".inf", "-.inf"):
        p = tmp_path / "nan.yaml"
        p.write_text(
            "timeline:\n  - outcome: rate_limited\n    retry_after: " + literal + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ScenarioError, match="finite|number"):
            load_scenario(p)
    # Quoted '.nan' is a string — also rejected as a type error.
    with pytest.raises(ScenarioError):
        validate_scenario_data(
            {"timeline": [{"outcome": "rate_limited", "retry_after": ".nan"}]}
        )


def test_error_text_must_be_string():
    with pytest.raises(ScenarioError, match="'error' must be a string"):
        validate_scenario_data({"timeline": [{"outcome": "failure", "error": 7}]})


def test_error_text_length_cap():
    with pytest.raises(ScenarioError, match="500"):
        validate_scenario_data({"timeline": [{"outcome": "failure", "error": "x" * 501}]})


def test_exhaust_outcome_validation():
    with pytest.raises(ScenarioError, match="exhaust_outcome"):
        validate_scenario_data({"timeline": ["failure"], "exhaust_outcome": "success"})
    s = validate_scenario_data({"timeline": ["failure"], "exhaust_outcome": "timeout"})
    assert s.exhaust_outcome == "timeout"


def test_policy_kind_validation():
    with pytest.raises(ScenarioError, match="policy.kind"):
        validate_scenario_data({"timeline": ["failure"], "policy": {"kind": "linear"}})


def test_policy_base_bounds():
    for bad in (0.0, -0.5, 3601.0):
        with pytest.raises(ScenarioError):
            validate_scenario_data({"timeline": ["failure"], "policy": {"base": bad}})


def test_policy_multiplier_floor():
    with pytest.raises(ScenarioError, match="multiplier"):
        validate_scenario_data(
            {"timeline": ["failure"], "policy": {"kind": "exponential", "multiplier": 0.5}}
        )


def test_policy_unknown_key_rejected():
    with pytest.raises(ScenarioError, match="unknown key"):
        validate_scenario_data({"timeline": ["failure"], "policy": {"kind": "fixed", "zzz": 1}})


def test_policy_jitter_mode_rejected():
    with pytest.raises(ScenarioError, match="jitter"):
        validate_scenario_data({"timeline": ["failure"], "policy": {"jitter": "chaotic"}})


def test_policy_max_attempts_range():
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["failure"], "policy": {"max_attempts": 0}})
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["failure"], "policy": {"max_attempts": 1001}})


def test_asserts_unknown_key_rejected():
    with pytest.raises(ScenarioError, match="unknown key"):
        validate_scenario_data({"timeline": ["failure"], "asserts": {"vibes": "good"}})


def test_asserts_attempts_max_range():
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["failure"], "asserts": {"attempts_max": 0}})


def test_asserts_delays_within_shape():
    with pytest.raises(ScenarioError, match="delays_within"):
        validate_scenario_data({"timeline": ["failure"], "asserts": {"delays_within": [1]}})
    with pytest.raises(ScenarioError, match="min must be <= max"):
        validate_scenario_data({"timeline": ["failure"], "asserts": {"delays_within": [2, 1]}})
    with pytest.raises(ScenarioError, match=">= 0"):
        validate_scenario_data({"timeline": ["failure"], "asserts": {"delays_within": [-1, 1]}})


def test_jitter_spread_requires_repeat():
    with pytest.raises(ScenarioError, match="repeat >= 2"):
        validate_scenario_data(
            {"timeline": ["failure"], "asserts": {"jitter_spread_min": 0.1}}
        )
    s = validate_scenario_data(
        {"timeline": ["failure"], "repeat": 2, "asserts": {"jitter_spread_min": 0.1}}
    )
    assert s.asserts.jitter_spread_min == 0.1


def test_repeat_and_seed_bounds():
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["success"], "repeat": 0})
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["success"], "seed": -1})


def test_bools_are_not_numbers():
    with pytest.raises(ScenarioError):
        validate_scenario_data(
            {"timeline": [{"outcome": "rate_limited", "retry_after": True}]}
        )
    with pytest.raises(ScenarioError):
        validate_scenario_data({"timeline": ["failure"], "repeat": True})


def test_timeline_length_cap():
    with pytest.raises(ScenarioError, match="limit"):
        validate_scenario_data({"timeline": ["failure"] * (MAX_TIMELINE_STEPS + 1)})


def test_duplicate_keys_rejected_yaml_and_json(tmp_path):
    p = tmp_path / "dup.yaml"
    p.write_text("name: a\nname: b\ntimeline:\n  - success\n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="duplicate mapping key"):
        load_scenario(p)
    j = tmp_path / "dup.json"
    j.write_text('{"name": "first", "name": "second", "timeline": ["success"]}',
                 encoding="utf-8")
    with pytest.raises(ScenarioError, match="duplicate mapping key"):
        load_scenario(j)  # JSON duplicates are rejected too, not shadowed


def test_deeply_nested_json_reports_scenario_error(tmp_path):
    # 400 KB, under the 1 MiB cap; json.loads must surface as a clean
    # ScenarioError, never a raw RecursionError traceback.
    p = tmp_path / "deep.json"
    p.write_text('{"timeline": ' + "[" * 200_000 + "]" * 200_000 + "}", encoding="utf-8")
    with pytest.raises(ScenarioError, match="deeply|invalid JSON"):
        load_scenario(p)


def test_complex_yaml_keys_rejected(tmp_path):
    # Unhashable mapping keys (? [a, b]: v) are rejected cleanly.
    p = tmp_path / "complexkey.yaml"
    p.write_text("? [a, b]\n: value\ntimeline: [success]\n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="complex keys|invalid YAML"):
        load_scenario(p)


def test_alias_false_positive_avoided(tmp_path):
    # A bare '*' inside quoted error strings is NOT an alias.
    steps = "\n".join(
        f'  - {{outcome: failure, error: "boom * bang {i}"}}' for i in range(40)
    )
    p = tmp_path / "stars.yaml"
    p.write_text(f"timeline:\n{steps}\n", encoding="utf-8")
    s = load_scenario(p)
    assert len(s.timeline) == 40


def test_fixed_policy_rejects_jitter():
    with pytest.raises(ScenarioError, match="jitter"):
        validate_scenario_data(
            {"timeline": ["failure"], "policy": {"kind": "fixed", "jitter": "full"}}
        )
    s = validate_scenario_data(
        {"timeline": ["failure"], "policy": {"kind": "fixed", "jitter": "none"}}
    )
    assert s.policy.jitter == "none"


def test_nameless_scenario_adopts_filename_stem(tmp_path):
    p = tmp_path / "my-flaky-test.yaml"
    p.write_text("timeline: [success]\n", encoding="utf-8")
    s = load_scenario(p)
    assert s.name == "my-flaky-test"


def test_nameless_json_scenario_adopts_stem(tmp_path):
    p = tmp_path / "from-json.json"
    p.write_text('{"timeline": ["success"]}', encoding="utf-8")
    assert load_scenario(p).name == "from-json"


def test_load_yaml_roundtrip(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text(json.dumps(VALID), encoding="utf-8")
    s = load_scenario(p)
    assert s.name == "api-flaky"


def test_load_json_roundtrip(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(VALID), encoding="utf-8")
    s = load_scenario(p)
    assert s.name == "api-flaky"


def test_load_missing_file(tmp_path):
    with pytest.raises(ScenarioError, match="not found"):
        load_scenario(tmp_path / "nope.yaml")


def test_load_directory(tmp_path):
    with pytest.raises(ScenarioError, match="directory"):
        load_scenario(tmp_path)


def test_load_empty_file(tmp_path):
    p = tmp_path / "empty.yaml"
    p.write_text("   \n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="empty"):
        load_scenario(p)


def test_load_oversized_file(tmp_path):
    p = tmp_path / "big.yaml"
    p.write_bytes(b"# " + b"A" * (MAX_FILE_BYTES + 1))
    with pytest.raises(ScenarioError, match="oversized|limit"):
        load_scenario(p)


def test_load_invalid_utf8(tmp_path):
    p = tmp_path / "bad.yaml"
    p.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ScenarioError, match="UTF-8"):
        load_scenario(p)


def test_load_invalid_yaml(tmp_path):
    p = tmp_path / "broken.yaml"
    p.write_text("timeline: [ {, \n", encoding="utf-8")
    with pytest.raises(ScenarioError, match="invalid YAML"):
        load_scenario(p)


def test_alias_cap_blunts_yaml_bomb(tmp_path):
    # Classic billionaire's laugh shape (small, safe file) — many aliases.
    lines = ["a0: &a0 1"]
    for i in range(1, MAX_ALIASES + 3):
        lines.append(f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]")
    lines.append("root: [*a%d]" % (MAX_ALIASES + 2))
    p = tmp_path / "bomb.yaml"
    p.write_text("timeline: [success]\n" + "\n".join(lines), encoding="utf-8")
    with pytest.raises(ScenarioError, match="anchors/aliases"):
        load_scenario(p)
