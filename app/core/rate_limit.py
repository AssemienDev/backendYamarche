"""Limiteur de débit en mémoire, porté depuis api/_lib/http.js.

Note : sur Vercel, la limite est par instance, pas globale.
"""

from __future__ import annotations

import time
from collections import defaultdict, deque


class RateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, max_hits: int, window_ms: int) -> bool:
        now = time.monotonic() * 1000
        bucket = self._buckets[key]
        while bucket and now - bucket[0] >= window_ms:
            bucket.popleft()
        if len(bucket) >= max_hits:
            return False
        bucket.append(now)
        return True