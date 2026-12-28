"""Paying a loan must move money once: bank down, loan down, net worth unchanged."""
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src.accounting.double_entry_engine import DoubleEntryEngine, get_period_statement
from src.api.server import app
from src.db.database import get_connection
from src.integrations.loan_engine import LoanEngine
from src.utils.time_and_logger import get_ist_now
from tests.test_personal_finance import temp_db  # noqa: F401

api = TestClient(app)


@pytest.fixture
def loan(temp_db):  # noqa: F811
    DoubleEntryEngine.post_voucher("2026-01-01", "opening", [
        {"account_code": "1110", "debit": 200000}, {"account_code": "3100", "credit": 200000}], source="OPENING_BALANCE")
    start = (get_ist_now().date() - timedelta(days=100)).isoformat()
    return LoanEngine.create_loan("Gold", "2230", 365000, start, 10.0)["id"]  # Rs 100 a day


def _books():
    bs = DoubleEntryEngine.get_balance_sheet()
    conn = get_connection()
    bank = conn.execute("SELECT balance FROM accounts WHERE code = '1110';").fetchone()["balance"]
    conn.close()
    assert DoubleEntryEngine.get_trial_balance()["is_balanced"]
    return {"equity": round(bs["equity"]["total_equity"], 2), "bank": bank, "owed": bs["liabilities"]["total_liabilities"],
            "surplus": get_period_statement()["net_period_surplus"]}


def _pay(loan_id, amount, kind, bank="1110"):
    return api.post(f"/api/loans/{loan_id}/pay", json={"amount": amount, "bank_account_code": bank, "pay_type": kind})


@pytest.mark.parametrize("kind", ["INTEREST", "PRINCIPAL"])
def test_payment_moves_money_once(loan, kind):
    before = _books()
    assert before["owed"] == 375000
    assert _pay(loan, 4000, kind).status_code == 200
    after = _books()
    assert after["equity"] == before["equity"] and after["surplus"] == before["surplus"]
    assert after["bank"] == before["bank"] - 4000 and after["owed"] == before["owed"] - 4000


def test_interest_due_comes_down_and_principal_keeps_past_interest(loan):
    _pay(loan, 4000, "INTEREST")
    _pay(loan, 73000, "PRINCIPAL")
    row = LoanEngine.get_loans()[0]
    assert (row["principal"], row["accrued_interest"], row["interest_paid"], row["interest_due"]) == (292000, 10000, 4000, 6000)
    assert row["daily_interest"] == 80


@pytest.mark.parametrize("amount,kind,bank", [(10001, "INTEREST", "1110"), (365001, "PRINCIPAL", "1110"),
                                              (100, "INTEREST", "9999"), (100, "INTEREST", "5110"), (100, "OTHER", "1110")])
def test_wrong_payment_is_refused_and_changes_nothing(loan, amount, kind, bank):
    before = _books()
    assert _pay(loan, amount, kind, bank).status_code == 400
    assert _books() == before


def test_failed_payment_leaves_no_voucher(loan, monkeypatch):
    import src.integrations.loan_engine as le
    before, real, calls = _books(), le._reconcile_account_balance, []

    def fail_second(cursor, code):
        calls.append(code)
        if len(calls) == 2:
            raise RuntimeError("lost connection")
        return real(cursor, code)
    monkeypatch.setattr(le, "_reconcile_account_balance", fail_second)
    with pytest.raises(RuntimeError):
        LoanEngine.pay_loan(loan, 500, pay_type="INTEREST")
    monkeypatch.setattr(le, "_reconcile_account_balance", real)
    assert _books() == before and LoanEngine.get_loans()[0]["interest_paid"] == 0


def test_backup_and_restore_keep_payments(loan):
    _pay(loan, 4000, "INTEREST")
    before, rows = _books(), LoanEngine.get_loans()
    backup = api.get("/api/backup/export").json()
    assert api.post("/api/backup/import", json={"version": "1.0", "data": backup["data"]}).status_code == 200
    now = LoanEngine.get_loans()
    assert now[0]["interest_paid"] == 4000 and now[0]["total_liability"] == rows[0]["total_liability"] and _books() == before
