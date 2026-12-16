
"""Settings loaded from .env (next to this file)."""
import os
import math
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
SCAN_MINUTES = int(_text("SCAN_MINUTES", "5"))
DAILY_REPORT_HOUR_UTC = int(_text("DAILY_REPORT_HOUR_UTC", "13"))

ALLOW_DEMO_TRADING = _bool("ALLOW_DEMO_TRADING")
RISK_PERCENT = float(_text("RISK_PERCENT", "0.5"))
MAX_OPEN_TRADES = int(_text("MAX_OPEN_TRADES", "2"))
MAX_TRADES_PER_DAY = int(_text("MAX_TRADES_PER_DAY", "5"))
MAX_DAILY_LOSS_PERCENT = float(_text("MAX_DAILY_LOSS_PERCENT", "2"))
MAX_SPREAD_FRACTION_OF_STOP = float(_text("MAX_SPREAD_FRACTION_OF_STOP", "0.15"))
NEWS_BLACKOUT_MINUTES = int(_text("NEWS_BLACKOUT_MINUTES", "30"))

DB_PATH = ROOT / "data" / "assistant.db"
LOG_PATH = ROOT / "logs" / "bot.log"


def validate():
    """Reject unsafe or unsupported configuration values."""
    errors = []

    if DATA_SOURCE not in ("mt5", "twelvedata"):
        errors.append("DATA_SOURCE must be 'mt5' or 'twelvedata'.")

    if DATA_SOURCE == "twelvedata" and not TWELVE_DATA_API_KEY:
        errors.append("TWELVE_DATA_API_KEY is required for twelvedata.")

    if not PAIRS:
        errors.append("PAIRS cannot be empty.")

    if not MODES or any(mode not in ("scalp", "swing") for mode in MODES):
        errors.append("MODES must contain only 'scalp' and/or 'swing'.")

    if not math.isfinite(RISK_PERCENT) or not 0 < RISK_PERCENT <= 2:
        errors.append("RISK_PERCENT must be greater than 0 and at most 2.")

    if MAX_OPEN_TRADES < 1:
        errors.append("MAX_OPEN_TRADES must be at least 1.")

    if MAX_TRADES_PER_DAY < 1:
        errors.append("MAX_TRADES_PER_DAY must be at least 1.")

    if not math.isfinite(MAX_DAILY_LOSS_PERCENT) or not 0 < MAX_DAILY_LOSS_PERCENT <= 100:
        errors.append("MAX_DAILY_LOSS_PERCENT must be greater than 0 and at most 100.")

    if not math.isfinite(MAX_SPREAD_FRACTION_OF_STOP) or MAX_SPREAD_FRACTION_OF_STOP <= 0:
        errors.append("MAX_SPREAD_FRACTION_OF_STOP must be greater than 0.")

    if NEWS_BLACKOUT_MINUTES < 0:
        errors.append("NEWS_BLACKOUT_MINUTES cannot be negative.")

    if SCAN_MINUTES < 1:
        errors.append("SCAN_MINUTES must be at least 1.")

    if not 0 <= DAILY_REPORT_HOUR_UTC <= 23:
        errors.append("DAILY_REPORT_HOUR_UTC must be between 0 and 23.")

    if errors:
        raise ValueError("Invalid configuration:\n- " + "\n- ".join(errors))
