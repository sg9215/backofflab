"""backofflab — deterministic failure-timeline rehearsal for retry logic.

Pure-Python, offline, stdlib + PyYAML only. This package never opens
network sockets, never spawns subprocesses, and never executes code
loaded from scenario files.
"""

__version__ = "1.0.0"

from .errors import (
    BackoffLabError,
    ScenarioError,
    PolicyError,
    TimelineExhausted,
    ScriptedFailure,
    ScriptedTimeout,
    RateLimitedError,
    WallClockExceeded,
)
from .scenario import Scenario, load_scenario, validate_scenario_data
from .timeline import ReplayCall
from .policies import FixedPolicy, ExponentialPolicy
from .rehearsal import Rehearsal, PolicyRunner, SleepRecorder, RehearsalResult, AttemptRecord
from .report import build_checks, render_json, render_markdown

__all__ = [
    "__version__",
    "BackoffLabError",
    "ScenarioError",
    "PolicyError",
    "TimelineExhausted",
    "ScriptedFailure",
    "ScriptedTimeout",
    "RateLimitedError",
    "WallClockExceeded",
    "Scenario",
    "load_scenario",
    "validate_scenario_data",
    "ReplayCall",
    "FixedPolicy",
    "ExponentialPolicy",
    "Rehearsal",
    "PolicyRunner",
    "SleepRecorder",
    "RehearsalResult",
    "AttemptRecord",
    "build_checks",
    "render_json",
    "render_markdown",
]
