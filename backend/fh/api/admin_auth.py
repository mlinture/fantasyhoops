"""Admin access (D64): everything under /api/admin needs an admin session; the public site never shows it.

The admin key comes from the FH_ADMIN_TOKEN environment variable, or else from backend/data/admin_token (created on
first use, readable only by its owner, git-ignored with the rest of backend/data). Signing in at /admin with the key
sets an HttpOnly cookie holding an HMAC of the key, never the key itself.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

COOKIE = "fh_admin"
MAX_AGE = 30 * 24 * 3600
TOKEN_FILE = Path(__file__).resolve().parents[2] / "data" / "admin_token"
OPEN_PATHS = {"/api/admin/login", "/api/admin/logout", "/api/admin/session"}

router = APIRouter(prefix="/api/admin", tags=["admin"])


def admin_token() -> str:
    env = os.environ.get("FH_ADMIN_TOKEN")
    if env:
        return env
    if not TOKEN_FILE.exists():
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(secrets.token_urlsafe(24) + "\n")
        TOKEN_FILE.chmod(0o600)
    return TOKEN_FILE.read_text().strip()


def _session_value() -> str:
    return hmac.new(admin_token().encode(), b"fh-admin-session", hashlib.sha256).hexdigest()


def is_admin(request: Request) -> bool:
    got = request.cookies.get(COOKIE)
    return bool(got) and hmac.compare_digest(got, _session_value())


class Login(BaseModel):
    token: str = Field(min_length=1, max_length=200)


@router.post("/login")
def login(body: Login, response: Response) -> dict[str, bool]:
    if not hmac.compare_digest(body.token.strip(), admin_token()):
        raise HTTPException(401, "wrong admin key")
    response.set_cookie(COOKIE, _session_value(), max_age=MAX_AGE, httponly=True, samesite="strict")
    return {"admin": True}


@router.post("/logout")
def logout(response: Response) -> dict[str, bool]:
    response.delete_cookie(COOKIE)
    return {"admin": False}


@router.get("/session")
def session(request: Request) -> dict[str, bool]:
    return {"admin": is_admin(request)}
