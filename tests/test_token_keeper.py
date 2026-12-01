"""Tests for the INDmoney token keeper and the /api/auth/token sharing endpoint."""

import datetime
import logging

import pytest
from fastapi.testclient import TestClient

import config.settings as settings
import src.db.database as db_mod
from src.api.server import app
from src.broker import token_keeper as tk

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
FAKE_TOKEN = "eyJhbGciOiJIUzI1NiJ9.TEST_PAYLOAD.TEST_SIGNATURE_DO_NOT_LOG"


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_finance.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "IS_POSTGRES", False)
    db_mod.init_database()
    tk.ensure_token_table()
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    return db_file


def _store_valid_token(hours: int = 5) -> None:
    exp = (datetime.datetime.now(tz=IST) + datetime.timedelta(hours=hours)).isoformat(timespec="seconds")
    tk.save_token(FAKE_TOKEN, exp)


def test_status_works_with_no_token(temp_db):
    client = TestClient(app)
    res = client.get("/api/broker/token-status")
    assert res.status_code == 200
    body = res.json()
    assert body["token_present"] is False
    assert body["token_valid"] is False
    assert "token" not in body


def test_token_refused_when_admin_token_not_configured(temp_db, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    _store_valid_token()
    res = TestClient(app).get("/api/auth/token", headers={"Authorization": "Bearer finplus-admin-secret-2026"})
    assert res.status_code == 503


def test_token_rejects_missing_and_wrong_key(temp_db, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "correct-key-123")
    _store_valid_token()
    client = TestClient(app)
    assert client.get("/api/auth/token").status_code == 401
    assert client.get("/api/auth/token", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.get("/api/auth/token", headers={"Authorization": "Bearer finplus-admin-secret-2026"}).status_code == 403


def test_token_returned_with_correct_key(temp_db, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "correct-key-123")
    _store_valid_token()
    res = TestClient(app).get("/api/auth/token", headers={"Authorization": "Bearer correct-key-123"})
    assert res.status_code == 200
    body = res.json()
    assert body["token"] == FAKE_TOKEN
    assert body["source"] == "finplus-personal-finance"


def test_expired_token_gives_no_data(temp_db, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "correct-key-123")
    _store_valid_token(hours=-1)
    res = TestClient(app).get("/api/auth/token", headers={"Authorization": "Bearer correct-key-123"})
    assert res.status_code == 503


def test_laptop_copy_never_logs_in(temp_db, monkeypatch):
    monkeypatch.delenv("INDMONEY_AUTH_ROLE", raising=False)
    keeper = tk.TokenKeeper()
    monkeypatch.setattr(keeper, "_get_client", lambda: pytest.fail("must not create a broker login"))
    result = keeper.refresh_if_needed()
    assert result["refreshed"] is False


def test_keeper_renews_and_never_logs_token(temp_db, monkeypatch, caplog):
    monkeypatch.setenv("INDMONEY_AUTH_ROLE", "master")

    class FakeClient:
        def get_cooldown_remaining(self):
            return 0.0

        def _execute_token_request(self, persist_to_env=True):
            return FAKE_TOKEN

        def get_token_expiration(self, token):
            return datetime.datetime.now(tz=IST) + datetime.timedelta(hours=8)

    keeper = tk.TokenKeeper()
    monkeypatch.setattr(keeper, "_get_client", lambda: FakeClient())
    monkeypatch.setattr(tk, "broker_rejects_token", lambda token: False)
    with caplog.at_level(logging.DEBUG):
        result = keeper.refresh_if_needed()
    assert result["refreshed"] is True
    assert tk.load_token()["token"] == FAKE_TOKEN
    assert FAKE_TOKEN not in caplog.text
    # second call: still valid, no new login
    assert keeper.refresh_if_needed()["refreshed"] is False


def test_rate_limit_backs_off_instead_of_hammering(temp_db, monkeypatch):
    monkeypatch.setenv("INDMONEY_AUTH_ROLE", "master")
    keeper = tk.TokenKeeper()
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("Broker rate limit hit (429): Just a moment")

    monkeypatch.setattr(keeper, "refresh_if_needed", boom)
    waits = []

    class FakeStop:
        def is_set(self):
            return len(waits) >= 3

        def wait(self, secs):
            waits.append(secs)

    keeper._stop = FakeStop()
    keeper._loop()
    assert waits == [600, 1200, 1800]
    assert "429" in keeper.status()["last_error"]


def test_revoked_token_is_renewed(temp_db, monkeypatch):
    monkeypatch.setenv("INDMONEY_AUTH_ROLE", "master")
    _store_valid_token()
    monkeypatch.setattr(tk, "broker_rejects_token", lambda token: True)

    class FakeClient:
        def get_cooldown_remaining(self):
            return 0.0

        def _execute_token_request(self, persist_to_env=True):
            return "NEW.TOKEN.VALUE"

        def get_token_expiration(self, token):
            return datetime.datetime.now(tz=IST) + datetime.timedelta(hours=8)

    keeper = tk.TokenKeeper()
    monkeypatch.setattr(keeper, "_get_client", lambda: FakeClient())
    assert keeper.refresh_if_needed()["refreshed"] is True
    assert tk.load_token()["token"] == "NEW.TOKEN.VALUE"
