"""Scenario loading and strict validation.

A scenario is a YAML or JSON document describing a failure timeline and,
optionally, a built-in retry policy and the assertions to enforce.

Security posture (see SECURITY.md in the repo root):

- Only ``yaml.safe_load`` is used; arbitrary object construction is
  impossible. JSON input goes through :mod:`json`, which is immune to
  YAML-specific attacks.
- Input is capped at ``MAX_FILE_BYTES`` before parsing to blunt
  memory-exhaustion ("billion laughs" style) payloads.
- YAML anchors/aliases are counted on the raw text and rejected beyond
  ``MAX_ALIASES``; alias expansion is the memory-amplification vector
  in otherwise-safe YAML parsing.
- Duplicate mapping keys are rejected instead of silently shadowed.
- The timeline is capped at ``MAX_TIMELINE_STEPS`` steps.
- Every numeric field is checked to be finite and inside a sane range;
  NaN/Infinity payloads are rejected.
- Unknown keys are rejected (fail closed against typos silently
  changing meaning).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from .errors import ScenarioError

MAX_FILE_BYTES = 1_048_576          # 1 MiB raw input cap
MAX_TIMELINE_STEPS = 10_000         # timeline length cap
MAX_ALIASES = 32                    # YAML anchor/alias count cap
MAX_NAME_CHARS = 120                # scenario name length cap
MAX_RETRY_AFTER = 3600.0            # scripted Retry-After ceiling (seconds)
MAX_ATTEMPTS = 1000                 # policy max_attempts ceiling
MAX_REPEAT = 1000                   # repetition ceiling

VALID_OUTCOMES = ("success", "failure", "timeout", "rate_limited")
JITTER_MODES = ("none", "equal", "full")

STEP_KEYS = frozenset({"outcome", "payload", "error", "retry_after"})
TOP_KEYS = frozenset(
    {"name", "timeline", "exhaust_outcome", "policy", "asserts", "repeat", "seed"}
)
POLICY_KEYS = frozenset(
    {"kind", "base", "multiplier", "max_delay", "jitter", "honor_retry_after", "max_attempts"}
)
ASSERT_KEYS = frozenset(
    {
        "eventually_succeeds",
        "attempts_max",
        "attempts_exactly",
        "total_backoff_max",
        "total_backoff_min",
        "delays_within",
        "retry_after_honored",
        "no_immediate_retry",
        "jitter_spread_min",
    }
)


class _DuplicateKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate and complex mapping keys."""


def _construct_mapping_check(loader: yaml.Loader, node: yaml.Node, deep: bool = False):
    mapping = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in mapping
        except TypeError:
            # YAML allows complex (unhashable) keys like ? [a, b]; they
            # cannot participate in the duplicate check and are rejected.
            raise yaml.constructor.ConstructorError(
                None, None,
                f"unhashable mapping key of type {type(key).__name__} in scenario "
                "(complex keys are rejected)",
                key_node.start_mark,
            )
        if duplicate:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate mapping key {key!r} in scenario", key_node.start_mark,
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DuplicateKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping_check
)


def _count_yaml_aliases(raw_text: str) -> int:
    """Count anchor/alias occurrences on raw text (cheap pre-scan).

    YAML anchors look like ``&name`` and aliases like ``*name``. Only
    identifier-shaped tokens count, so a bare ``*`` or ``&`` inside a
    quoted string (e.g. ``"boom * bang"``) is not misdiagnosed as an
    alias. A bomb needs *many* aliases; legitimate scenarios need none.
    """
    import re
    token_re = re.compile(r"^[&*][A-Za-z0-9_-]+$")
    count = 0
    for line in raw_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        for token in stripped.split():
            if token_re.match(token):
                count += 1
                if count > MAX_ALIASES:
                    return count
    return count


def _check_finite_number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScenarioError(f"{what} must be a number, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise ScenarioError(f"{what} must be finite (got {value!r}); NaN/Infinity are rejected")
    return num


def _check_bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise ScenarioError(f"{what} must be true or false, got {value!r}")
    return value


def _check_int(value: Any, what: str, lo: int, hi: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ScenarioError(f"{what} must be an integer, got {type(value).__name__}")
    if not (lo <= value <= hi):
        raise ScenarioError(f"{what} must be between {lo} and {hi}, got {value}")
    return value


@dataclass
class TimelineStep:
    """One scripted call outcome."""

    outcome: str
    payload: Any = None
    error: str = "scripted failure"
    retry_after: float = 0.0


@dataclass
class PolicyConfig:
    """Validated built-in retry policy configuration."""

    kind: str = "exponential"           # fixed | exponential
    base: float = 0.1
    multiplier: float = 2.0             # exponential only
    max_delay: float = 30.0
    jitter: str = "none"                # none | equal | full
    honor_retry_after: bool = False
    max_attempts: int = 5


@dataclass
class AssertsConfig:
    """Validated assertions to enforce on rehearsal results."""

    eventually_succeeds: Optional[bool] = None
    attempts_max: Optional[int] = None
    attempts_exactly: Optional[int] = None
    total_backoff_max: Optional[float] = None
    total_backoff_min: Optional[float] = None
    delays_within: Optional[Tuple[float, float]] = None
    retry_after_honored: Optional[bool] = None
    no_immediate_retry: Optional[bool] = None
    jitter_spread_min: Optional[float] = None


@dataclass
class Scenario:
    """A fully validated rehearsal scenario."""

    timeline: List[TimelineStep]
    exhaust_outcome: str = "failure"
    name: str = "scenario"
    policy: Optional[PolicyConfig] = None
    asserts: AssertsConfig = field(default_factory=AssertsConfig)
    repeat: int = 1
    seed: int = 42


def _parse_step(raw: Any, index: int) -> TimelineStep:
    if isinstance(raw, str):
        if raw not in VALID_OUTCOMES:
            raise ScenarioError(
                f"timeline step {index}: unknown outcome {raw!r}; "
                f"valid outcomes: {', '.join(VALID_OUTCOMES)}"
            )
        return TimelineStep(outcome=raw)

    if not isinstance(raw, dict):
        raise ScenarioError(
            f"timeline step {index} must be a string outcome or a mapping, "
            f"got {type(raw).__name__}"
        )

    unknown = set(raw) - STEP_KEYS
    if unknown:
        raise ScenarioError(
            f"timeline step {index} has unknown key(s): {sorted(map(str, unknown))}; "
            f"valid keys: {sorted(STEP_KEYS)}"
        )
    if "outcome" not in raw:
        raise ScenarioError(f"timeline step {index} is missing required key 'outcome'")

    outcome = raw["outcome"]
    if outcome not in VALID_OUTCOMES:
        raise ScenarioError(
            f"timeline step {index}: unknown outcome {outcome!r}; "
            f"valid outcomes: {', '.join(VALID_OUTCOMES)}"
        )

    error = raw.get("error", "scripted failure")
    if not isinstance(error, str):
        raise ScenarioError(f"timeline step {index}: 'error' must be a string")
    if len(error) > 500:
        raise ScenarioError(f"timeline step {index}: 'error' text longer than 500 chars")

    retry_after = 0.0
    if "retry_after" in raw:
        retry_after = _check_finite_number(raw["retry_after"], f"timeline step {index} retry_after")
        if not (0.0 < retry_after <= MAX_RETRY_AFTER):
            raise ScenarioError(
                f"timeline step {index}: retry_after must be > 0 and <= {MAX_RETRY_AFTER} seconds, "
                f"got {retry_after}"
            )
        if outcome != "rate_limited":
            raise ScenarioError(
                f"timeline step {index}: 'retry_after' is only valid on rate_limited steps"
            )

    if "payload" in raw and outcome != "success":
        raise ScenarioError(
            f"timeline step {index}: 'payload' is only valid on success steps"
        )

    return TimelineStep(
        outcome=outcome,
        payload=raw.get("payload"),
        error=error,
        retry_after=retry_after,
    )


def _parse_policy(raw: Any) -> PolicyConfig:
    if not isinstance(raw, dict):
        raise ScenarioError("policy must be a mapping")
    unknown = set(raw) - POLICY_KEYS
    if unknown:
        raise ScenarioError(
            f"policy has unknown key(s): {sorted(map(str, unknown))}; "
            f"valid keys: {sorted(POLICY_KEYS)}"
        )

    cfg = PolicyConfig()
    cfg.kind = raw.get("kind", cfg.kind)
    if cfg.kind not in ("fixed", "exponential"):
        raise ScenarioError(f"policy.kind must be 'fixed' or 'exponential', got {cfg.kind!r}")

    cfg.base = _check_finite_number(raw.get("base", cfg.base), "policy.base")
    if not (0.0 < cfg.base <= MAX_RETRY_AFTER):
        raise ScenarioError(f"policy.base must be > 0 and <= {MAX_RETRY_AFTER}, got {cfg.base}")

    if "multiplier" in raw:
        cfg.multiplier = _check_finite_number(raw["multiplier"], "policy.multiplier")
        if cfg.multiplier < 1.0:
            raise ScenarioError(
                f"policy.multiplier must be >= 1.0 (no shrinking backoff), got {cfg.multiplier}"
            )

    cfg.max_delay = _check_finite_number(raw.get("max_delay", cfg.max_delay), "policy.max_delay")
    if not (0.0 < cfg.max_delay <= MAX_RETRY_AFTER):
        raise ScenarioError(
            f"policy.max_delay must be > 0 and <= {MAX_RETRY_AFTER}, got {cfg.max_delay}"
        )

    cfg.jitter = raw.get("jitter", cfg.jitter)
    if cfg.jitter not in JITTER_MODES:
        raise ScenarioError(
            f"policy.jitter must be one of {', '.join(JITTER_MODES)}, got {cfg.jitter!r}"
        )
    if cfg.kind == "fixed" and "jitter" in raw and raw["jitter"] != "none":
        raise ScenarioError(
            "policy.jitter is only valid with kind: exponential; fixed policies "
            "have no curve to jitter (use exponential, or drop the jitter key)"
        )

    cfg.honor_retry_after = _check_bool(
        raw.get("honor_retry_after", cfg.honor_retry_after), "policy.honor_retry_after"
    )
    cfg.max_attempts = _check_int(
        raw.get("max_attempts", cfg.max_attempts), "policy.max_attempts", 1, MAX_ATTEMPTS
    )
    return cfg


def _parse_asserts(raw: Any, repeat: int) -> AssertsConfig:
    if not isinstance(raw, dict):
        raise ScenarioError("asserts must be a mapping")
    unknown = set(raw) - ASSERT_KEYS
    if unknown:
        raise ScenarioError(
            f"asserts has unknown key(s): {sorted(map(str, unknown))}; "
            f"valid keys: {sorted(ASSERT_KEYS)}"
        )

    cfg = AssertsConfig()
    if "eventually_succeeds" in raw:
        cfg.eventually_succeeds = _check_bool(raw["eventually_succeeds"], "asserts.eventually_succeeds")
    if "attempts_max" in raw:
        cfg.attempts_max = _check_int(raw["attempts_max"], "asserts.attempts_max", 1, MAX_ATTEMPTS)
    if "attempts_exactly" in raw:
        cfg.attempts_exactly = _check_int(
            raw["attempts_exactly"], "asserts.attempts_exactly", 1, MAX_ATTEMPTS
        )
    if "total_backoff_max" in raw:
        v = _check_finite_number(raw["total_backoff_max"], "asserts.total_backoff_max")
        if v < 0:
            raise ScenarioError("asserts.total_backoff_max must be >= 0")
        cfg.total_backoff_max = v
    if "total_backoff_min" in raw:
        v = _check_finite_number(raw["total_backoff_min"], "asserts.total_backoff_min")
        if v < 0:
            raise ScenarioError("asserts.total_backoff_min must be >= 0")
        cfg.total_backoff_min = v
    if "delays_within" in raw:
        pair = raw["delays_within"]
        if (
            not isinstance(pair, list)
            or len(pair) != 2
            or isinstance(pair[0], bool)
            or isinstance(pair[1], bool)
            or not all(isinstance(x, (int, float)) for x in pair)
        ):
            raise ScenarioError("asserts.delays_within must be [min_seconds, max_seconds]")
        lo = float(pair[0])
        hi = float(pair[1])
        if not (math.isfinite(lo) and math.isfinite(hi)):
            raise ScenarioError("asserts.delays_within values must be finite")
        if lo < 0 or hi < 0:
            raise ScenarioError("asserts.delays_within values must be >= 0")
        if lo > hi:
            raise ScenarioError("asserts.delays_within min must be <= max")
        cfg.delays_within = (lo, hi)
    if "retry_after_honored" in raw:
        cfg.retry_after_honored = _check_bool(raw["retry_after_honored"], "asserts.retry_after_honored")
    if "no_immediate_retry" in raw:
        cfg.no_immediate_retry = _check_bool(raw["no_immediate_retry"], "asserts.no_immediate_retry")
    if "jitter_spread_min" in raw:
        v = _check_finite_number(raw["jitter_spread_min"], "asserts.jitter_spread_min")
        if not (0.0 <= v <= 1.0):
            raise ScenarioError("asserts.jitter_spread_min must be between 0.0 and 1.0")
        cfg.jitter_spread_min = v
        if repeat < 2:
            raise ScenarioError(
                "asserts.jitter_spread_min requires repeat >= 2 so jitter can vary between runs"
            )
    return cfg


def validate_scenario_data(data: Any) -> Scenario:
    """Validate an already-parsed scenario mapping into a Scenario."""
    if not isinstance(data, dict):
        raise ScenarioError(
            f"scenario root must be a mapping, got {type(data).__name__}"
        )

    unknown = set(data) - TOP_KEYS
    if unknown:
        raise ScenarioError(
            f"scenario has unknown key(s): {sorted(map(str, unknown))}; "
            f"valid keys: {sorted(TOP_KEYS)}"
        )

    if "timeline" not in data:
        raise ScenarioError("scenario is missing required key 'timeline'")

    timeline_raw = data["timeline"]
    if not isinstance(timeline_raw, list):
        raise ScenarioError(f"timeline must be a list, got {type(timeline_raw).__name__}")
    if len(timeline_raw) == 0:
        raise ScenarioError("timeline must contain at least one step")
    if len(timeline_raw) > MAX_TIMELINE_STEPS:
        raise ScenarioError(
            f"timeline has {len(timeline_raw)} steps; the limit is {MAX_TIMELINE_STEPS}"
        )

    timeline = [_parse_step(raw, i) for i, raw in enumerate(timeline_raw)]

    exhaust_outcome = data.get("exhaust_outcome", "failure")
    if exhaust_outcome not in ("failure", "timeout", "rate_limited"):
        raise ScenarioError(
            "exhaust_outcome must be one of failure, timeout, rate_limited "
            f"(got {exhaust_outcome!r}); exhausting into 'success' would defeat the rehearsal"
        )

    name = data.get("name", "scenario")
    if not isinstance(name, str):
        raise ScenarioError("name must be a string")
    if len(name) > MAX_NAME_CHARS:
        raise ScenarioError(f"name longer than {MAX_NAME_CHARS} characters")

    repeat = data.get("repeat", 1)
    repeat = _check_int(repeat, "repeat", 1, MAX_REPEAT)

    seed = data.get("seed", 42)
    seed = _check_int(seed, "seed", 0, 2**31 - 1)

    policy = _parse_policy(data["policy"]) if "policy" in data else None
    asserts = _parse_asserts(data.get("asserts", {}), repeat)

    return Scenario(
        timeline=timeline,
        exhaust_outcome=exhaust_outcome,
        name=name,
        policy=policy,
        asserts=asserts,
        repeat=repeat,
        seed=seed,
    )


def _read_text(path: Path) -> str:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ScenarioError(f"cannot stat scenario file {path}: {exc}") from exc
    if size > MAX_FILE_BYTES:
        raise ScenarioError(
            f"scenario file is {size} bytes; the limit is {MAX_FILE_BYTES} "
            "(oversized input is rejected before parsing)"
        )
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ScenarioError(f"scenario file is not valid UTF-8: {path}") from exc
    except OSError as exc:
        raise ScenarioError(f"cannot read scenario file {path}: {exc}") from exc


def _no_duplicate_json_object(pairs):
    """object_pairs_hook that rejects duplicate JSON keys (fail closed,
    matching the YAML loader's behavior)."""
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ScenarioError(f"duplicate mapping key {key!r} in scenario")
        obj[key] = value
    return obj


def _parse_text(text: str, source: str) -> Any:
    stripped = text.lstrip("\ufeff \t\r\n")
    if not stripped:
        raise ScenarioError(f"scenario is empty: {source}")
    if source.lower().endswith(".json"):
        try:
            return json.loads(text, object_pairs_hook=_no_duplicate_json_object)
        except json.JSONDecodeError as exc:
            raise ScenarioError(f"invalid JSON in {source}: {exc}") from exc
        except RecursionError as exc:
            raise ScenarioError(
                f"scenario nests too deeply for safe parsing: {source}"
            ) from exc
    alias_count = _count_yaml_aliases(text)
    if alias_count > MAX_ALIASES:
        raise ScenarioError(
            f"scenario uses {alias_count} YAML anchors/aliases; the limit is {MAX_ALIASES} "
            "(alias-heavy input is a memory-amplification vector and is rejected)"
        )
    try:
        return yaml.load(text, Loader=_DuplicateKeyLoader)
    except yaml.YAMLError as exc:
        raise ScenarioError(f"invalid YAML in {source}: {exc}") from exc
    except RecursionError as exc:
        raise ScenarioError(
            f"scenario nests too deeply for safe parsing: {source}"
        ) from exc
    except TypeError as exc:
        # Defense in depth: malformed complex structures (e.g. unhashable
        # keys outside the guarded constructor) surface as clean errors.
        raise ScenarioError(f"scenario contains structures we refuse to parse: {exc}") from exc


def load_scenario(path: str | Path) -> Scenario:
    """Load and validate a scenario from a YAML or JSON file."""
    p = Path(path)
    if p.is_dir():
        raise ScenarioError(f"scenario path is a directory, not a file: {p}")
    if not p.exists():
        raise ScenarioError(f"scenario file not found: {p}")
    data = _parse_text(_read_text(p), str(p))
    scenario = validate_scenario_data(data)
    if "name" not in data:
        # A nameless scenario adopts the filename stem (documented).
        scenario.name = p.stem or scenario.name
    return scenario
