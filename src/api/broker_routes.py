"""
FinPlus+ Personal Finance (App #5) - Broker Token Endpoints
===========================================================
GET /api/broker/token-status : safe status, no token (for Hub / screens).
GET /api/auth/token          : the token, for other FinPlus+ apps only.
                               Same path and Bearer format the apps already use,
                               so switching them over is a settings change.
Security:
    - Requires header  Authorization: Bearer <ADMIN_TOKEN>.
    - ADMIN_TOKEN must be set in the environment. There is NO built-in
      fallback password; without it the endpoint refuses everyone (503).
    - HTTPS only when running on Render.
"""

from __future__ import annotations

import hmac
import os
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from src.broker.token_keeper import load_token, seconds_left, token_keeper, _now_ist_iso

router = APIRouter()


def _check_caller(request: Request) -> None:
    expected = os.getenv("ADMIN_TOKEN", "").strip()
    if not expected:
        raise HTTPException(status_code=503, detail="Token sharing disabled: ADMIN_TOKEN is not set on this server.")

    on_render = bool(os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"))
    if on_render:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
        if proto != "https":
            raise HTTPException(status_code=403, detail="HTTPS required.")

    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer key.")
    supplied = auth[7:].strip()
    if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
        raise HTTPException(status_code=403, detail="Wrong key.")


@router.get("/api/broker/token-status")
def broker_token_status() -> Dict[str, Any]:
    return token_keeper.status()


@router.get("/api/auth/token")
def share_broker_token(request: Request) -> Dict[str, Any]:
    _check_caller(request)
    record = load_token()
    if not record or seconds_left(record["expires_at_ist"]) <= 0:
        raise HTTPException(status_code=503, detail="NO DATA: no valid INDmoney token held yet.")
    return {
        "token": record["token"],
        "expiry": record["expires_at_ist"],
        "refreshed_at_ist": record["refreshed_at_ist"],
        "source": "finplus-personal-finance",
        "as_of_ist": _now_ist_iso(),
    }
