"""In-memory sliding-window rate limits (audit C7). Enough for one instance; swap for a shared
store if the API ever runs on several."""

from __future__ import annotations

import time
from collections import defaultdict, deque

from fastapi import Request


class RateLimiter:
    def __init__(self, limit: int, window_s: float) -> None:
        self.limit, self.window = limit, window_s
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and q[0] <= now - self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True

    def sweep(self) -> None:
        now = time.monotonic()
        for key in [k for k, q in self.hits.items() if not q or q[-1] <= now - self.window]:
            self.hits.pop(key, None)


def client_ip(request: Request) -> str:
    # Render (and most PaaS) put the real client first in X-Forwarded-For.
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown")
