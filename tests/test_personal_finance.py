"""
Focused unit and API tests for FinPlus+ Personal Finance & Double-Entry Accounting Engine.
Uses an isolated temporary SQLite database per test.
"""

import pytest
from fastapi.testclient import TestClient

import config.settings as settings
import src.db.database as db_mod
from src.accounting.double_entry_engine import DoubleEntryEngine
from src.integrations.gold_engine import GoldEngine
from src.integrations.loan_engine import LoanEngine
from src.api.server import app


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_finance.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "IS_POSTGRES", False)
    db_mod.init_database()
    return db_file


def test_post_voucher_and_uniqueness(temp_db):
    res1 = DoubleEntryEngine.post_voucher(
        voucher_date="2027-01-15",
        narration="Salary credit",
        entries=[
            {"account_code": "1110", "debit": 50000.0, "credit": 0.0},
            {"account_code": "4110", "debit": 0.0, "credit": 50000.0},
        ],
    )
    assert res1["status"] == "SUCCESS"
    assert res1["voucher_id"] == 1
    assert res1["voucher_no"] == "JV-2027-001"

    res2 = DoubleEntryEngine.post_voucher(
        voucher_date="2027-01-16",
        narration="Rent payment",
        entries=[
            {"account_code": "5110", "debit": 12000.0, "credit": 0.0},
            {"account_code": "1110", "debit": 0.0, "credit": 12000.0},
        ],
    )
    assert res2["voucher_no"] == "JV-2027-002"

    # Delete first voucher and post a third: MAX(voucher_id)+1 avoids UNIQUE collision with JV-2027-002
    conn = db_mod.get_connection()
    try:
        conn.execute("DELETE FROM journal_vouchers WHERE voucher_id = ?;", (res1["voucher_id"],))
        conn.commit()
    finally:
        conn.close()

    res3 = DoubleEntryEngine.post_voucher(
        voucher_date="2027-01-17",
        narration="Groceries",
        entries=[
            {"account_code": "5120", "debit": 3000.0, "credit": 0.0},
            {"account_code": "1110", "debit": 0.0, "credit": 3000.0},
        ],
    )
    assert res3["voucher_no"] == "JV-2027-003"

    tb = DoubleEntryEngine.get_trial_balance()
    assert tb["is_balanced"] is True

    with pytest.raises(ValueError, match="Double-entry violation"):
        DoubleEntryEngine.post_voucher(
            voucher_date="2027-01-17",
            narration="Unbalanced",
            entries=[
                {"account_code": "1110", "debit": 100.0, "credit": 0.0},
                {"account_code": "4110", "debit": 0.0, "credit": 50.0},
            ],
        )


def test_create_account_opening_balance_and_404s(temp_db):
    client = TestClient(app)

    # Create account with non-zero opening balance -> balanced via 3100
    resp = client.post(
        "/api/accounts",
        json={
            "code": "1199",
            "name": "Test Wallet",
            "type": "ASSET",
            "sub_type": "Current Asset",
            "opening_balance": 2500.0,
            "description": "Test",
        },
    )
    assert resp.status_code == 200

    tb = DoubleEntryEngine.get_trial_balance()
    assert tb["is_balanced"] is True
    assert tb["total_debit"] == 2500.0
    assert tb["total_credit"] == 2500.0

    # Duplicate account -> 400
    dup = client.post(
        "/api/accounts",
        json={
            "code": "1199",
            "name": "Dup Wallet",
            "type": "ASSET",
            "sub_type": "Current Asset",
        },
    )
    assert dup.status_code == 400

    # Update / Delete missing account -> 404
    upd_404 = client.put(
        "/api/accounts/9999",
        json={"name": "Missing", "sub_type": "Current Asset", "description": ""},
    )
    assert upd_404.status_code == 404

    del_404 = client.delete("/api/accounts/9999")
    assert del_404.status_code == 404


def test_gold_engine_updates_only_target_row(temp_db):
    conn = db_mod.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO gold_holdings (asset_name, grams, purity, market_rate_per_gram, haircut_pct, last_updated)
            VALUES ('Secondary Sovereign', 50.0, '22K', 10000.0, 23.0, '2026-01-01T00:00:00Z');
            """
        )
        conn.commit()
    finally:
        conn.close()

    val = GoldEngine.update_gold_holding(grams=10.0, rate=14000.0)
    assert val["grams"] == 10.0
    assert val["net_recognized_asset_value"] == round(10.0 * 14000.0 * 0.77, 2)

    conn = db_mod.get_connection()
    try:
        rows = conn.execute("SELECT id, asset_name, grams FROM gold_holdings ORDER BY id ASC;").fetchall()
        assert len(rows) == 2
        assert rows[0]["grams"] == 10.0
        assert rows[1]["grams"] == 50.0  # Untouched!
    finally:
        conn.close()

    tb = DoubleEntryEngine.get_trial_balance()
    assert tb["is_balanced"] is True


def test_loan_engine_uses_loan_account_code(temp_db):
    conn = db_mod.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO loans (loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi)
            VALUES ('Personal Loan', '2230', 100000.0, '2026-01-01', 12.0, 'MANUAL', 5000.0, 4500.0);
            """
        )
        conn.commit()
        loan_id = conn.execute("SELECT id FROM loans WHERE account_code = '2230';").fetchone()["id"]
    finally:
        conn.close()

    LoanEngine.update_loan(
        loan_id=loan_id,
        principal=80000.0,
        start_date="2026-01-01",
        rate=12.0,
        mode="MANUAL",
        manual_interest=2500.0,
    )

    conn = db_mod.get_connection()
    try:
        bal_2230 = conn.execute("SELECT balance FROM accounts WHERE code = '2230';").fetchone()["balance"]
        bal_2210 = conn.execute("SELECT balance FROM accounts WHERE code = '2210';").fetchone()["balance"]
        assert bal_2230 == 82500.0
        assert bal_2210 == 0.0
    finally:
        conn.close()

    with pytest.raises(ValueError, match="not found"):
        LoanEngine.update_loan(9999, 1000.0, "2026-01-01", 10.0, "MANUAL", 0.0)


def test_backup_export_and_import_roundtrip(temp_db):
    client = TestClient(app)
    r1 = client.post(
        "/api/accounts",
        json={
            "code": "1188",
            "name": "Backup Test Wallet",
            "type": "ASSET",
            "sub_type": "Current Asset",
            "opening_balance": 5000.0,
            "description": "Roundtrip",
        },
    )
    assert r1.status_code == 200

    exp = client.get("/api/backup/export")
    assert exp.status_code == 200
    payload = exp.json()
    assert len(payload["data"]["accounts"]) >= 1
    assert len(payload["data"]["journal_vouchers"]) >= 1

    imp = client.post("/api/backup/import", json=payload)
    assert imp.status_code == 200
    assert imp.json()["status"] == "RESTORED"
    assert imp.json()["accounts_restored"] == len(payload["data"]["accounts"])
    assert imp.json()["vouchers_restored"] == len(payload["data"]["journal_vouchers"])


def test_auto_sip_posts_once_per_month_and_balances(temp_db):
    from src.integrations.mf_tracker import MutualFundsTracker
    from src.utils.time_and_logger import get_ist_now

    today_day = get_ist_now().day
    conn = db_mod.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO mutual_funds (scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day, monthly_sip_amount, last_sip_month, last_updated)
            VALUES ('149185', 'Kotak Multi Cap', 'Multi-Cap', 100.0, 20.0, 25.0, '01-12-2026', ?, 5000.0, '', '2026-12-01T00:00:00Z');
            """,
            (today_day,),
        )
        conn.commit()
    finally:
        conn.close()

    res1 = MutualFundsTracker.process_due_sips()
    assert res1["sips_posted"] == 1
    assert res1["details"][0]["units_added"] == 200.0  # 5000 / 25

    # Second call in the same month must be idempotent (0 posted)
    res2 = MutualFundsTracker.process_due_sips()
    assert res2["sips_posted"] == 0

    tb = DoubleEntryEngine.get_trial_balance()
    assert tb["is_balanced"] is True


def test_pnb_and_ksfe_gold_loans_daily_accrual(temp_db):
    from datetime import timedelta
    from src.utils.time_and_logger import get_ist_now

    client = TestClient(app)
    ten_days_ago = (get_ist_now().date() - timedelta(days=10)).strftime("%Y-%m-%d")

    r1 = client.post(
        "/api/loans",
        json={
            "loan_name": "PNB Gold Loan #1",
            "account_code": "2230",
            "principal": 100000.0,
            "start_date": ten_days_ago,
            "annual_rate_pct": 9.5,
            "mode": "AUTO",
        },
    )
    assert r1.status_code == 200

    r2 = client.post(
        "/api/loans",
        json={
            "loan_name": "KSFE Gold Loan #1",
            "account_code": "2230",
            "principal": 50000.0,
            "start_date": ten_days_ago,
            "annual_rate_pct": 10.5,
            "mode": "AUTO",
        },
    )
    assert r2.status_code == 200

    loans = client.get("/api/loans").json()
    assert len(loans) == 2
    assert loans[0]["accrued_days"] == 10
    assert loans[0]["accrued_interest"] == round(100000.0 * 0.095 * (10 / 365.0), 2)
    assert loans[1]["accrued_interest"] == round(50000.0 * 0.105 * (10 / 365.0), 2)

    tb = DoubleEntryEngine.get_trial_balance()
    assert tb["is_balanced"] is True


def test_ltv_snapshots_pay_loan_and_redeem_mf(temp_db):
    client = TestClient(app)
    GoldEngine.update_gold_holding(grams=100.0, rate=10000.0)
    r_loan = client.post(
        "/api/loans",
        json={"loan_name": "PNB Test", "account_code": "2230", "principal": 500000.0, "start_date": "2026-11-01", "annual_rate_pct": 9.5, "mode": "AUTO"},
    )
    assert r_loan.status_code == 200
    loan_id = r_loan.json()["id"]

    ltv = client.get("/api/gold-ltv").json()
    assert ltv["gross_gold_value"] == 1000000.0
    assert ltv["ltv_pct"] > 50.0
    assert ltv["risk_level"] == "SAFE"

    pay = client.post(f"/api/loans/{loan_id}/pay", json={"amount": 10000.0, "bank_account_code": "1110", "pay_type": "INTEREST"})
    assert pay.status_code == 200
    assert pay.json()["status"] == "PAID"

    # Snapshot recorded via /api/status
    st = client.get("/api/status")
    assert st.status_code == 200
    snaps = client.get("/api/snapshots").json()
    assert len(snaps) == 1

    # Redeem MF
    conn = db_mod.get_connection()
    try:
        conn.execute(
            "INSERT INTO mutual_funds (scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day, monthly_sip_amount, last_sip_month, last_updated) VALUES ('149185', 'Kotak', 'Multi-Cap', 100.0, 20.0, 25.0, '01-12-2026', 2, 0.0, '', '2026-12-01T00:00:00Z');"
        )
        conn.commit()
    finally:
        conn.close()
    red = client.post("/api/mutual-funds/149185/redeem", json={"units": 40.0, "bank_account_code": "1110"})
    assert red.status_code == 200
    assert red.json()["proceeds"] == 1000.0


def test_daily_cash_meter_carryover(temp_db):
    import calendar
    from src.utils.time_and_logger import get_ist_now

    client = TestClient(app)
    now_ist = get_ist_now()
    days_rem = max(1, calendar.monthrange(now_ist.year, now_ist.month)[1] - now_ist.day + 1)
    start_liquid = 20.0 * days_rem
    today_str = now_ist.strftime("%Y-%m-%d")

    # Seed Cash+Bank = 20 * days_rem
    conn = db_mod.get_connection()
    try:
        conn.execute("UPDATE accounts SET balance = ? WHERE code = '1110';", (start_liquid,))
        conn.commit()
    finally:
        conn.close()

    # Spend 25 today -> tomorrow meter should be 15
    r1 = client.post(
        "/api/journal/vouchers",
        json={
            "voucher_date": today_str,
            "narration": "Snacks",
            "entries": [
                {"account_code": "5120", "debit": 25.0, "credit": 0.0},
                {"account_code": "1110", "debit": 0.0, "credit": 25.0},
            ],
        },
    )
    assert r1.status_code == 200
    cm = client.get("/api/cash-meter").json()
    assert cm["today_allowance"] == 20.0
    assert cm["today_spent"] == 25.0
    assert cm["tomorrow_meter"] == 15.0
