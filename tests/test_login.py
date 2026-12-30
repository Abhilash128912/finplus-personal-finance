"""Nothing is given out or changed without the login, and the other apps still get their INDmoney token."""
import datetime

import pytest
from fastapi.testclient import TestClient

import src.api.login_gate as gate
import src.db.database as db_mod
from src.api.server import app

pytestmark = pytest.mark.real_login
PASSWORD = "only-for-this-test-1"
SELF_CHECKED = {"/api/auth/token", "/api/journal-bridge/sync", "/api/mutual-funds/process-sips"}


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "test_login.db")
    monkeypatch.setattr(db_mod, "IS_POSTGRES", False)
    db_mod.init_database()
    monkeypatch.setenv("APP_PASSWORD", PASSWORD)
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.delenv("RENDER_SERVICE_ID", raising=False)
    gate._wrong_by_caller.clear()
    gate._wrong_total.clear()


def _all_routes():
    for route in app.routes:
        for method in sorted(getattr(route, "methods", None) or []):
            path = route.path
            for name in ("account_code", "code", "scheme_code", "loan_id"):
                path = path.replace("{%s}" % name, "1")
            yield method, path


def _login(browser, password=PASSWORD, **extra):
    return browser.post("/api/login", json={"password": password, **extra})


def test_every_route_is_closed_without_login():
    client, checked = TestClient(app), 0
    for method, path in _all_routes():
        if path in gate.OPEN_PATHS and path not in SELF_CHECKED:
            continue
        status = client.request(method, path).status_code
        assert status in (401, 403, 503), f"{method} {path} answered {status}"
        if path not in SELF_CHECKED:
            assert status == 401
        checked += 1
    assert checked >= 25


@pytest.mark.parametrize("path", ["/api/status/", "//api/status", "/api//status", "/static/../api/status",
                                  "/static/%2e%2e/api/status", "/API/status", "/docs", "/redoc", "/openapi.json"])
def test_odd_addresses_give_nothing(path):
    assert TestClient(app).get(path).status_code in (401, 404)


def test_open_pages_hold_no_figures():
    client = TestClient(app)
    page = client.get("/")
    assert page.status_code == 200 and "Enter your password" in page.text and "hud-equity" not in page.text
    assert client.get("/health").json()["status"] == "ok"
    assert client.head("/health").status_code == 200
    assert client.get("/static/theme.css").status_code == 200


def test_website_login_and_sign_out():
    client = TestClient(app)
    res = _login(client)
    assert res.status_code == 200 and "key" not in res.json()
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert "hud-equity" in client.get("/").text
    assert client.get("/api/accounts").status_code == 200
    assert client.get("/api/backup/export?download=1").status_code == 200
    client.post("/api/logout")
    assert client.get("/api/accounts").status_code == 401


def test_cookie_is_secure_over_https():
    res = TestClient(app).post("/api/login", json={"password": PASSWORD}, headers={"x-forwarded-proto": "https"})
    assert "secure" in res.headers["set-cookie"].lower()


def test_render_refuses_plain_http(monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    assert _login(TestClient(app)).status_code == 403


def test_phone_login_uses_a_bearer_key():
    client = TestClient(app)
    res = _login(client, client="phone")
    assert "set-cookie" not in res.headers
    head = {"Authorization": f"Bearer {res.json()['key']}"}
    assert client.get("/api/accounts", headers=head).status_code == 200
    assert client.get("/api/accounts").status_code == 401


def test_wrong_changed_and_expired_keys_are_refused(monkeypatch):
    key = gate.make_key(PASSWORD)
    assert gate.key_is_valid(key)
    expires, rest = key.split(".", 1)
    for bad in ("", "x", "..", "a.b.c", key[:-2], f"{int(expires) + 9}.{rest}", key + "é"):
        assert not gate.key_is_valid(bad)
    assert not gate.key_is_valid(gate.make_key(PASSWORD, now=1000.0))
    monkeypatch.setenv("APP_PASSWORD", "another-password-2")
    assert not gate.key_is_valid(key)


@pytest.mark.parametrize("value", ["", "short"])
def test_closed_when_password_missing_or_short(monkeypatch, value):
    key = gate.make_key(PASSWORD)
    monkeypatch.setenv("APP_PASSWORD", value)
    client = TestClient(app)
    assert _login(client, password=value).status_code == 503
    assert client.get("/api/status", headers={"Authorization": f"Bearer {key}"}).status_code == 401


def test_wrong_passwords_are_limited():
    client = TestClient(app)
    for _ in range(gate.MAX_WRONG_PER_CALLER):
        assert _login(client, password="wrong").status_code == 401
    assert _login(client).status_code == 429


def test_faked_addresses_do_not_get_round_the_limit():
    client = TestClient(app)
    codes = [client.post("/api/login", json={"password": "wrong"}, headers={"x-forwarded-for": f"10.0.0.{i}"}).status_code
             for i in range(gate.MAX_WRONG_TOTAL + 1)]
    assert codes[-1] == 429 and set(codes[:-1]) == {401}


def test_other_apps_still_get_the_indmoney_token(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "correct-key-123")
    expiry = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=5)).isoformat()
    monkeypatch.setattr("src.api.broker_routes.load_token", lambda: {
        "token": "fake-token", "expires_at_ist": expiry, "refreshed_at_ist": expiry})
    client = TestClient(app)
    ok = client.get("/api/auth/token", headers={"Authorization": "Bearer correct-key-123", "Accept": "application/json"})
    assert ok.status_code == 200 and ok.json()["token"] == "fake-token"
    assert client.get("/api/auth/token", headers={"Authorization": "Bearer wrong"}).status_code == 403
    assert client.get("/api/auth/token", headers={"Authorization": f"Bearer {gate.make_key(PASSWORD)}"}).status_code == 403
    # and the apps' key does not open the accounts
    assert client.get("/api/accounts", headers={"Authorization": "Bearer correct-key-123"}).status_code == 401


def test_other_websites_cannot_use_the_login():
    res = TestClient(app).get("/health", headers={"Origin": "https://example.com"})
    assert "access-control-allow-credentials" not in res.headers
