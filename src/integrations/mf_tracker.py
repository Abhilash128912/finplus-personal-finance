"""
FinPlus+ Mutual Funds Portfolio & AMFI Daily Tracker
App #5
Fetches official daily NAVs from AMFI (Association of Mutual Funds in India via api.mfapi.in)
Tracks invested amount, live market valuation, absolute/CAGR returns, and updates account 1210.
"""

import urllib.request
import json
from typing import List, Dict, Any, Optional
from src.db.database import get_connection
from src.utils.time_and_logger import setup_logger, get_utc_iso, get_ist_now

logger = setup_logger("MutualFundsTracker")

AMFI_API_BASE = "https://api.mfapi.in/mf"
NO_NAV = "NO DATA"


class MutualFundsTracker:
    """
    Manages user Mutual Fund holdings and fetches live AMFI daily NAVs.
    """

    @staticmethod
    def get_portfolio() -> Dict[str, Any]:
        """Returns all schemes, portfolio totals, and performance summary."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT id, scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day,
                   COALESCE(monthly_sip_amount, 0.0) AS monthly_sip_amount,
                   COALESCE(last_sip_month, '') AS last_sip_month,
                   last_updated
            FROM mutual_funds
            ORDER BY id ASC;
            """)
            funds = cursor.fetchall()
        finally:
            conn.close()

        holdings = []
        tot_invested = 0.0
        tot_current = 0.0

        for f in funds:
            units = float(f["units"])
            buy_nav = float(f["avg_buy_nav"])
            latest_nav = float(f["latest_nav"])

            invested = round(units * buy_nav, 2)
            current = round(units * latest_nav, 2)
            pnl = round(current - invested, 2)
            ret_pct = round((pnl / invested * 100), 2) if invested > 0 else 0.0

            tot_invested += invested
            tot_current += current

            holdings.append({
                "id": f["id"],
                "scheme_code": f["scheme_code"],
                "scheme_name": f["scheme_name"],
                "category": f["category"],
                "units": units,
                "avg_buy_nav": buy_nav,
                "latest_nav": latest_nav,
                "nav_date": f["nav_date"],
                "sip_day": f["sip_day"],
                "monthly_sip_amount": round(float(f["monthly_sip_amount"] or 0.0), 2),
                "last_sip_month": f["last_sip_month"] or "",
                "invested_amount": invested,
                "current_valuation": current,
                "net_pnl": pnl,
                "return_pct": ret_pct
            })

        tot_invested = round(tot_invested, 2)
        tot_current = round(tot_current, 2)
        tot_pnl = round(tot_current - tot_invested, 2)
        tot_ret_pct = round((tot_pnl / tot_invested * 100), 2) if tot_invested > 0 else 0.0

        return {
            "total_invested": tot_invested,
            "current_valuation": tot_current,
            "total_pnl": tot_pnl,
            "absolute_return_pct": tot_ret_pct,
            "schemes_count": len(holdings),
            "holdings": holdings,
            "updated_at": get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST")
        }

    @staticmethod
    def add_fund(scheme_code: str, scheme_name: str, category: str, units: float, avg_buy_nav: float, sip_day: int = 10, monthly_sip_amount: float = 0.0) -> Dict[str, Any]:
        """Adds a new mutual fund scheme and fetches its live AMFI NAV."""
        live_nav = avg_buy_nav
        nav_date = NO_NAV  # until AMFI answers; the buy price only keeps the holding at cost

        # Attempt to fetch live NAV from AMFI
        try:
            url = f"{AMFI_API_BASE}/{scheme_code}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode())
                if data.get("data"):
                    latest = data["data"][0]
                    live_nav = float(latest["nav"])
                    nav_date = latest["date"]
                    if not scheme_name and data.get("meta"):
                        scheme_name = data["meta"].get("scheme_name", scheme_name)
        except Exception as e:
            logger.warning(f"Could not fetch AMFI live NAV for {scheme_code}: {e}")

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("""
            INSERT INTO mutual_funds (scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day, monthly_sip_amount, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scheme_code) DO UPDATE SET
                units = mutual_funds.units + excluded.units,
                latest_nav = CASE WHEN excluded.nav_date = 'NO DATA' THEN mutual_funds.latest_nav ELSE excluded.latest_nav END,
                nav_date = CASE WHEN excluded.nav_date = 'NO DATA' THEN mutual_funds.nav_date ELSE excluded.nav_date END,
                sip_day = excluded.sip_day,
                monthly_sip_amount = CASE WHEN excluded.monthly_sip_amount > 0 THEN excluded.monthly_sip_amount ELSE mutual_funds.monthly_sip_amount END,
                last_updated = excluded.last_updated;
            """, (scheme_code, scheme_name, category, units, avg_buy_nav, live_nav, nav_date, sip_day, monthly_sip_amount, get_utc_iso()))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        # Update account 1210 in accounts table
        MutualFundsTracker.sync_valuation_to_balance_sheet()

        return {"status": "SUCCESS", "scheme_code": scheme_code, "live_nav": None if nav_date == NO_NAV else live_nav}

    @staticmethod
    def sync_all_amfi_navs() -> Dict[str, Any]:
        """Fetches live closing NAVs for all portfolio schemes from AMFI."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id, scheme_code FROM mutual_funds;")
            funds = cursor.fetchall()

            updated_count = 0
            for f in funds:
                code = f["scheme_code"]
                try:
                    url = f"{AMFI_API_BASE}/{code}"
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        data = json.loads(resp.read().decode())
                        if data.get("data"):
                            latest = data["data"][0]
                            nav = float(latest["nav"])
                            nav_date = latest["date"]
                            cursor.execute("""
                            UPDATE mutual_funds
                            SET latest_nav = ?, nav_date = ?, last_updated = ?
                            WHERE id = ?;
                            """, (nav, nav_date, get_utc_iso(), f["id"]))
                            updated_count += 1
                except Exception as e:
                    logger.error(f"Failed updating NAV for scheme {code}: {e}")

            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        # Update balance sheet account 1210
        MutualFundsTracker.sync_valuation_to_balance_sheet()

        return {
            "status": "COMPLETED",
            "updated_schemes": updated_count,
            "timestamp": get_ist_now().strftime("%Y-%m-%d %H:%M:%S IST")
        }

    @staticmethod
    def sync_valuation_to_balance_sheet():
        """Updates account 1210 in the accounts table to match the live portfolio market value."""
        portfolio = MutualFundsTracker.get_portfolio()
        tot_val = portfolio["current_valuation"]

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT balance FROM accounts WHERE code = '1210';")
            old_row = cursor.fetchone()
            old_val = float(old_row[0]) if old_row else 0.0
            delta = round(tot_val - old_val, 2)
            cursor.execute("UPDATE accounts SET balance = ? WHERE code = '1210';", (tot_val,))
            cursor.execute("UPDATE accounts SET balance = balance + ? WHERE code = '3100';", (delta,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        logger.info(f"Account 1210 (Mutual Funds) updated on Balance Sheet to ₹{tot_val}.")

    @staticmethod
    def update_sip_config(scheme_code: str, monthly_sip_amount: float, sip_day: int) -> Dict[str, Any]:
        """Updates monthly Auto-SIP amount and SIP day for an existing mutual fund scheme."""
        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE mutual_funds SET monthly_sip_amount = ?, sip_day = ?, last_updated = ? WHERE scheme_code = ?;",
                (round(float(monthly_sip_amount), 2), int(sip_day), get_utc_iso(), scheme_code),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Mutual fund scheme {scheme_code} not found.")
            conn.commit()
        finally:
            conn.close()
        return {"status": "UPDATED", "scheme_code": scheme_code, "monthly_sip_amount": monthly_sip_amount, "sip_day": sip_day}

    @staticmethod
    def process_due_sips() -> Dict[str, Any]:
        """Automatically posts monthly SIP installments due today or earlier this month (idempotent per month)."""
        from src.accounting.double_entry_engine import DoubleEntryEngine

        now_ist = get_ist_now()
        current_ym = now_ist.strftime("%Y-%m")
        today_str = now_ist.strftime("%Y-%m-%d")

        conn = get_connection()
        due_funds = []
        try:
            cursor = conn.cursor()
            cursor.execute("""
            SELECT id, scheme_code, scheme_name, units, avg_buy_nav, latest_nav, nav_date, sip_day,
                   COALESCE(monthly_sip_amount, 0.0) AS monthly_sip_amount,
                   COALESCE(last_sip_month, '') AS last_sip_month
            FROM mutual_funds
            WHERE COALESCE(monthly_sip_amount, 0.0) > 0;
            """)
            for row in cursor.fetchall():
                sip_day = int(row["sip_day"] or 10)
                last_ym = row["last_sip_month"] or ""
                if now_ist.day >= sip_day and last_ym != current_ym:
                    due_funds.append(dict(row))
        finally:
            conn.close()

        posted = []
        for f in due_funds:
            sip_amt = round(float(f["monthly_sip_amount"]), 2)
            # No real NAV yet: wait for AMFI, never work out units from the buy price
            nav = 0.0 if f["nav_date"] == NO_NAV else float(f["latest_nav"] or 0.0)
            if nav <= 0 or sip_amt <= 0:
                continue

            new_units = round(sip_amt / nav, 4)
            old_units = float(f["units"])
            old_avg = float(f["avg_buy_nav"])
            tot_units = round(old_units + new_units, 4)
            new_avg = round(((old_units * old_avg) + sip_amt) / tot_units, 4) if tot_units > 0 else nav

            conn = get_connection()
            try:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE mutual_funds SET units = ?, avg_buy_nav = ?, last_sip_month = ?, last_updated = ? WHERE id = ?;",
                    (tot_units, new_avg, current_ym, get_utc_iso(), f["id"]),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

            # Post double-entry voucher: Dr 1210 Mutual Funds, Cr 1110 Bank Savings
            DoubleEntryEngine.post_voucher(
                voucher_date=today_str,
                narration=f"Auto-SIP ₹{sip_amt:,.2f} ({new_units:.4f} units @ ₹{nav}) - {f['scheme_name']}",
                entries=[
                    {"account_code": "1210", "debit": sip_amt, "credit": 0.0},
                    {"account_code": "1110", "debit": 0.0, "credit": sip_amt},
                ],
                source="AUTO_SIP",
            )
            posted.append({"scheme_code": f["scheme_code"], "amount": sip_amt, "units_added": new_units})

        if posted:
            MutualFundsTracker.sync_valuation_to_balance_sheet()

        return {"status": "COMPLETED", "month": current_ym, "sips_posted": len(posted), "details": posted}

    @staticmethod
    def redeem_fund(scheme_code: str, units: float, bank_account_code: str = "1110") -> Dict[str, Any]:
        """Redeems/sells MF units at latest NAV, posts Dr Bank / Cr 1210 JV, and syncs Balance Sheet."""
        from src.accounting.double_entry_engine import DoubleEntryEngine

        sell_units = round(float(units), 4)
        if sell_units <= 0:
            raise ValueError("Units to redeem must be positive.")

        conn = get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id, scheme_name, units, latest_nav FROM mutual_funds WHERE scheme_code = ?;", (scheme_code,))
            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Scheme {scheme_code} not found.")
            existing_units = float(row["units"])
            if sell_units > existing_units + 1e-4:
                raise ValueError(f"Cannot redeem {sell_units} units; only {existing_units} units held.")

            nav = float(row["latest_nav"])
            proceeds = round(sell_units * nav, 2)
            remaining = round(max(0.0, existing_units - sell_units), 4)
            scheme_name = row["scheme_name"]

            if remaining < 0.0001:
                cursor.execute("DELETE FROM mutual_funds WHERE id = ?;", (row["id"],))
            else:
                cursor.execute("UPDATE mutual_funds SET units = ?, last_updated = ? WHERE id = ?;", (remaining, get_utc_iso(), row["id"]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

        voucher = DoubleEntryEngine.post_voucher(
            voucher_date=get_ist_now().strftime("%Y-%m-%d"),
            narration=f"Redeemed {sell_units:.4f} units @ ₹{nav} - {scheme_name}",
            entries=[
                {"account_code": bank_account_code, "debit": proceeds, "credit": 0.0},
                {"account_code": "1210", "debit": 0.0, "credit": proceeds},
            ],
            source="MF_REDEEM",
        )
        MutualFundsTracker.sync_valuation_to_balance_sheet()
        return {"status": "REDEEMED", "scheme_code": scheme_code, "units_sold": sell_units, "proceeds": proceeds, "voucher_no": voucher["voucher_no"]}

