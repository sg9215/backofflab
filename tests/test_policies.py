"""Retry policy math, jitter bounds and determinism tests."""

import math
import random

import pytest

from backofflab.errors import PolicyError, RateLimitedError
from backofflab.policies import ExponentialPolicy, FixedPolicy, apply_retry_after_floor


def test_fixed_policy_constant():
    p = FixedPolicy(delay=0.5)
    assert [p.next_delay(i) for i in range(5)] == [0.5] * 5


def test_exponential_growth_uncapped():
    p = ExponentialPolicy(base=0.1, multiplier=2.0, max_delay=3600.0, jitter="none")
    assert [p.next_delay(i) for i in range(4)] == [0.1, 0.2, 0.4, 0.8]


def test_exponential_capped_at_max_delay():
    p = ExponentialPolicy(base=1.0, multiplier=2.0, max_delay=3.0, jitter="none")
    assert p.next_delay(0) == 1.0
    assert p.next_delay(1) == 2.0
    assert p.next_delay(2) == 3.0
    assert p.next_delay(10) == 3.0


def test_full_jitter_stays_in_bounds():
    rng = random.Random(11)
    p = ExponentialPolicy(base=0.2, multiplier=2.0, max_delay=1.0, jitter="full", rng=rng)
    for i in range(200):
        d = p.next_delay(i % 6)
        assert 0.0 <= d <= p.raw_delay(i % 6) + 1e-12


def test_equal_jitter_lower_bound():
    rng = random.Random(13)
    p = ExponentialPolicy(base=0.4, multiplier=2.0, max_delay=2.0, jitter="equal", rng=rng)
    for i in range(200):
        idx = i % 5
        raw = p.raw_delay(idx)
        d = p.next_delay(idx)
        assert raw / 2.0 - 1e-12 <= d <= raw + 1e-12


def test_none_jitter_exact():
    p = ExponentialPolicy(base=0.3, multiplier=3.0, max_delay=10.0, jitter="none")
    assert p.next_delay(2) == pytest.approx(2.7)


def test_same_seed_same_sequence():
    def seq(seed):
        p = ExponentialPolicy(base=0.1, multiplier=2.0, max_delay=2.0, jitter="full",
                              rng=random.Random(seed))
        return [p.next_delay(i) for i in range(10)]

    assert seq(42) == seq(42)


def test_different_seeds_differ():
    def seq(seed):
        p = ExponentialPolicy(base=0.1, multiplier=2.0, max_delay=2.0, jitter="full",
                              rng=random.Random(seed))
        return [p.next_delay(i) for i in range(10)]

    assert seq(42) != seq(43)


def test_invalid_base_rejected():
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(PolicyError):
            ExponentialPolicy(base=bad)


def test_invalid_multiplier_rejected():
    for bad in (0.5, 0.0, -2.0, float("nan")):
        with pytest.raises(PolicyError):
            ExponentialPolicy(base=0.1, multiplier=bad)


def test_invalid_max_delay_rejected():
    with pytest.raises(PolicyError):
        ExponentialPolicy(base=0.1, max_delay=0.0)


def test_invalid_jitter_mode_rejected():
    with pytest.raises(PolicyError):
        ExponentialPolicy(base=0.1, jitter="wild")


def test_fixed_policy_invalid_delay_rejected():
    for bad in (0.0, -0.1, float("nan")):
        with pytest.raises(PolicyError):
            FixedPolicy(delay=bad)


def test_negative_attempt_index_rejected():
    p = ExponentialPolicy(base=0.1)
    with pytest.raises(PolicyError):
        p.next_delay(-1)


def test_retry_after_floor_applies_to_rate_limited():
    err = RateLimitedError("rl", retry_after=2.5)
    assert apply_retry_after_floor(0.1, err) == pytest.approx(2.5)
    assert apply_retry_after_floor(3.0, err) == pytest.approx(3.0)


def test_retry_after_floor_ignores_other_errors():
    assert apply_retry_after_floor(0.1, None) == pytest.approx(0.1)


def test_retry_after_floor_ignores_zero_hint():
    err = RateLimitedError("rl", retry_after=0.0)
    assert apply_retry_after_floor(0.4, err) == pytest.approx(0.4)


def test_policy_bound_over_many_draws():
    rng = random.Random(99)
    p = ExponentialPolicy(base=0.5, multiplier=10.0, max_delay=1.5, jitter="full", rng=rng)
    for i in range(1000):
        assert p.next_delay(i) <= 1.5 + 1e-12


def test_multiplier_one_is_constant():
    p = ExponentialPolicy(base=0.25, multiplier=1.0, max_delay=10.0, jitter="none")
    assert [p.next_delay(i) for i in range(4)] == [0.25] * 4
