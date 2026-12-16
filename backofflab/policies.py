"""Built-in retry policies.

Policies are pure delay calculators: given the attempt index (0-based)
and the last error, return the delay in seconds to wait before the
next attempt. Randomness comes from a caller-supplied
``random.Random`` instance so runs are reproducible from a seed —
never from the global ``random`` module.

delay = min(base * multiplier ** attempt_index, max_delay)

jitter modes:
- none:  exact computed delay
- equal: uniform(computed/2, computed)          (AWS "equal jitter")
- full:  uniform(0, computed)                   (AWS "full jitter")
"""

from __future__ import annotations

import math
import random
from typing import Optional

from .errors import PolicyError, RateLimitedError

JITTER_MODES = ("none", "equal", "full")
MAX_DELAY_LIMIT = 3600.0


def _validate_delay_args(name: str, value: float, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PolicyError(f"{name} must be a number, got {type(value).__name__}")
    num = float(value)
    if not math.isfinite(num):
        raise PolicyError(f"{name} must be finite (got {value!r})")
    if not (lo < num <= hi):
        raise PolicyError(f"{name} must be > {lo} and <= {hi}, got {num}")
    return num


class FixedPolicy:
    """Wait the same delay after every failed attempt."""

    def __init__(self, delay: float, rng: Optional[random.Random] = None):
        self.delay = _validate_delay_args("delay", delay, 0.0, MAX_DELAY_LIMIT)
        self.rng = rng  # unused; accepted for interface symmetry

    def next_delay(self, attempt_index: int, last_error: Optional[BaseException] = None) -> float:
        return self.delay


class ExponentialPolicy:
    """Exponential backoff with optional jitter, capped at max_delay."""

    def __init__(
        self,
        base: float,
        multiplier: float = 2.0,
        max_delay: float = 30.0,
        jitter: str = "none",
        rng: Optional[random.Random] = None,
    ):
        self.base = _validate_delay_args("base", base, 0.0, MAX_DELAY_LIMIT)
        if isinstance(multiplier, bool) or not isinstance(multiplier, (int, float)):
            raise PolicyError(f"multiplier must be a number, got {type(multiplier).__name__}")
        self.multiplier = float(multiplier)
        if not math.isfinite(self.multiplier) or self.multiplier < 1.0:
            raise PolicyError(
                f"multiplier must be >= 1.0 (no shrinking backoff), got {self.multiplier}"
            )
        self.max_delay = _validate_delay_args("max_delay", max_delay, 0.0, MAX_DELAY_LIMIT)
        if jitter not in JITTER_MODES:
            raise PolicyError(f"jitter must be one of {', '.join(JITTER_MODES)}, got {jitter!r}")
        self.jitter = jitter
        self.rng = rng if rng is not None else random.Random(0)

    def raw_delay(self, attempt_index: int) -> float:
        if attempt_index < 0:
            raise PolicyError("attempt_index must be >= 0")
        try:
            raw = self.base * (self.multiplier ** attempt_index)
        except OverflowError:
            # multiplier ** index exceeds float range long before the
            # delay could matter; the delay is capped at max anyway.
            return self.max_delay
        return min(raw, self.max_delay)

    def next_delay(self, attempt_index: int, last_error: Optional[BaseException] = None) -> float:
        raw = self.raw_delay(attempt_index)
        if self.jitter == "none":
            return raw
        if self.jitter == "equal":
            return raw / 2.0 + self.rng.uniform(0.0, raw / 2.0)
        return self.rng.uniform(0.0, raw)  # full


def apply_retry_after_floor(delay: float, last_error: Optional[BaseException]) -> float:
    """Honor a scripted Retry-After hint by never retrying sooner than it.

    Real servers send Retry-After on 429 responses; retrying sooner
    deepens the rate limit. Applies the floor only for RateLimitedError
    and only when its retry_after value is positive and finite.
    """
    if isinstance(last_error, RateLimitedError):
        ra = last_error.retry_after
        if math.isfinite(ra) and ra > 0:
            return max(delay, ra)
    return delay
