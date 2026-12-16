"""Exception hierarchy for backofflab.

Every error raised by this package derives from BackoffLabError so
callers can catch one type. Scripted exceptions (ScriptedFailure,
ScriptedTimeout, RateLimitedError) are *data carriers*: their message
text comes from scenario files, which are untrusted input, so callers
must treat the text as data, never as instructions.
"""

from __future__ import annotations


class BackoffLabError(Exception):
    """Base class for every backofflab error."""


class ScenarioError(BackoffLabError):
    """A scenario file is missing, unreadable, oversized, or invalid."""


class PolicyError(BackoffLabError):
    """A retry policy (CLI flag or scenario `policy:` block) is invalid."""


class TimelineExhausted(BackoffLabError):
    """The scripted timeline ran out of steps (internal guard)."""


class ScriptedFailure(BackoffLabError):
    """A timeline step declared `outcome: failure` and was consumed."""

    _outcome_name = "failure"


class ScriptedTimeout(BackoffLabError):
    """A timeline step declared `outcome: timeout` and was consumed."""

    _outcome_name = "timeout"


class RateLimitedError(BackoffLabError):
    """A timeline step declared `outcome: rate_limited` and was consumed.

    Carries the scripted ``retry_after`` value (seconds) so retry code
    can honor a server-style Retry-After hint. The value is validated
    (finite, 0 < x <= 3600) at scenario load time.
    """

    _outcome_name = "rate_limited"

    def __init__(self, message: str = "rate limited", retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = float(retry_after)


class WallClockExceeded(BaseException):
    """A rehearsal exceeded its wall-clock guard and was aborted.

    This derives from BaseException ON PURPOSE: it is a harness
    control-flow signal, not a rehearsal outcome. If it derived from
    Exception, hostile or careless code under test could swallow it
    with ``except Exception`` and the guard would be defeated.
    """
