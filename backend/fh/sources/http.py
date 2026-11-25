"""HTTP plumbing shared by every adapter: timeouts, retries with backoff, rate limits, raw-payload capture."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

# A plain, honest client name. No personal details (and no impersonating a browser or another app).
USER_AGENT = "FantasyHoops/0.1 (personal fantasy basketball project)"


class SourceError(RuntimeError):
    pass


class RateLimiter:
    """Enforce a minimum interval between requests. Clock and sleep are injectable for tests."""

    def __init__(self, min_interval: float, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self.min_interval = min_interval
        self.clock = clock
        self.sleep = sleep
        self._last: float | None = None

    def wait(self) -> None:
        now = self.clock()
        if self._last is not None:
            gap = self._last + self.min_interval - now
            if gap > 0:
                self.sleep(gap)
                now = self.clock()
        self._last = now


# Called with (source, endpoint, params, status_code, body) for every response, before parsing (brief §2.4).
PayloadRecorder = Callable[[str, str, dict[str, Any], int, str], None]


@dataclass
class HttpFetcher:
    source: str
    limiter: RateLimiter
    timeout: float = 20.0
    retries: int = 3
    recorder: PayloadRecorder | None = None
    client: httpx.Client | None = None
    sleep: Callable[[float], None] = time.sleep
    headers: dict[str, str] = field(default_factory=dict)

    def get_text(self, url: str, params: dict[str, Any] | None = None) -> str:
        params = params or {}
        client = self.client or httpx.Client(follow_redirects=True)
        last_err: Exception | None = None
        try:
            for attempt in range(self.retries):
                self.limiter.wait()
                try:
                    r = client.get(url, params=params, timeout=self.timeout, headers={"User-Agent": USER_AGENT, **self.headers})
                    if self.recorder:
                        self.recorder(self.source, url, params, r.status_code, r.text)
                    if r.status_code == 429 or r.status_code >= 500:
                        raise SourceError(f"{self.source} {url} -> HTTP {r.status_code}")
                    if r.status_code >= 400:
                        # Client errors won't fix themselves on retry.
                        raise SourceError(f"{self.source} {url} -> HTTP {r.status_code} (not retried)")
                    return r.text
                except (httpx.HTTPError, SourceError) as e:
                    last_err = e
                    if isinstance(e, SourceError) and "not retried" in str(e):
                        break
                    if attempt < self.retries - 1:
                        self.sleep(2 ** attempt)  # 1s, 2s, 4s…
        finally:
            if self.client is None:
                client.close()
        raise SourceError(f"{self.source} {url} failed after {self.retries} attempts: {last_err}")
