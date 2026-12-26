"""A missing figure must read NO DATA. It must never be shown or used as a real one."""
import urllib.request
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.db.database as db_mod
import src.integrations.gold_engine as gold
from src.api.server import app
from src.integrations.mf_tracker import MutualFundsTracker
from tests.test_personal_finance import temp_db  # noqa: F401

PAGE = (Path(__file__).resolve().parent.parent / "frontend/index.html").read_text(encoding="utf-8")


@pytest.fixture
def no_net(temp_db, monkeypatch):  # noqa: F811
    def down(*a, **k):
        raise OSError("no network")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    monkeypatch.setattr(gold.requests, "get", down)
    monkeypatch.setattr(gold, "_LIVE_GOLD_CACHE", {"ts": 0.0, "rates": None})


def _fund():
    return MutualFundsTracker.get_portfolio()["holdings"][0]


def test_fund_without_live_nav_reads_no_data_and_its_sip_waits(no_net):
    r = MutualFundsTracker.add_fund("1", "Fund", "Equity", 100, 20.0, sip_day=1, monthly_sip_amount=5000)
    assert r["live_nav"] is None and _fund()["nav_date"] == "NO DATA"
    assert MutualFundsTracker.process_due_sips()["sips_posted"] == 0 and _fund()["units"] == 100


def test_failed_nav_does_not_replace_a_real_one(no_net):
    MutualFundsTracker.add_fund("1", "Fund", "Equity", 100, 20.0)
    conn = db_mod.get_connection()
    conn.execute("UPDATE mutual_funds SET latest_nav = 31.5, nav_date = '24-12-2026';")
    conn.commit()
    conn.close()
    MutualFundsTracker.add_fund("1", "Fund", "Equity", 10, 20.0)
    assert _fund()["latest_nav"] == 31.5 and _fund()["nav_date"] == "24-12-2026"


def test_saved_gold_rate_says_so_and_other_purities_are_not_calculated(no_net):
    v = gold.GoldEngine.update_gold_holding(10.0, 12000.0)
    assert v["source"].startswith("Saved rate of 20") and "NO DATA" in v["source"]
    assert v["rate_24k"] is None and v["rate_18k"] is None and v["rate_22k"] == 12000.0


def test_loan_safety_without_gold_value_is_not_safe(no_net):
    conn = db_mod.get_connection()
    conn.execute("DELETE FROM gold_holdings;")
    conn.commit()
    conn.close()
    r = TestClient(app).get("/api/gold-ltv").json()
    assert r["risk_level"] == "NO DATA" and r["ltv_pct"] is None


@pytest.mark.parametrize("claim", ["13256", "Balanced & Verified", "Goodreturns Kerala Verified", "21 Accounts",
                                   ">STATUS: BALANCED<", ">ACTIVE</span>", ">Live AMFI NAV</div>", ">Σ Dr == Σ Cr<"])
def test_page_starts_without_fixed_claims(claim):
    assert claim not in PAGE
