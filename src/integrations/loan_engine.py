"""
FinPlus+ Two-Way Loan & Liability Accounting Engine
App #5
Supports:
Option A: Auto-Accrue daily simple interest from start date & annual rate (%)
Option B: Manual Realized Interest
Reconciles linked liability accounts while preserving Trial Balance equality.
"""

from datetime import datetime
from typing import Dict, Any, List
from src.db.database import get_connection, IS_POSTGRES
from src.utils.time_and_logger import setup_logger, get_ist_now

logger = setup_logger("LoanEngine")


def _compute_loan_interest(principal: float, start_date: str, rate: float, mode: str, manual_interest: float) -> Dict[str, Any]:
    """Computes daily accrued interest up to today (IST) for AUTO mode, or returns manual interest."""
    today = get_ist_now().date()
    days = 0
    years = 0.0
    accrued = 0.0
    daily_rate = round(principal * (rate / 100.0) / 365.0, 2)

    if mode == "AUTO":
        try:
            s_date = datetime.strptime(start_date, "%Y-%m-%d").date()
            days = max(1, (today - s_date).days) if today >= s_date else 0
            years = round(days / 365.0, 2)
            accrued = round(principal * (rate / 100.0) * (days / 365.0), 2)
        except Exception:
            accrued = 0.0
    else:
        accrued = round(float(manual_interest), 2)

    return {
        "accrued_days": days,
        "accrued_years": years,
        "accrued_interest": accrued,
        "daily_interest": daily_rate if mode == "AUTO" else 0.0,
        "total_liability": round(principal + accrued, 2),
    }


def _reconcile_account_balance(cursor, account_code: str):
    """Sums all loans for account_code and updates accounts + Owner's Capital (3100) delta."""
    cursor.execute(
        "SELECT principal, start_date, annual_rate_pct, mode, COALESCE(manual_realized_interest, 0.0) AS manual_realized_interest FROM loans WHERE account_code = ?;",
        (account_code,),
    )
    rows = cursor.fetchall()
    total_for_code = 0.0
    for r in rows:
        calc = _compute_loan_interest(
            float(r["principal"]),
            r["start_date"],
            float(r["annual_rate_pct"]),
            r["mode"],
            float(r["manual_realized_interest"]),
        )
        total_for_code = round(total_for_code + calc["total_liability"], 2)

    cursor.execute("SELECT balance FROM accounts WHERE code = ?;", (account_code,))
    old_row = cursor.fetchone()
    if not old_row:
        return
    old_val = float(old_row[0])
    delta = round(total_for_code - old_val, 2)

    cursor.execute("UPDATE accounts SET balance = ? WHERE code = ?;", (total_for_code, account_code))
    if delta != 0.0:
        # Increasing a liability reduces Owner's Equity (3100) to preserve A = L + E
        cursor.execute("UPDATE accounts SET balance = balance - ? WHERE code = '3100';", (delta,))


class LoanEngine:
    @staticmethod
    def get_loans() -> List[Dict[str, Any]]:
        """Returns all loans with live daily accrued or manual liabilities."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id, loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi FROM loans ORDER BY id ASC;")
            rows = cursor.fetchall()
            # Keep Balance Sheet liability accounts in sync with today's accrued interest
            codes = {r["account_code"] for r in rows if r["mode"] == "AUTO"}
            if codes:
                for code in codes:
                    _reconcile_account_balance(cursor, code)
                conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        results = []
        for r in rows:
            p = float(r["principal"])
            rate = float(r["annual_rate_pct"])
            mode = r["mode"]
            start_str = r["start_date"]
            manual_int = float(r["manual_realized_interest"] or 0.0)
            calc = _compute_loan_interest(p, start_str, rate, mode, manual_int)

            results.append({
                "id": r["id"],
                "loan_id": r["id"],
                "loan_name": r["loan_name"],
                "account_code": r["account_code"],
                "principal": p,
                "start_date": start_str,
                "annual_rate_pct": rate,
                "mode": mode,
                "manual_realized_interest": manual_int,
                "accrued_days": calc["accrued_days"],
                "accrued_years": calc["accrued_years"],
                "accrued_interest": calc["accrued_interest"],
                "daily_interest": calc["daily_interest"],
                "total_liability": calc["total_liability"],
                "monthly_emi": float(r["monthly_emi"] or 0.0),
            })

        return results

    @staticmethod
    def create_loan(loan_name: str, account_code: str, principal: float, start_date: str, rate: float, mode: str = "AUTO", manual_interest: float = 0.0) -> Dict[str, Any]:
        """Creates a new loan (e.g. PNB Gold Loan 9.5% or KSFE Gold Loan 10.5%) and reconciles the Balance Sheet."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT code FROM accounts WHERE code = ?;", (account_code,))
            if not cursor.fetchone():
                raise ValueError(f"Account code {account_code} does not exist.")

            if IS_POSTGRES:
                cursor.execute(
                    """
                    INSERT INTO loans (loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0.0) RETURNING id;
                    """,
                    (loan_name, account_code, principal, start_date, rate, mode, manual_interest),
                )
                loan_id = cursor.fetchone()["id"]
            else:
                cursor.execute(
                    """
                    INSERT INTO loans (loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0.0);
                    """,
                    (loan_name, account_code, principal, start_date, rate, mode, manual_interest),
                )
                loan_id = cursor.lastrowid

            _reconcile_account_balance(cursor, account_code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        logger.info(f"Created loan #{loan_id}: {loan_name} @ {rate}% ({account_code}).")
        return {"status": "CREATED", "id": loan_id, "loan_name": loan_name}

    @staticmethod
    def update_loan(loan_id: int, principal: float, start_date: str, rate: float, mode: str, manual_interest: float = 0.0):
        """Updates a loan and reconciles its linked account on the Balance Sheet."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT account_code FROM loans WHERE id = ?;", (loan_id,))
            loan_row = cursor.fetchone()
            if not loan_row:
                raise ValueError(f"Loan #{loan_id} not found.")
            account_code = loan_row["account_code"]

            cursor.execute(
                """
                UPDATE loans
                SET principal = ?, start_date = ?, annual_rate_pct = ?, mode = ?, manual_realized_interest = ?
                WHERE id = ?;
                """,
                (principal, start_date, rate, mode, manual_interest, loan_id),
            )
            _reconcile_account_balance(cursor, account_code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        logger.info(f"Loan #{loan_id} ({account_code}) updated: Principal ₹{principal}.")

    @staticmethod
    def delete_loan(loan_id: int):
        """Deletes/closes a loan and reconciles its linked account on the Balance Sheet."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT account_code FROM loans WHERE id = ?;", (loan_id,))
            loan_row = cursor.fetchone()
            if not loan_row:
                raise ValueError(f"Loan #{loan_id} not found.")
            account_code = loan_row["account_code"]

            cursor.execute("DELETE FROM loans WHERE id = ?;", (loan_id,))
            _reconcile_account_balance(cursor, account_code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def sync_all_loan_liabilities():
        """Reconciles all loan-linked liability accounts up to today's accrued interest."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT DISTINCT account_code FROM loans;")
            codes = [r["account_code"] for r in cursor.fetchall()]
            for code in codes:
                _reconcile_account_balance(cursor, code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def pay_loan(loan_id: int, amount: float, bank_account_code: str = "1110", pay_type: str = "PRINCIPAL") -> Dict[str, Any]:
        """Records a 1-tap loan principal repayment or interest payment with double-entry JV."""
        from src.accounting.double_entry_engine import DoubleEntryEngine

        amt = round(float(amount), 2)
        if amt <= 0:
            raise ValueError("Payment amount must be positive.")

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT loan_name, account_code, principal FROM loans WHERE id = ?;", (loan_id,))
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Loan #{loan_id} not found.")
            loan_name = row["loan_name"]
            account_code = row["account_code"]
            old_principal = float(row["principal"])

            if pay_type.upper() == "PRINCIPAL":
                new_principal = round(max(0.0, old_principal - amt), 2)
                cursor.execute("UPDATE loans SET principal = ? WHERE id = ?;", (new_principal, loan_id))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        today_str = get_ist_now().strftime("%Y-%m-%d")
        if pay_type.upper() == "INTEREST":
            voucher = DoubleEntryEngine.post_voucher(
                voucher_date=today_str,
                narration=f"Loan Interest Paid - {loan_name}",
                entries=[
                    {"account_code": "5210", "debit": amt, "credit": 0.0},
                    {"account_code": bank_account_code, "debit": 0.0, "credit": amt},
                ],
                source="LOAN_PAYMENT",
            )
        else:
            voucher = DoubleEntryEngine.post_voucher(
                voucher_date=today_str,
                narration=f"Loan Principal Repaid - {loan_name}",
                entries=[
                    {"account_code": account_code, "debit": amt, "credit": 0.0},
                    {"account_code": bank_account_code, "debit": 0.0, "credit": amt},
                ],
                source="LOAN_PAYMENT",
            )

        return {"status": "PAID", "loan_id": loan_id, "amount": amt, "pay_type": pay_type.upper(), "voucher_no": voucher["voucher_no"]}
