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


def _compute_loan_interest(principal: float, start_date: str, rate: float, mode: str, manual_interest: float, payments=()) -> Dict[str, Any]:
    """Interest up to today (IST): daily simple interest for AUTO, the typed figure for MANUAL.

    `principal` is what is still owed. Principal repaid earlier keeps the interest it earned up to the
    day it was repaid. Interest already paid is taken off what is due."""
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
            accrued = principal * (rate / 100.0) * (days / 365.0)
            for p in payments:
                if p["pay_type"] == "PRINCIPAL":
                    held = max(0, (datetime.strptime(p["paid_on"], "%Y-%m-%d").date() - s_date).days)
                    accrued += float(p["amount"]) * (rate / 100.0) * (held / 365.0)
            accrued = round(accrued, 2)
        except Exception:
            accrued = 0.0
    else:
        accrued = round(float(manual_interest), 2)

    paid = round(sum(float(p["amount"]) for p in payments if p["pay_type"] == "INTEREST"), 2)
    due = round(accrued - paid, 2)
    return {
        "interest_paid": paid,
        "interest_due": due,
        "accrued_days": days,
        "accrued_years": years,
        "accrued_interest": accrued,
        "daily_interest": daily_rate if mode == "AUTO" else 0.0,
        "total_liability": round(principal + due, 2),
    }


def _payments_by_loan(cursor) -> Dict[int, List[Dict[str, Any]]]:
    cursor.execute("SELECT loan_id, paid_on, pay_type, amount FROM loan_payments ORDER BY id ASC;")
    out: Dict[int, List[Dict[str, Any]]] = {}
    for r in cursor.fetchall():
        out.setdefault(r["loan_id"], []).append(
            {"paid_on": r["paid_on"], "pay_type": r["pay_type"], "amount": float(r["amount"])})
    return out


def _reconcile_account_balance(cursor, account_code: str):
    """Sums all loans for account_code and updates accounts + Owner's Capital (3100) delta."""
    payments = _payments_by_loan(cursor)
    cursor.execute(
        "SELECT id, principal, start_date, annual_rate_pct, mode, COALESCE(manual_realized_interest, 0.0) AS manual_realized_interest FROM loans WHERE account_code = ?;",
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
            payments.get(r["id"], ()),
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
            payments = _payments_by_loan(cursor)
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
            calc = _compute_loan_interest(p, start_str, rate, mode, manual_int, payments.get(r["id"], ()))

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
                "interest_paid": calc["interest_paid"],
                "interest_due": calc["interest_due"],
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

            cursor.execute("DELETE FROM loan_payments WHERE loan_id = ?;", (loan_id,))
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
        """Records a loan payment. Both kinds reduce what is owed: interest is already counted day by day,
        so paying it settles the interest due and is not a new expense. All or nothing."""
        from src.accounting.double_entry_engine import DoubleEntryEngine

        amt = round(float(amount), 2)
        kind = pay_type.upper()
        if amt <= 0:
            raise ValueError("Payment amount must be positive.")
        if kind not in ("INTEREST", "PRINCIPAL"):
            raise ValueError("Payment type must be INTEREST or PRINCIPAL.")

        today_str = get_ist_now().strftime("%Y-%m-%d")
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT loan_name, account_code, principal, start_date, annual_rate_pct, mode, COALESCE(manual_realized_interest, 0.0) AS manual_realized_interest FROM loans WHERE id = ?;",
                (loan_id,),
            )
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Loan #{loan_id} not found.")
            cursor.execute("SELECT type FROM accounts WHERE code = ?;", (bank_account_code,))
            bank = cursor.fetchone()
            if not bank or bank["type"] != "ASSET":
                raise ValueError(f"Account {bank_account_code} is not a bank or cash account.")

            account_code = row["account_code"]
            principal = float(row["principal"])
            calc = _compute_loan_interest(
                principal, row["start_date"], float(row["annual_rate_pct"]), row["mode"],
                float(row["manual_realized_interest"]), _payments_by_loan(cursor).get(loan_id, ()),
            )
            limit = calc["interest_due"] if kind == "INTEREST" else principal
            if amt > round(limit, 2):
                raise ValueError(f"Only ₹{max(limit, 0):,.2f} {kind.lower()} is due on {row['loan_name']}.")

            _reconcile_account_balance(cursor, account_code)  # bring interest up to today first
            label = "Loan Interest Paid" if kind == "INTEREST" else "Loan Principal Repaid"
            voucher = DoubleEntryEngine.post_voucher(
                voucher_date=today_str,
                narration=f"{label} - {row['loan_name']}",
                entries=[
                    {"account_code": account_code, "debit": amt, "credit": 0.0},
                    {"account_code": bank_account_code, "debit": 0.0, "credit": amt},
                ],
                source="LOAN_PAYMENT",
                conn=conn,
            )
            if kind == "PRINCIPAL":
                cursor.execute("UPDATE loans SET principal = ? WHERE id = ?;", (round(principal - amt, 2), loan_id))
            cursor.execute(
                "INSERT INTO loan_payments (loan_id, paid_on, pay_type, amount, voucher_no) VALUES (?, ?, ?, ?, ?);",
                (loan_id, today_str, kind, amt, voucher["voucher_no"]),
            )
            _reconcile_account_balance(cursor, account_code)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        return {"status": "PAID", "loan_id": loan_id, "amount": amt, "pay_type": kind, "voucher_no": voucher["voucher_no"]}
