import pytest

import config.settings as settings
import src.db.database as db_mod


@pytest.fixture()
def temp_db(tmp_path, monkeypatch):
    db_file = tmp_path / "test_finance.db"
    monkeypatch.setattr(settings, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    monkeypatch.setattr(db_mod, "IS_POSTGRES", False)
    db_mod.init_database()
    return db_file


def test_period_statement_counts_this_month_and_loan_interest(temp_db):
    from src.accounting.double_entry_engine import DoubleEntryEngine, get_period_statement
    from src.db.database import get_connection
    DoubleEntryEngine.post_voucher("2026-11-15", "old salary", [{"account_code": "1110", "debit": 1000}, {"account_code": "4110", "credit": 1000}])
    DoubleEntryEngine.post_voucher("2026-12-01", "salary", [{"account_code": "1110", "debit": 29800}, {"account_code": "4110", "credit": 29800}])
    conn = get_connection(); cur = conn.cursor()
    cur.execute("INSERT INTO loans (loan_name, account_code, principal, start_date, annual_rate_pct, mode) VALUES ('L', '2230', 365000, '2025-01-01', 10, 'AUTO')")
    conn.commit(); conn.close()
    p = get_period_statement(period_start="2026-12-01", today="2026-12-10")
    assert p["income"] == 29800.0                      # November voucher excluded
    assert p["loan_interest_accrued"] == 1000.0        # 365000 x 10% / 365 x 10 days
    assert p["net_period_surplus"] == 28800.0
