
"""Settings loaded from .env (next to this file)."""
import os
import math
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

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
TELEGRAM_GROUP_CHAT_ID = int(_text("TELEGRAM_GROUP_CHAT_ID", "0"))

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
GROUP_SIGNAL_NOTIFICATIONS = _bool("GROUP_SIGNAL_NOTIFICATIONS", False)
SIGNAL_QUALITY_ENABLED = _bool("SIGNAL_QUALITY_ENABLED", True)
MIN_SIGNAL_QUALITY_SCORE = int(_text("MIN_SIGNAL_QUALITY_SCORE", "70"))
SIGNAL_EXPIRY_MINUTES = int(_text("SIGNAL_EXPIRY_MINUTES", "15"))

ALLOW_DEMO_TRADING = _bool("ALLOW_DEMO_TRADING")
RISK_PERCENT = float(_text("RISK_PERCENT", "0.25"))
SIZING_EQUITY_CAP = float(_text("SIZING_EQUITY_CAP", "100"))
MAX_OPEN_TRADES = int(_text("MAX_OPEN_TRADES", "1"))
MAX_TRADES_PER_DAY = int(_text("MAX_TRADES_PER_DAY", "2"))
MAX_DAILY_LOSS_PERCENT = float(_text("MAX_DAILY_LOSS_PERCENT", "1"))
DAILY_PROFIT_TARGET_PERCENT = float(_text("DAILY_PROFIT_TARGET_PERCENT", "0.5"))
DAILY_PROFIT_LOCK_ENABLED = _bool("DAILY_PROFIT_LOCK_ENABLED", True)
TRADING_TIMEZONE = _text("TRADING_TIMEZONE", "Asia/Phnom_Penh")
MAX_SPREAD_FRACTION_OF_STOP = float(_text("MAX_SPREAD_FRACTION_OF_STOP", "0.15"))
NEWS_BLACKOUT_MINUTES = int(_text("NEWS_BLACKOUT_MINUTES", "30"))
NEWS_POST_EVENT_BLACKOUT_MINUTES = int(_text("NEWS_POST_EVENT_BLACKOUT_MINUTES", "15"))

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

    if not 0 <= MIN_SIGNAL_QUALITY_SCORE <= 100:
        errors.append("MIN_SIGNAL_QUALITY_SCORE must be between 0 and 100.")

    if SIGNAL_EXPIRY_MINUTES < 1:
        errors.append("SIGNAL_EXPIRY_MINUTES must be at least 1.")

    if GROUP_SIGNAL_NOTIFICATIONS and not TELEGRAM_GROUP_CHAT_ID:
        errors.append("TELEGRAM_GROUP_CHAT_ID is required when group signal notifications are enabled.")

    if GROUP_SIGNAL_NOTIFICATIONS and not TELEGRAM_USER_ID:
        errors.append("TELEGRAM_USER_ID is required for group signal approvals.")

    if GROUP_SIGNAL_NOTIFICATIONS and not SIGNAL_QUALITY_ENABLED:
        errors.append("SIGNAL_QUALITY_ENABLED must be true for group signal approvals.")

    if not math.isfinite(RISK_PERCENT) or not 0 < RISK_PERCENT <= 2:
        errors.append("RISK_PERCENT must be greater than 0 and at most 2.")

    if not math.isfinite(SIZING_EQUITY_CAP) or SIZING_EQUITY_CAP <= 0:
        errors.append("SIZING_EQUITY_CAP must be greater than 0 (in account currency).")

    if MAX_OPEN_TRADES < 1:
        errors.append("MAX_OPEN_TRADES must be at least 1.")

    if MAX_TRADES_PER_DAY < 1:
        errors.append("MAX_TRADES_PER_DAY must be at least 1.")

    if not math.isfinite(MAX_DAILY_LOSS_PERCENT) or not 0 < MAX_DAILY_LOSS_PERCENT <= 100:
        errors.append("MAX_DAILY_LOSS_PERCENT must be greater than 0 and at most 100.")

    if not math.isfinite(DAILY_PROFIT_TARGET_PERCENT) or not 0 < DAILY_PROFIT_TARGET_PERCENT <= 100:
        errors.append("DAILY_PROFIT_TARGET_PERCENT must be greater than 0 and at most 100.")

    try:
        ZoneInfo(TRADING_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        errors.append("TRADING_TIMEZONE must be a valid IANA timezone name, such as Asia/Phnom_Penh.")

    if not math.isfinite(MAX_SPREAD_FRACTION_OF_STOP) or MAX_SPREAD_FRACTION_OF_STOP <= 0:
        errors.append("MAX_SPREAD_FRACTION_OF_STOP must be greater than 0.")

    if NEWS_BLACKOUT_MINUTES < 0:
        errors.append("NEWS_BLACKOUT_MINUTES cannot be negative.")

    if NEWS_POST_EVENT_BLACKOUT_MINUTES < 0:
        errors.append("NEWS_POST_EVENT_BLACKOUT_MINUTES cannot be negative.")

    if SCAN_MINUTES < 1:
        errors.append("SCAN_MINUTES must be at least 1.")

    if not 0 <= DAILY_REPORT_HOUR_UTC <= 23:
        errors.append("DAILY_REPORT_HOUR_UTC must be between 0 and 23.")

    if errors:
        raise ValueError("Invalid configuration:\n- " + "\n- ".join(errors))
