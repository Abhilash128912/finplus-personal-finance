"""
FinPlus+ Personal Finance (App #5) - Login
==========================================
One password, held only in the APP_PASSWORD environment variable (never in this repository).

Everything is refused unless the caller is signed in, except the short OPEN_PATHS list below.
A route added later is therefore protected without anyone having to remember it.

    POST /api/login   {"password": "..."}                      -> website: signed, HttpOnly cookie
    POST /api/login   {"password": "...", "client": "phone"}   -> phone app: the same kind of key in the reply,
                                                                  sent back as  Authorization: Bearer <key>
    POST /api/logout                                           -> removes the cookie

A key lasts SESSION_DAYS. It is signed with a value worked out from the password, so changing
APP_PASSWORD signs every browser and phone out at once.
If APP_PASSWORD is missing or too short nobody can sign in: the app stays closed, never open.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from collections import deque
from functools import lru_cache
from typing import Deque, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

COOKIE_NAME = "crestora_session"
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 86400
MIN_PASSWORD_LENGTH = 12

# Exact paths that answer without a login. None of them returns a figure.
OPEN_PATHS = {
    "/",                         # the page itself: the login page until signed in
    "/health",                   # Render's and the launch pad's "is it awake" check
    "/favicon.ico",
    "/api/login",
    "/api/logout",
    "/api/broker/token-status",  # yes/no status for the Hub, never the token
    # These three check the ADMIN_TOKEN key themselves; the other apps use the first one.
    "/api/auth/token",
    "/api/journal-bridge/sync",
    "/api/mutual-funds/process-sips",
}
OPEN_PREFIX = "/static/"         # logo, icons, stylesheet

# Wrong-password limits. The address of a caller can be faked, so there is also a limit for everyone together.
WINDOW_SECONDS = 15 * 60
MAX_WRONG_PER_CALLER = 8
MAX_WRONG_TOTAL = 60
_MAX_CALLERS = 1000

router = APIRouter()
_lock = threading.Lock()
_wrong_by_caller: Dict[str, Deque[float]] = {}
_wrong_total: Deque[float] = deque()


def _password() -> Optional[str]:
    value = os.getenv("APP_PASSWORD", "").strip()
    return value if len(value) >= MIN_PASSWORD_LENGTH else None


@lru_cache(maxsize=2)
def _signing_key(password: str) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=b"crestora-session-v1", n=2**14, r=8, p=1, dklen=32)


def _sign(body: str, password: str) -> str:
    digest = hmac.new(_signing_key(password), body.encode("ascii"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def make_key(password: str, now: Optional[float] = None) -> str:
    expires = int((time.time() if now is None else now) + SESSION_SECONDS)
    body = f"{expires}.{secrets.token_urlsafe(12)}"
    return f"{body}.{_sign(body, password)}"


def key_is_valid(key: Optional[str], now: Optional[float] = None) -> bool:
    password = _password()
    if not password or not key or len(key) > 200 or not key.isascii():
        return False
    body, _, signature = key.rpartition(".")
    if not hmac.compare_digest(signature.encode("ascii"), _sign(body, password).encode("ascii")):
        return False
    expires = body.partition(".")[0]
    return expires.isdigit() and int(expires) > (time.time() if now is None else now)


def is_signed_in(request: Request) -> bool:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer ") and key_is_valid(auth[7:].strip()):
        return True
    return key_is_valid(request.cookies.get(COOKIE_NAME))


def _is_open(path: str) -> bool:
    return path in OPEN_PATHS or path.startswith(OPEN_PREFIX)


async def login_gate(request: Request, call_next):
    """Middleware: refuses everything that is not open unless the caller is signed in."""
    if not _is_open(request.scope["path"]) and not is_signed_in(request):
        return JSONResponse({"detail": "Please sign in."}, status_code=401, headers={"Cache-Control": "no-store"})
    response = await call_next(request)
    if request.scope["path"].startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _is_https(request: Request) -> bool:
    return request.headers.get("x-forwarded-proto", request.url.scheme).split(",")[0].strip().lower() == "https"


def _on_render() -> bool:
    return bool(os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"))


def _caller(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    return (forwarded or (request.client.host if request.client else "unknown"))[:64]


def _drop_old(times: Deque[float], now: float) -> None:
    while times and now - times[0] > WINDOW_SECONDS:
        times.popleft()


def _check_limits(caller: str, now: float) -> None:
    _drop_old(_wrong_total, now)
    mine = _wrong_by_caller.get(caller)
    if mine is not None:
        _drop_old(mine, now)
        if not mine:
            del _wrong_by_caller[caller]
            mine = None
    if len(_wrong_total) >= MAX_WRONG_TOTAL or (mine and len(mine) >= MAX_WRONG_PER_CALLER):
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Wait 15 minutes, then try again.",
                            headers={"Retry-After": str(WINDOW_SECONDS)})


def _note_wrong(caller: str, now: float) -> None:
    _wrong_total.append(now)
    if caller not in _wrong_by_caller and len(_wrong_by_caller) >= _MAX_CALLERS:
        _wrong_by_caller.pop(next(iter(_wrong_by_caller)))
    _wrong_by_caller.setdefault(caller, deque()).append(now)


class LoginInput(BaseModel):
    password: str = Field(max_length=256)
    client: str = Field(default="web", max_length=16)


@router.post("/api/login")
def login(payload: LoginInput, request: Request):
    if _on_render() and not _is_https(request):
        raise HTTPException(status_code=403, detail="HTTPS required.")
    password = _password()
    if not password:
        raise HTTPException(
            status_code=503,
            detail=f"No password is set on the server yet. Set APP_PASSWORD ({MIN_PASSWORD_LENGTH} characters or more) in Render.",
        )
    caller, now = _caller(request), time.time()
    with _lock:
        _check_limits(caller, now)
        if not hmac.compare_digest(payload.password.strip().encode("utf-8"), password.encode("utf-8")):
            _note_wrong(caller, now)
            raise HTTPException(status_code=401, detail="Wrong password.")
        _wrong_by_caller.pop(caller, None)

    key = make_key(password)
    if payload.client == "phone":
        return JSONResponse({"key": key, "expires_in_days": SESSION_DAYS})
    response = JSONResponse({"status": "SIGNED_IN"})
    response.set_cookie(COOKIE_NAME, key, max_age=SESSION_SECONDS, path="/",
                        httponly=True, secure=_is_https(request), samesite="lax")
    return response


@router.post("/api/logout")
def logout():
    response = JSONResponse({"status": "SIGNED_OUT"})
    response.delete_cookie(COOKIE_NAME, path="/")
    return response
