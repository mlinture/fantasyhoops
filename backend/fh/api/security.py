"""Safeguards for running the site in public (D79).

Public mode (FH_PUBLIC=1, set by `fh.cli serve --public`) is how the API runs behind the hosted site:

- Every request must carry the proxy secret, which only the site's own proxy function adds. Anything that reaches
  the API another way (someone who found the tunnel address) gets a 404.
- The client's IP comes from that proxy (trusted because of the secret) and drives per-IP rate limits.
- Writes need the site's own request header, so another site can't post forms here in a visitor's name.
- Cookies are Secure, and the API docs are off.

In every mode, each request knows its visitor (the fh_vid cookie) so leagues can be limited to the browser that
imported them.
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from contextvars import ContextVar
from pathlib import Path
from typing import Any

SECRET_FILE = Path(__file__).resolve().parents[2] / "data" / "proxy_secret"
PROXY_HEADER = "x-fh-proxy-secret"
CLIENT_IP_HEADER = "x-fh-client-ip"
CLIENT_HEADER = "x-fh-client"  # the site sends "web" on every request
# Local development only: act as a given visitor (to see your own leagues on localhost). Honored only on requests that
# carry the proxy secret; the hosted proxy never forwards it, so browsers can't set it.
AS_VISITOR_HEADER = "x-fh-as-visitor"
VISITOR_COOKIE = "fh_vid"

_visitor: ContextVar[str | None] = ContextVar("fh_visitor", default=None)
_admin: ContextVar[bool] = ContextVar("fh_admin", default=False)


def public() -> bool:
    return os.environ.get("FH_PUBLIC") == "1"


def proxy_secret() -> str:
    """FH_PROXY_SECRET, or backend/data/proxy_secret (created on first use, readable only by its owner)."""
    env = os.environ.get("FH_PROXY_SECRET")
    if env:
        return env
    if not SECRET_FILE.exists():
        SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        SECRET_FILE.write_text(secrets.token_urlsafe(32) + "\n")
        SECRET_FILE.chmod(0o600)
    return SECRET_FILE.read_text().strip()


def valid_visitor(vid: str | None) -> str | None:
    if vid and len(vid) <= 64 and vid.replace("-", "").replace("_", "").isalnum():
        return vid
    return None


def acting_visitor(request: Any) -> str | None:
    """The visitor for this request: the dev proxy's stand-in (public mode, where the secret was already checked),
    else the cookie."""
    if public():
        stand_in = valid_visitor(request.headers.get(AS_VISITOR_HEADER))
        if stand_in:
            return stand_in
    return valid_visitor(request.cookies.get(VISITOR_COOKIE))


def current_visitor() -> str | None:
    return _visitor.get()


def current_is_admin() -> bool:
    return _admin.get()


def can_see(lg: Any) -> bool:
    """Only the browser that imported a league sees it. Leagues from before ownership existed are visible only when
    running locally (the admin claims them for the public site by signing in)."""
    if lg is None or getattr(lg, "is_sample", False):
        return False
    if lg.owner_visitor_id is None:
        return not public()
    return lg.owner_visitor_id == current_visitor()


class SlidingWindow:
    """Counts requests per key over a moving window. In memory: limits reset when the server restarts."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window: float, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - window:
                q.popleft()
            if len(q) >= limit:
                return False
            q.append(now)
            if len(self._hits) > 50_000:  # forget idle keys
                for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - 3600][:25_000]:
                    del self._hits[k]
            return True


limiter = SlidingWindow()

# (name, applies to (method, path), per-IP limit, window seconds, all-visitors limit or None)
RULES: list[tuple[str, Any, int, float, int | None]] = [
    ("login", lambda m, p: m == "POST" and p == "/api/admin/login", 5, 900, 50),
    ("import", lambda m, p: m == "POST" and (p.startswith("/api/leagues/import") or p.endswith("/sync")), 12, 600, 120),
    ("write", lambda m, p: m not in ("GET", "HEAD", "OPTIONS"), 120, 60, None),
    ("read", lambda m, p: True, 400, 60, 6000),
]


def rate_limited(method: str, path: str, ip: str, rules=RULES, lim: SlidingWindow | None = None) -> str | None:
    """The name of the limit this request is over, else None. Counts it against every rule that applies."""
    lim = lim or limiter
    for name, applies, per_ip, window, total in rules:
        if not applies(method, path):
            continue
        if not lim.allow(f"{name}:{ip}", per_ip, window):
            return name
        if total is not None and not lim.allow(f"{name}:*", total, window):
            return name
    return None


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    # API responses are per visitor: no shared caches.
    "Cache-Control": "private, no-cache",
}


def install(app: Any) -> None:
    from fastapi.responses import JSONResponse

    @app.middleware("http")
    async def guard(request, call_next):  # noqa: ANN001
        from .admin_auth import is_admin
        path, method = request.url.path, request.method
        if public():
            got = request.headers.get(PROXY_HEADER, "")
            if not got or not hmac.compare_digest(got, proxy_secret()):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            ip = (request.headers.get(CLIENT_IP_HEADER) or "unknown").split(",")[0].strip()[:64]
            if method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CLIENT_HEADER) != "web":
                return JSONResponse({"detail": "missing client header"}, status_code=403)
            hit = rate_limited(method, path, ip)
            if hit:
                return JSONResponse({"detail": "Too many requests. Try again in a minute."}, status_code=429,
                                    headers={"Retry-After": "60"})
        _visitor.set(acting_visitor(request))
        _admin.set(is_admin(request))
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response
