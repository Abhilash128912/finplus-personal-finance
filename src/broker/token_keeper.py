"""
FinPlus+ Personal Finance (App #5) - INDmoney Token Keeper
==========================================================
Purpose:
    App #5 is the ONE and ONLY service in the FinPlus+ suite that logs in to
    INDmoney (INDstocks) using TOTP. Every other app collects the token from
    here via GET /api/auth/token and must never log in by itself.

Rules:
    - Login happens only when INDMONEY_AUTH_ROLE=master (set on Render only).
      A laptop copy of App #5 never logs in; it only reads the stored token.
    - The token is stored in the app database (PostgreSQL on Render, else
      SQLite) so a Render restart does not force a fresh broker login.
    - The token value is never written to any log.
"""

from __future__ import annotations

import datetime
import os
import threading
import time
from typing import Any, Dict, Optional

import requests

from config.settings import BASE_DIR
from src.db.database import get_connection
from src.utils.time_and_logger import setup_logger

logger = setup_logger("TokenKeeper")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
PROVIDER = "INDMONEY"
REFRESH_BUFFER_SECONDS = 30 * 60   # renew when less than 30 minutes of life remain
CHECK_INTERVAL_SECONDS = 5 * 60    # background check every 5 minutes
RETRY_AFTER_FAILURE_SECONDS = 2 * 60
BROKER_CHECK_URL = "https://api.indstocks.com/market/quotes/ltp?scrip-codes=NSE_3045"
RATE_LIMIT_BACKOFF_SECONDS = [10 * 60, 20 * 60, 30 * 60]  # broker/Cloudflare login block: back off, never hammer


def _now_ist_iso() -> str:
    return datetime.datetime.now(tz=IST).isoformat(timespec="seconds")


def is_keeper_enabled() -> bool:
    """True only on the single service allowed to log in to INDmoney."""
    return os.getenv("INDMONEY_AUTH_ROLE", "").strip().lower() == "master"


def ensure_token_table() -> None:
    """Creates the broker_tokens table if missing (works on SQLite and PostgreSQL)."""
    conn = get_connection()
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS broker_tokens (
                provider TEXT PRIMARY KEY,
                token TEXT NOT NULL,
                expires_at_ist TEXT,
                refreshed_at_ist TEXT NOT NULL
            )
            """
        )
        conn.commit()
    finally:
        conn.close()


def save_token(token: str, expires_at_ist: Optional[str]) -> None:
    """Stores the latest token (one row per provider)."""
    conn = get_connection()
    try:
        conn.execute("DELETE FROM broker_tokens WHERE provider = ?", (PROVIDER,))
        conn.execute(
            "INSERT INTO broker_tokens (provider, token, expires_at_ist, refreshed_at_ist) VALUES (?, ?, ?, ?)",
            (PROVIDER, token, expires_at_ist, _now_ist_iso()),
        )
        conn.commit()
    finally:
        conn.close()


def load_token() -> Optional[Dict[str, Any]]:
    """Returns the stored token record or None."""
    conn = get_connection()
    try:
        conn.execute(
            "SELECT token, expires_at_ist, refreshed_at_ist FROM broker_tokens WHERE provider = ?",
            (PROVIDER,),
        )
        row = conn.fetchone()
        if not row:
            return None
        return {"token": row[0], "expires_at_ist": row[1], "refreshed_at_ist": row[2]}
    finally:
        conn.close()


def seconds_left(expires_at_ist: Optional[str]) -> float:
    """Seconds until expiry; 0 if unknown or already expired."""
    if not expires_at_ist:
        return 0.0
    try:
        exp = datetime.datetime.fromisoformat(expires_at_ist)
    except ValueError:
        return 0.0
    return max(0.0, (exp - datetime.datetime.now(tz=IST)).total_seconds())


def broker_rejects_token(token: str) -> bool:
    """True only when INDstocks explicitly says the token is invalid/revoked (HTTP 401/403 JSON).
    Network errors or Cloudflare pages return False (unknown), so we never re-login on a guess."""
    try:
        resp = requests.get(BROKER_CHECK_URL, headers={"Authorization": token, "Accept": "application/json"}, timeout=10)
    except requests.RequestException:
        return False
    if resp.status_code in (401, 403) and "Just a moment" not in (resp.text or ""):
        return True
    return False


class TokenKeeper:
    """Keeps one valid INDmoney token alive and stores it in the database."""

    def __init__(self) -> None:
        self._client = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.last_error: Optional[str] = None
        self.last_attempt_ist: Optional[str] = None
        self.rate_limit_hits = 0
        self.next_try_ist: Optional[str] = None

    def _get_client(self):
        """Builds the INDmoney client lazily (master role, no peer broadcast, no .env rewrite)."""
        if self._client is None:
            from finplus_core.auth.indmoney_client import INDMoneyAuthClient

            self._client = INDMoneyAuthClient(
                env_file_path=BASE_DIR / ".env",
                token_file_path=BASE_DIR / "config" / "indmoney_token.json",
                auth_role="master",
                peer_urls=[],
            )
        return self._client

    def refresh_if_needed(self) -> Dict[str, Any]:
        """Logs in via TOTP only if the stored token is missing or close to expiry."""
        with self._lock:
            record = load_token()
            if record and seconds_left(record["expires_at_ist"]) > REFRESH_BUFFER_SECONDS:
                if not (is_keeper_enabled() and broker_rejects_token(record["token"])):
                    return {"refreshed": False, "reason": "token still valid"}
                logger.warning("Broker says the stored token was revoked (another login somewhere). Renewing.")
            if not is_keeper_enabled():
                return {"refreshed": False, "reason": "this copy is not the token keeper"}

            self.last_attempt_ist = _now_ist_iso()
            client = self._get_client()
            # One attempt only (no automatic second try): repeated logins make the broker block us.
            wait = client.get_cooldown_remaining()
            if wait > 0:
                time.sleep(wait + 1)
            new_token = client._execute_token_request(persist_to_env=False)
            exp_dt = client.get_token_expiration(new_token)
            save_token(new_token, exp_dt.isoformat(timespec="seconds") if exp_dt else None)
            self.last_error = None
            logger.info("INDmoney token renewed and stored. Valid until %s", exp_dt.isoformat() if exp_dt else "unknown")
            return {"refreshed": True, "reason": "renewed"}

    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = CHECK_INTERVAL_SECONDS
            try:
                self.refresh_if_needed()
            except Exception as exc:  # broker/network failure must never stop the finance app
                text = str(exc)
                if "429" in text or "RateLimit" in type(exc).__name__:
                    self.last_error = f"{type(exc).__name__}: broker temporarily blocking logins (429)"
                    wait = RATE_LIMIT_BACKOFF_SECONDS[min(self.rate_limit_hits, len(RATE_LIMIT_BACKOFF_SECONDS) - 1)]
                    self.rate_limit_hits += 1
                else:
                    self.last_error = f"{type(exc).__name__}: {text[:200]}"
                    wait = RETRY_AFTER_FAILURE_SECONDS
                logger.warning("Token renewal failed: %s. Next try in %d min.", self.last_error, wait // 60)
            else:
                self.rate_limit_hits = 0
            self.next_try_ist = (datetime.datetime.now(tz=IST) + datetime.timedelta(seconds=wait)).isoformat(timespec="seconds")
            self._stop.wait(wait)

    def start(self) -> None:
        """Starts the background renewal thread (only on the keeper)."""
        ensure_token_table()
        if not is_keeper_enabled():
            logger.info("Token keeper OFF on this copy (INDMONEY_AUTH_ROLE is not 'master'). Serving stored token only.")
            return
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="TokenKeeper", daemon=True)
        self._thread.start()
        logger.info("Token keeper ON: this service is the only INDmoney login for FinPlus+.")

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> Dict[str, Any]:
        """Safe status for screens and health checks. Never contains the token."""
        try:
            record = load_token()
        except Exception as exc:
            record = None
            self.last_error = self.last_error or f"DB read failed: {exc}"
        left = seconds_left(record["expires_at_ist"]) if record else 0.0
        return {
            "keeper_enabled": is_keeper_enabled(),
            "token_present": bool(record),
            "token_valid": left > 0,
            "expires_at_ist": record["expires_at_ist"] if record else None,
            "minutes_left": int(left // 60),
            "last_refreshed_ist": record["refreshed_at_ist"] if record else None,
            "last_attempt_ist": self.last_attempt_ist,
            "last_error": self.last_error,
            "next_try_ist": self.next_try_ist if is_keeper_enabled() else None,
            "as_of_ist": _now_ist_iso(),
        }


token_keeper = TokenKeeper()
