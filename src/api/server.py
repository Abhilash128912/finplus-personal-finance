"""
FinPlus+ Wealth & Double-Entry Accounting Engine - FastAPI Server
App #5
Port: 8004
"""

import calendar
import os
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from contextlib import asynccontextmanager
import asyncio
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from typing import Dict, Any, List, Optional

from config.settings import APP_NAME, APP_CODE, SERVER_PORT, NTFY_TOPIC
from src.db.database import init_database, IS_POSTGRES, POSTGRES_ERROR, get_connection
from src.accounting.double_entry_engine import DoubleEntryEngine, get_period_statement
from src.integrations.journal_bridge import JournalBridge
from src.integrations.mf_tracker import MutualFundsTracker
from src.integrations.gold_engine import GoldEngine, fetch_live_kerala_gold_rates
from src.integrations.loan_engine import LoanEngine
from src.notifications.finance_ntfy import FinanceNTFYDispatcher
from src.utils.time_and_logger import setup_logger, get_utc_iso, get_ist_now, get_ist_time_str
from src.api.broker_routes import router as broker_router
from src.api.login_gate import router as login_router, login_gate, is_signed_in
from src.broker.token_keeper import token_keeper

logger = setup_logger("App05Server")

# Pydantic Input Schemas
class VoucherEntryInput(BaseModel):
    account_code: str
    debit: float = 0.0
    credit: float = 0.0

class VoucherInput(BaseModel):
    voucher_date: str
    narration: str
    entries: List[VoucherEntryInput]
    source: Optional[str] = "MANUAL"

class MutualFundInput(BaseModel):
    scheme_code: str
    scheme_name: str
    category: str = "Flexi Cap"
    units: float
    avg_buy_nav: float
    sip_day: int = 10
    monthly_sip_amount: float = 0.0

class SipConfigInput(BaseModel):
    monthly_sip_amount: float
    sip_day: int = 10

class GoldUpdateInput(BaseModel):
    grams: float
    market_rate_per_gram: float

class LoanUpdateInput(BaseModel):
    principal: float
    start_date: str
    annual_rate_pct: float
    mode: str = "AUTO"
    manual_realized_interest: float = 0.0

class LoanCreateInput(BaseModel):
    loan_name: str
    account_code: str = "2230"
    principal: float
    start_date: str
    annual_rate_pct: float
    mode: str = "AUTO"
    manual_realized_interest: float = 0.0

class LoanPayInput(BaseModel):
    amount: float
    bank_account_code: str = "1110"
    pay_type: str = "PRINCIPAL"

class MfRedeemInput(BaseModel):
    units: float
    bank_account_code: str = "1110"

class AccountInput(BaseModel):
    code: str
    name: str
    type: str
    sub_type: str
    opening_balance: float = 0.0
    description: Optional[str] = ""

class AccountUpdateInput(BaseModel):
    name: str
    sub_type: str
    description: Optional[str] = ""

class BackupImportInput(BaseModel):
    version: Optional[str] = "1.0"
    data: Dict[str, Any]

_AUTO_SYNC_LOCK = threading.Lock()
_LAST_AUTO_SYNC_TS = 0.0
_AUTO_SYNC_INTERVAL_SEC = 3600  # hourly: MF NAVs, SIPs, Kerala gold rate (it changes once or twice a day)


def _run_auto_market_sync(force: bool = False):
    """Automatically refreshes AMFI Mutual Fund NAVs and live 22K Gold rates in the background."""
    global _LAST_AUTO_SYNC_TS
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    now = time.time()
    if not force and (now - _LAST_AUTO_SYNC_TS) < _AUTO_SYNC_INTERVAL_SEC:
        return
    if not _AUTO_SYNC_LOCK.acquire(blocking=False):
        return
    try:
        if not force and (time.time() - _LAST_AUTO_SYNC_TS) < _AUTO_SYNC_INTERVAL_SEC:
            return
        _LAST_AUTO_SYNC_TS = time.time()
        try:
            MutualFundsTracker.sync_all_amfi_navs()
        except Exception as exc:
            logger.warning(f"Auto MF NAV sync skipped: {exc}")
        try:
            MutualFundsTracker.process_due_sips()
        except Exception as exc:
            logger.warning(f"Auto-SIP processing skipped: {exc}")
        try:
            live = fetch_live_kerala_gold_rates()
            if live:
                gold = GoldEngine.get_gold_valuation()
                if gold["grams"] > 0 and abs(gold["market_rate_per_gram"] - live["rate_22k"]) >= 1.0:
                    GoldEngine.update_gold_holding(gold["grams"], live["rate_22k"])
        except Exception as exc:
            logger.warning(f"Auto gold rate sync skipped: {exc}")
        try:
            LoanEngine.sync_all_loan_liabilities()
        except Exception as exc:
            logger.warning(f"Auto loan liability sync skipped: {exc}")
    finally:
        _AUTO_SYNC_LOCK.release()


def _trigger_auto_sync_if_due():
    if os.getenv("PYTEST_CURRENT_TEST"):
        return
    if (time.time() - _LAST_AUTO_SYNC_TS) >= _AUTO_SYNC_INTERVAL_SEC:
        threading.Thread(target=_run_auto_market_sync, daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {APP_NAME} ({APP_CODE}) on port {SERVER_PORT}...")
    await asyncio.to_thread(init_database)
    threading.Thread(target=_run_auto_market_sync, kwargs={"force": True}, daemon=True).start()
    await asyncio.to_thread(token_keeper.start)
    yield
    token_keeper.stop()
    logger.info(f"Shutting down {APP_NAME}...")

# The automatic /docs pages are off: they list every route and nothing uses them.
app = FastAPI(title=APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.middleware("http")(login_gate)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,  # another website may never use this browser's login
    allow_methods=["*"],
    allow_headers=["*"],
)

FRONTEND_DIR = BASE_DIR / "frontend"
FRONTEND_DIR.mkdir(parents=True, exist_ok=True)
app.include_router(broker_router)
app.include_router(login_router)
app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

@app.api_route("/", methods=["GET", "HEAD"])
def serve_dashboard(request: Request):
    index_path = FRONTEND_DIR / ("index.html" if is_signed_in(request) else "login.html")
    if index_path.exists():
        return FileResponse(index_path, headers={"Cache-Control": "no-store"})
    return JSONResponse({"status": "ready", "message": "App #5 frontend initializing..."})

@app.api_route("/health", methods=["GET", "HEAD"])
def health_check():
    return {"status": "ok", "app": APP_NAME, "app_code": APP_CODE, "port": SERVER_PORT}

def _net_worth_change(current: float) -> Dict[str, Any]:
    """Net worth change vs the previous day's snapshot and vs the first snapshot of this month."""
    today = get_ist_now().strftime("%Y-%m-%d")
    month = today[:7] + "-01"
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SELECT net_worth FROM net_worth_snapshots WHERE snapshot_date < ? ORDER BY snapshot_date DESC LIMIT 1;", (today,))
        prev = cur.fetchone()
        cur.execute("SELECT net_worth FROM net_worth_snapshots WHERE snapshot_date >= ? ORDER BY snapshot_date ASC LIMIT 1;", (month,))
        first = cur.fetchone()
    finally:
        conn.close()
    return {
        "since_yesterday": round(current - float(prev["net_worth"]), 2) if prev else None,
        "since_month_start": round(current - float(first["net_worth"]), 2) if first else None,
    }


def _record_daily_snapshot(bs: Dict[str, Any]):
    """Upserts today's IST Net Worth & portfolio snapshot into net_worth_snapshots."""
    snap_date = get_ist_now().strftime("%Y-%m-%d")
    gold_val = 0.0
    mf_val = 0.0
    for inv in bs.get("assets", {}).get("investments", []):
        if inv.get("code") == "1230":
            gold_val = float(inv.get("balance", 0.0))
        elif inv.get("code") == "1210":
            mf_val = float(inv.get("balance", 0.0))

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            INSERT INTO net_worth_snapshots (snapshot_date, net_worth, total_assets, total_liabilities, gold_value, mf_value, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(snapshot_date) DO UPDATE SET
                net_worth = excluded.net_worth,
                total_assets = excluded.total_assets,
                total_liabilities = excluded.total_liabilities,
                gold_value = excluded.gold_value,
                mf_value = excluded.mf_value,
                updated_at = excluded.updated_at;
            """,
            (
                snap_date,
                float(bs["net_worth"]),
                float(bs["assets"]["total_assets"]),
                float(bs["liabilities"]["total_liabilities"]),
                gold_val,
                mf_val,
                get_utc_iso(),
            ),
        )
        conn.commit()
    except Exception as exc:
        conn.rollback()
        logger.warning(f"Snapshot record skipped: {exc}")
    finally:
        conn.close()


@app.get("/api/status")
def get_system_status():
    _trigger_auto_sync_if_due()
    tb = DoubleEntryEngine.get_trial_balance()
    bs = DoubleEntryEngine.get_balance_sheet()
    pnl = DoubleEntryEngine.get_income_statement()
    period = get_period_statement()
    _record_daily_snapshot(bs)
    return {
        "app_name": APP_NAME,
        "app_code": APP_CODE,
        "port": SERVER_PORT,
        "trial_balance_balanced": tb["is_balanced"],
        "net_worth": bs["net_worth"],
        "total_assets": bs["assets"]["total_assets"],
        "total_liabilities": bs["liabilities"]["total_liabilities"],
        # "Net period surplus" = this month: income - expenses - loan interest accrued this month
        "net_surplus": period["net_period_surplus"],
        "savings_rate_pct": period["savings_rate_pct"],
        "period": period,
        "net_surplus_all_time": pnl["net_surplus"],
        "net_worth_change": _net_worth_change(bs["net_worth"]),
        "storage_mode": "CLOUD_POSTGRES" if IS_POSTGRES else "LOCAL_SQLITE",
        "is_persistent_cloud": IS_POSTGRES,
        "postgres_error": POSTGRES_ERROR,
        "utc_time": get_utc_iso(),
        "ist_time": get_ist_time_str()
    }

# ==================== ACCOUNTING ROUTES ====================

@app.get("/api/accounts")
def get_all_accounts():
    """Returns complete Chart of Accounts ordered by standard numeric codes."""
    from src.db.database import get_connection
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT code, name, type, sub_type, balance, description FROM accounts ORDER BY code ASC;")
        rows = cursor.fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()

@app.post("/api/accounts")
def create_account(acc: AccountInput):
    """Creates a new customized account in the Chart of Accounts."""
    from src.db.database import get_connection
    acc_type = acc.type.upper()
    if acc_type in ("REVENUE", "INCOME"):
        acc_type = "INCOME"
    if acc_type not in ("ASSET", "LIABILITY", "EQUITY", "INCOME", "EXPENSE"):
        raise HTTPException(status_code=400, detail=f"Invalid account type: {acc.type}")

    opening = round(float(acc.opening_balance), 2)
    if opening != 0.0 and acc.code == "3100":
        raise HTTPException(status_code=400, detail="Cannot set opening_balance directly on Equity Capital (3100).")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT code FROM accounts WHERE code = ?;", (acc.code,))
        if cursor.fetchone():
            raise HTTPException(status_code=400, detail=f"Account code {acc.code} already exists.")

        if opening != 0.0:
            cursor.execute("SELECT code FROM accounts WHERE code = '3100';")
            if not cursor.fetchone():
                raise HTTPException(status_code=400, detail="Contra equity account 3100 not found for opening balance.")

        cursor.execute("""
        INSERT INTO accounts (code, name, type, sub_type, balance, description)
        VALUES (?, ?, ?, ?, ?, ?);
        """, (acc.code, acc.name, acc_type, acc.sub_type, 0.0, acc.description or ''))
        conn.commit()
    finally:
        conn.close()

    if opening != 0.0:
        amt = abs(opening)
        is_debit_normal = acc_type in ("ASSET", "EXPENSE")
        if (is_debit_normal and opening > 0) or (not is_debit_normal and opening < 0):
            entries = [
                {"account_code": acc.code, "debit": amt, "credit": 0.0},
                {"account_code": "3100", "debit": 0.0, "credit": amt},
            ]
        else:
            entries = [
                {"account_code": acc.code, "debit": 0.0, "credit": amt},
                {"account_code": "3100", "debit": amt, "credit": 0.0},
            ]
        DoubleEntryEngine.post_voucher(
            voucher_date=get_ist_now().strftime("%Y-%m-%d"),
            narration=f"Opening balance for {acc.code} - {acc.name}",
            entries=entries,
            source="OPENING_BALANCE",
        )

    return {"status": "SUCCESS", "code": acc.code, "name": acc.name}

@app.put("/api/accounts/{code}")
def update_account(code: str, acc: AccountUpdateInput):
    """Updates an existing account's name, sub_type, or description."""
    from src.db.database import get_connection
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("""
        UPDATE accounts
        SET name = ?, sub_type = ?, description = ?
        WHERE code = ?;
        """, (acc.name, acc.sub_type, acc.description or '', code))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"Account code {code} not found.")
        conn.commit()
        return {"status": "SUCCESS", "code": code, "name": acc.name}
    finally:
        conn.close()

@app.delete("/api/accounts/{code}")
def delete_account(code: str):
    """Deletes an account if no journal vouchers are referencing it."""
    from src.db.database import get_connection
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM journal_entries WHERE account_code = ?;", (code,))
        count = cursor.fetchone()[0]
        if count > 0:
            raise HTTPException(status_code=400, detail=f"Cannot delete account {code} because it has {count} active journal entries. Set balance to 0 instead.")
        
        cursor.execute("DELETE FROM accounts WHERE code = ?;", (code,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"Account code {code} not found.")
        conn.commit()
        return {"status": "DELETED", "code": code}
    finally:
        conn.close()

@app.get("/api/balance-sheet")
def get_balance_sheet():
    """Returns classified Balance Sheet (Assets = Liabilities + Equity)."""
    return DoubleEntryEngine.get_balance_sheet()

@app.get("/api/income-statement")
def get_income_statement():
    """Returns Income & Expense Statement (P&L) with net period savings."""
    return DoubleEntryEngine.get_income_statement()

@app.get("/api/trial-balance")
def get_trial_balance():
    """Returns Trial Balance proving debit-credit equality."""
    return DoubleEntryEngine.get_trial_balance()

@app.get("/api/journal")
def get_journal(limit: int = 100):
    """Returns chronological General Journal audit vouchers."""
    return DoubleEntryEngine.get_journal(limit=limit)

@app.post("/api/journal/vouchers")
def post_voucher(voucher: VoucherInput):
    """Posts a new balanced double-entry journal voucher."""
    try:
        entries_dict = [e.model_dump() for e in voucher.entries]
        result = DoubleEntryEngine.post_voucher(
            voucher_date=voucher.voucher_date,
            narration=voucher.narration,
            entries=entries_dict,
            source=voucher.source or "MANUAL"
        )
        return result
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error(f"Error posting voucher: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/ledger/{account_code}")
def get_ledger(account_code: str):
    """Returns T-Account transaction history and running balance for any account."""
    try:
        return DoubleEntryEngine.get_ledger(account_code)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))

# ==================== MUTUAL FUNDS ROUTES ====================

@app.get("/api/mutual-funds")
def get_mutual_funds():
    """Returns Mutual Fund portfolio, invested amount, and live AMFI NAVs."""
    return MutualFundsTracker.get_portfolio()

@app.post("/api/mutual-funds")
def add_mutual_fund(fund: MutualFundInput):
    """Adds a new mutual fund scheme with live AMFI sync."""
    return MutualFundsTracker.add_fund(
        scheme_code=fund.scheme_code,
        scheme_name=fund.scheme_name,
        category=fund.category,
        units=fund.units,
        avg_buy_nav=fund.avg_buy_nav,
        sip_day=fund.sip_day,
        monthly_sip_amount=fund.monthly_sip_amount,
    )

@app.post("/api/mutual-funds/{scheme_code}/sip")
def update_mutual_fund_sip(scheme_code: str, sip: SipConfigInput):
    """Configures monthly Auto-SIP amount and day for a scheme."""
    try:
        return MutualFundsTracker.update_sip_config(scheme_code, sip.monthly_sip_amount, sip.sip_day)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))

@app.post("/api/mutual-funds/process-sips")
def process_due_sips(request: Request):
    """Processes any monthly SIP installments due up to today (admin)."""
    _require_admin(request)
    return MutualFundsTracker.process_due_sips()

@app.post("/api/mutual-funds/sync")
def sync_mutual_funds():
    """Forces an immediate live NAV refresh across all schemes from AMFI."""
    return MutualFundsTracker.sync_all_amfi_navs()

@app.post("/api/mutual-funds/{scheme_code}/redeem")
def redeem_mutual_fund(scheme_code: str, req: MfRedeemInput):
    """Redeems MF units and posts Dr Bank / Cr 1210."""
    try:
        return MutualFundsTracker.redeem_fund(scheme_code, req.units, req.bank_account_code)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

# ==================== GOLD & LOAN SUB-LEDGERS ====================

@app.get("/api/gold")
def get_gold_valuation():
    """Returns physical 22K gold valuation with 23% pledge haircut."""
    return GoldEngine.get_gold_valuation()

@app.post("/api/gold")
def update_gold(gold: GoldUpdateInput):
    """Updates physical gold holding weight or market rate."""
    return GoldEngine.update_gold_holding(gold.grams, gold.market_rate_per_gram)

@app.get("/api/loans")
def get_loans():
    """Returns two-way loan schedules and accrued liabilities."""
    return LoanEngine.get_loans()

@app.post("/api/loans")
def create_loan(loan: LoanCreateInput):
    """Creates a new loan (e.g. PNB Gold Loan 9.5% or KSFE Gold Loan 10.5%)."""
    try:
        return LoanEngine.create_loan(
            loan_name=loan.loan_name,
            account_code=loan.account_code,
            principal=loan.principal,
            start_date=loan.start_date,
            rate=loan.annual_rate_pct,
            mode=loan.mode,
            manual_interest=loan.manual_realized_interest,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

@app.post("/api/loans/{loan_id}")
def update_loan(loan_id: int, loan: LoanUpdateInput):
    """Updates a loan's principal, interest rate, or accounting mode."""
    try:
        LoanEngine.update_loan(
            loan_id=loan_id,
            principal=loan.principal,
            start_date=loan.start_date,
            rate=loan.annual_rate_pct,
            mode=loan.mode,
            manual_interest=loan.manual_realized_interest
        )
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    return {"status": "SUCCESS", "loan_id": loan_id}

@app.delete("/api/loans/{loan_id}")
def delete_loan(loan_id: int):
    """Deletes/closes a loan and updates its linked liability account."""
    try:
        LoanEngine.delete_loan(loan_id)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    return {"status": "DELETED", "loan_id": loan_id}

@app.post("/api/loans/{loan_id}/pay")
def pay_loan(loan_id: int, req: LoanPayInput):
    """1-tap loan principal repayment or interest payment."""
    try:
        return LoanEngine.pay_loan(loan_id, req.amount, req.bank_account_code, req.pay_type)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

@app.get("/api/gold-ltv")
def get_gold_ltv():
    """Computes Gold Loan-to-Value (LTV %) safety meter against 75% bank pledge limit."""
    gold = GoldEngine.get_gold_valuation()
    loans = LoanEngine.get_loans()
    gross_gold = float(gold.get("gross_market_value", 0.0))
    total_loans = round(sum(float(l.get("total_liability", 0.0)) for l in loans if l.get("account_code") == "2230"), 2)
    ltv_pct = round((total_loans / gross_gold) * 100.0, 2) if gross_gold > 0 else None  # no gold value: unknown, not "safe"
    max_safe_loan = round(gross_gold * 0.75, 2)
    headroom = round(max_safe_loan - total_loans, 2)
    risk = "NO DATA" if ltv_pct is None else "HIGH" if ltv_pct > 75.0 else ("WATCH" if ltv_pct >= 65.0 else "SAFE")
    return {
        "gross_gold_value": gross_gold,
        "total_gold_loans": total_loans,
        "ltv_pct": ltv_pct,
        "max_safe_loan_75pct": max_safe_loan,
        "safe_headroom": headroom,
        "risk_level": risk,
    }

@app.get("/api/snapshots")
def get_net_worth_snapshots(limit: int = 30):
    """Returns chronological Net Worth history snapshots."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT snapshot_date, net_worth, total_assets, total_liabilities, gold_value, mf_value FROM net_worth_snapshots ORDER BY snapshot_date ASC LIMIT ?;",
            (limit,),
        )
        return [dict(r) for r in cursor.fetchall()]
    finally:
        conn.close()

@app.get("/api/cash-meter")
def get_daily_cash_meter():
    """Computes liquid Cash+Bank daily spend allowance, today's total spend, and tomorrow's carryover meter."""
    now_ist = get_ist_now()
    today_str = now_ist.strftime("%Y-%m-%d")
    days_in_month = calendar.monthrange(now_ist.year, now_ist.month)[1]
    days_remaining = max(1, days_in_month - now_ist.day + 1)

    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT COALESCE(SUM(balance), 0.0) AS liquid FROM accounts WHERE code IN ('1110', '1120');")
        row = cursor.fetchone()
        current_liquid = round(float(row["liquid"] if row else 0.0), 2)

        # Total expenses paid today (sum of debits to EXPENSE accounts today)
        cursor.execute("""
            SELECT COALESCE(SUM(e.debit), 0.0) AS spent_today
            FROM journal_entries e
            JOIN journal_vouchers v ON e.voucher_id = v.voucher_id
            JOIN accounts a ON e.account_code = a.code
            WHERE v.voucher_date = ? AND a.type = 'EXPENSE';
        """, (today_str,))
        s_row = cursor.fetchone()
        today_spent = round(float(s_row["spent_today"] if s_row else 0.0), 2)
    finally:
        conn.close()

    liquid_start_of_today = round(current_liquid + today_spent, 2)
    today_allowance = round(liquid_start_of_today / days_remaining, 2)
    today_remaining = round(today_allowance - today_spent, 2)
    tomorrow_meter = round(today_allowance + today_remaining, 2)

    return {
        "date": today_str,
        "days_in_month": days_in_month,
        "days_remaining": days_remaining,
        "liquid_balance": current_liquid,
        "today_spent": today_spent,
        "today_allowance": today_allowance,
        "today_remaining": today_remaining,
        "tomorrow_meter": tomorrow_meter,
    }

# ==================== TRADING JOURNAL BRIDGE & ALERTS ====================

def _require_admin(request: Request) -> None:
    """Admin-only actions (not used by the phone app): Bearer ADMIN_TOKEN."""
    import hmac
    key = os.getenv("ADMIN_TOKEN", "").strip()
    sent = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not key or not hmac.compare_digest(sent.encode(), key.encode()):
        raise HTTPException(status_code=401, detail="ADMIN_TOKEN required")


@app.post("/api/journal-bridge/sync")
def sync_trading_journal(request: Request):
    """Reconciles actual REAL trades from App #4 journal.db into App #5 accounts 1140 & 4210 (admin)."""
    _require_admin(request)
    return JournalBridge.sync_real_trading_results()

# ==================== BACKUP EXPORT / IMPORT ====================

@app.get("/api/backup/export")
def export_backup(download: bool = False):
    """Exports all accounts, journal vouchers, entries, mutual funds, gold, and loans as JSON."""
    conn = get_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT code, name, type, sub_type, balance, description FROM accounts ORDER BY code ASC;")
        accounts = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT voucher_id, voucher_no, voucher_date, narration, source, created_at FROM journal_vouchers ORDER BY voucher_id ASC;")
        vouchers = [dict(r) for r in cursor.fetchall()]

        cursor.execute("""
            SELECT v.voucher_no, e.account_code, e.debit, e.credit
            FROM journal_entries e
            JOIN journal_vouchers v ON e.voucher_id = v.voucher_id
            ORDER BY e.entry_id ASC;
        """)
        entries = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day, COALESCE(monthly_sip_amount, 0.0) AS monthly_sip_amount, COALESCE(last_sip_month, '') AS last_sip_month, last_updated FROM mutual_funds ORDER BY id ASC;")
        mutual_funds = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT asset_name, grams, purity, market_rate_per_gram, haircut_pct, last_updated FROM gold_holdings ORDER BY id ASC;")
        gold_holdings = [dict(r) for r in cursor.fetchall()]

        cursor.execute("SELECT id, loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi FROM loans ORDER BY id ASC;")
        loans = [dict(r) for r in cursor.fetchall()]
        cursor.execute("SELECT loan_id, paid_on, pay_type, amount, voucher_no FROM loan_payments ORDER BY id ASC;")
        payments = [dict(r) for r in cursor.fetchall()]
        for l in loans:
            lid = l.pop("id")
            l["payments"] = [{k: v for k, v in p.items() if k != "loan_id"} for p in payments if p["loan_id"] == lid]
    finally:
        conn.close()

    payload = {
        "version": "1.0",
        "app_code": APP_CODE,
        "exported_at": get_ist_time_str(),
        "storage_mode": "CLOUD_POSTGRES" if IS_POSTGRES else "LOCAL_SQLITE",
        "data": {
            "accounts": accounts,
            "journal_vouchers": vouchers,
            "journal_entries": entries,
            "mutual_funds": mutual_funds,
            "gold_holdings": gold_holdings,
            "loans": loans,
        },
    }
    if download:
        fname = f"finplus_backup_{get_ist_now().strftime('%Y%m%d_%H%M%S')}.json"
        return JSONResponse(
            content=payload,
            headers={"Content-Disposition": f'attachment; filename="{fname}"'},
        )
    return payload

@app.post("/api/backup/import")
def import_backup(backup: BackupImportInput):
    """Atomically restores accounts, journal vouchers/entries, mutual funds, gold, and loans from a JSON backup."""
    data = backup.data or {}
    accounts = data.get("accounts", [])
    vouchers = data.get("journal_vouchers", [])
    entries = data.get("journal_entries", [])
    mutual_funds = data.get("mutual_funds", [])
    gold_holdings = data.get("gold_holdings", [])
    loans = data.get("loans", [])

    if not accounts:
        raise HTTPException(status_code=400, detail="Backup file has no accounts to restore.")

    conn = get_connection()
    try:
        cursor = conn.cursor()
        # Clear in FK-safe order
        cursor.execute("DELETE FROM journal_entries;")
        cursor.execute("DELETE FROM journal_vouchers;")
        cursor.execute("DELETE FROM mutual_funds;")
        cursor.execute("DELETE FROM gold_holdings;")
        cursor.execute("DELETE FROM loan_payments;")
        cursor.execute("DELETE FROM loans;")
        cursor.execute("DELETE FROM accounts;")

        for a in accounts:
            cursor.execute(
                "INSERT INTO accounts (code, name, type, sub_type, balance, description) VALUES (?, ?, ?, ?, ?, ?);",
                (a["code"], a["name"], a["type"], a["sub_type"], float(a.get("balance", 0.0)), a.get("description", "")),
            )

        voucher_no_to_id: Dict[str, int] = {}
        for v in vouchers:
            if IS_POSTGRES:
                cursor.execute(
                    "INSERT INTO journal_vouchers (voucher_no, voucher_date, narration, source, created_at) VALUES (?, ?, ?, ?, ?) RETURNING voucher_id;",
                    (v["voucher_no"], v["voucher_date"], v["narration"], v.get("source", "IMPORT"), v.get("created_at", get_utc_iso())),
                )
                vid = cursor.fetchone()["voucher_id"]
            else:
                cursor.execute(
                    "INSERT INTO journal_vouchers (voucher_no, voucher_date, narration, source, created_at) VALUES (?, ?, ?, ?, ?);",
                    (v["voucher_no"], v["voucher_date"], v["narration"], v.get("source", "IMPORT"), v.get("created_at", get_utc_iso())),
                )
                vid = cursor.lastrowid
            voucher_no_to_id[v["voucher_no"]] = vid

        for e in entries:
            vid = voucher_no_to_id.get(e.get("voucher_no"))
            if vid is None:
                raise ValueError(f"Orphan journal entry referencing unknown voucher_no: {e.get('voucher_no')}")
            cursor.execute(
                "INSERT INTO journal_entries (voucher_id, account_code, debit, credit) VALUES (?, ?, ?, ?);",
                (vid, e["account_code"], float(e.get("debit", 0.0)), float(e.get("credit", 0.0))),
            )

        for mf in mutual_funds:
            cursor.execute(
                "INSERT INTO mutual_funds (scheme_code, scheme_name, category, units, avg_buy_nav, latest_nav, nav_date, sip_day, monthly_sip_amount, last_sip_month, last_updated) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                (
                    mf["scheme_code"],
                    mf["scheme_name"],
                    mf.get("category", "Flexi Cap"),
                    float(mf.get("units", 0.0)),
                    float(mf.get("avg_buy_nav", 0.0)),
                    float(mf.get("latest_nav", 0.0)),
                    mf.get("nav_date", ""),
                    int(mf.get("sip_day", 10)),
                    float(mf.get("monthly_sip_amount", 0.0)),
                    mf.get("last_sip_month", ""),
                    mf.get("last_updated", get_utc_iso()),
                ),
            )

        for g in gold_holdings:
            cursor.execute(
                "INSERT INTO gold_holdings (asset_name, grams, purity, market_rate_per_gram, haircut_pct, last_updated) VALUES (?, ?, ?, ?, ?, ?);",
                (
                    g.get("asset_name", "22 Karat Gold"),
                    float(g.get("grams", 0.0)),
                    g.get("purity", "22K"),
                    float(g.get("market_rate_per_gram", 0.0)),
                    float(g.get("haircut_pct", 23.0)),
                    g.get("last_updated", get_utc_iso()),
                ),
            )

        for l in loans:
            cursor.execute(
                "INSERT INTO loans (loan_name, account_code, principal, start_date, annual_rate_pct, mode, manual_realized_interest, monthly_emi) VALUES (?, ?, ?, ?, ?, ?, ?, ?);",
                (
                    l["loan_name"],
                    l["account_code"],
                    float(l.get("principal", 0.0)),
                    l.get("start_date", ""),
                    float(l.get("annual_rate_pct", 0.0)),
                    l.get("mode", "AUTO"),
                    float(l.get("manual_realized_interest", 0.0)),
                    float(l.get("monthly_emi", 0.0)),
                ),
            )
            if l.get("payments"):
                cursor.execute("SELECT MAX(id) AS id FROM loans;")
                new_id = cursor.fetchone()["id"]
                for p in l["payments"]:
                    cursor.execute(
                        "INSERT INTO loan_payments (loan_id, paid_on, pay_type, amount, voucher_no) VALUES (?, ?, ?, ?, ?);",
                        (new_id, p["paid_on"], p["pay_type"], float(p["amount"]), p.get("voucher_no")),
                    )

        conn.commit()
    except HTTPException:
        conn.rollback()
        raise
    except Exception as exc:
        conn.rollback()
        logger.error(f"Backup import failed: {exc}")
        raise HTTPException(status_code=400, detail=f"Import failed: {exc}")
    finally:
        conn.close()

    return {
        "status": "RESTORED",
        "accounts_restored": len(accounts),
        "vouchers_restored": len(vouchers),
        "entries_restored": len(entries),
        "mutual_funds_restored": len(mutual_funds),
        "gold_restored": len(gold_holdings),
        "loans_restored": len(loans),
    }

