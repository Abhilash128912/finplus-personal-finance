"""
FinPlus+ Personal Finance & Double-Entry Accounting Engine
App #5 Settings & Configuration
Port: 8004
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# Load local .env file if present (gitignored, for laptop -> Cloud PostgreSQL sync)
_ENV_FILE = BASE_DIR / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _v = _line.split("=", 1)
        _k = _k.strip()
        _v = _v.strip().strip('"').strip("'")
        if _k and _k not in os.environ:
            os.environ[_k] = _v

# Database connection: PostgreSQL if DATABASE_URL is set (Render / Cloud), else local SQLite
DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DB_PATH = BASE_DIR / "personal_finance.db"
BACKUPS_DIR = BASE_DIR / "backups"

APP_NAME = "FinPlus+ Wealth & Double-Entry Accounting Engine"
APP_CODE = "APP_05_PERSONAL_FINANCE"
SERVER_PORT = int(os.getenv("PORT", 8004))
SERVER_HOST = "127.0.0.1"

# Trading Journal (App #4) SQLite path for local real-trade bridge
JOURNAL_DB_PATH = Path(os.getenv("JOURNAL_DB_PATH", r"D:\AI_APPS\finplus_trading_journal\data\journal.db"))

# NTFY configuration
NTFY_TOPIC = os.getenv("FINPLUS_NTFY_TOPIC", "finplus_wealth_alerts_2026")
NTFY_SERVER = "https://ntfy.sh"
