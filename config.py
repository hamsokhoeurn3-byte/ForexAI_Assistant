"""Settings loaded from .env (next to this file)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")


def _text(name, default=""):
    return os.getenv(name, "").strip() or default


def _bool(name, default=False):
    return _text(name, str(default)).lower() in ("1", "true", "yes", "on")


def _list(name, default):
    return [x.strip() for x in _text(name, default).split(",") if x.strip()]


TELEGRAM_BOT_TOKEN = _text("TELEGRAM_BOT_TOKEN")
TELEGRAM_USER_ID = int(_text("TELEGRAM_USER_ID", "0"))

GEMINI_API_KEY = _text("GEMINI_API_KEY")
GEMINI_MODEL = _text("GEMINI_MODEL", "gemini-3.5-flash-lite")

DATA_SOURCE = _text("DATA_SOURCE", "mt5").lower()
TWELVE_DATA_API_KEY = _text("TWELVE_DATA_API_KEY")

MT5_LOGIN = int(_text("MT5_LOGIN", "0"))
MT5_PASSWORD = _text("MT5_PASSWORD")
MT5_SERVER = _text("MT5_SERVER")
MT5_PATH = _text("MT5_PATH")
MT5_SYMBOL_SUFFIX = _text("MT5_SYMBOL_SUFFIX")

PAIRS = [p.upper() for p in _list("PAIRS", "EUR/USD,GBP/USD,USD/JPY,XAU/USD")]
MODES = [m.lower() for m in _list("MODES", "scalp,swing")]

AUTO_ALERTS = _bool("AUTO_ALERTS", True)
SCAN_MINUTES = max(1, int(_text("SCAN_MINUTES", "5")))
DAILY_REPORT_HOUR_UTC = int(_text("DAILY_REPORT_HOUR_UTC", "13"))

ALLOW_DEMO_TRADING = _bool("ALLOW_DEMO_TRADING")
RISK_PERCENT = min(float(_text("RISK_PERCENT", "0.5")), 2.0)
MAX_OPEN_TRADES = int(_text("MAX_OPEN_TRADES", "2"))
MAX_TRADES_PER_DAY = int(_text("MAX_TRADES_PER_DAY", "5"))
MAX_DAILY_LOSS_PERCENT = float(_text("MAX_DAILY_LOSS_PERCENT", "2"))
MAX_SPREAD_FRACTION_OF_STOP = float(_text("MAX_SPREAD_FRACTION_OF_STOP", "0.15"))
NEWS_BLACKOUT_MINUTES = int(_text("NEWS_BLACKOUT_MINUTES", "30"))

DB_PATH = ROOT / "data" / "assistant.db"
LOG_PATH = ROOT / "logs" / "bot.log"
