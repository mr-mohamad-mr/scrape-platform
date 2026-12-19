"""Retry policy: capped exponential backoff with full jitter."""
from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# HTTP status codes worth retrying; everything else in 4xx is permanent.
RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class BackoffPolicy:
    base_s: float = 1.0
    cap_s: float = 300.0
    jitter: bool = True

    def delay(self, attempt: int, rng: random.Random | None = None) -> float:
        """Delay before retry number `attempt` (1-based)."""
        if attempt < 1:
            raise ValueError("attempt is 1-based")
        # Clamp the exponent: 2 ** n overflows float conversion for n >= 1024.
        ceiling = min(self.cap_s, self.base_s * (2 ** min(attempt - 1, 1000)))
        if not self.jitter:
            return ceiling
        return (rng or random).uniform(0, ceiling)


def is_retryable_status(code: int) -> bool:
    return code in RETRYABLE_STATUS


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Seconds to wait from a ``Retry-After`` header (RFC 9110 §10.2.3).

    Accepts delta-seconds (``"120"``) or an HTTP-date. Returns ``None`` for a
    missing or malformed value, and never a negative number.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    # ASCII digits only: str.isdigit() also accepts e.g. "¹" or "٣", which int() rejects
    # (found by the Hypothesis property test in tests/test_properties.py).
    if value.isascii() and value.isdigit():
        return float(int(value))
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if when is None:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    return max(0.0, (when - now).total_seconds())
