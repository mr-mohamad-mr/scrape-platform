import random

import pytest

from scrapeplatform.backoff import BackoffPolicy, is_retryable_status


def test_exponential_without_jitter():
    p = BackoffPolicy(base_s=1, cap_s=100, jitter=False)
    assert [p.delay(n) for n in range(1, 6)] == [1, 2, 4, 8, 16]


def test_cap_applies():
    p = BackoffPolicy(base_s=1, cap_s=10, jitter=False)
    assert p.delay(20) == 10


def test_jitter_within_bounds():
    p = BackoffPolicy(base_s=2, cap_s=60)
    rng = random.Random(42)
    for attempt in range(1, 8):
        d = p.delay(attempt, rng)
        assert 0 <= d <= min(60, 2 * 2 ** (attempt - 1))


def test_attempt_must_be_positive():
    with pytest.raises(ValueError):
        BackoffPolicy().delay(0)


@pytest.mark.parametrize("code,expected", [(429, True), (503, True), (500, True), (404, False), (403, False), (400, False)])
def test_retryable_status(code, expected):
    assert is_retryable_status(code) is expected


def test_huge_attempt_does_not_overflow():
    p = BackoffPolicy(base_s=1, cap_s=300, jitter=False)
    assert p.delay(5000) == 300
    assert 0 <= BackoffPolicy(base_s=1, cap_s=300).delay(5000) <= 300
