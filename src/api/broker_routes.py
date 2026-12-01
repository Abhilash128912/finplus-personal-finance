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
import time

import requests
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


_SELF_TEST_CACHE: Dict[str, Any] = {"at": 0.0, "result": None}


@router.get("/api/broker/self-test")
def broker_self_test() -> Dict[str, Any]:
    """Calls one INDstocks LTP from THIS server with the stored token. Returns status only, never the token.
    Cached 60 s so it can never hammer the broker."""
    now = time.time()
    if _SELF_TEST_CACHE["result"] and now - _SELF_TEST_CACHE["at"] < 60:
        return _SELF_TEST_CACHE["result"]
    record = load_token()
    if not record:
        result: Dict[str, Any] = {"ok": False, "reason": "NO DATA: no token stored yet"}
    else:
        try:
            resp = requests.get(
                "https://api.indstocks.com/market/quotes/ltp?scrip-codes=NSE_3045",
                headers={"Authorization": record["token"], "Accept": "application/json"},
                timeout=10,
            )
            body = resp.text or ""
            result = {
                "ok": resp.status_code == 200,
                "http_status": resp.status_code,
                "blocked_by_cloudflare": ("Just a moment" in body) or ("cf-mitigated" in resp.headers),
                "body_start": body[:160].replace(record["token"], "[REDACTED]") if resp.status_code != 200 else "OK",
            }
        except requests.RequestException as exc:
            result = {"ok": False, "reason": f"network error: {type(exc).__name__}"}
    result["tested_from"] = "finplus-personal-finance"
    result["as_of_ist"] = _now_ist_iso()
    _SELF_TEST_CACHE.update(at=now, result=result)
    return result
