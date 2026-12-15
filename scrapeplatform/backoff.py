"""Retry policy: capped exponential backoff with full jitter."""
from __future__ import annotations

import random
from dataclasses import dataclass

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
