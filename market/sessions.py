"""Timezone-aware forex market sessions and conservative symbol-hours checks."""
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo

import config

SESSION_ZONES = {
    "Sydney": "Australia/Sydney",
    "Tokyo": "Asia/Tokyo",
    "London": "Europe/London",
    "New York": "America/New_York",
}
SESSION_HOURS = {
    "Sydney": (time(7), time(16)),
    "Tokyo": (time(9), time(18)),
    "London": (time(8), time(17)),
    "New York": (time(8), time(17)),
}
PREFERRED = {
    "EUR/USD": ("London", "New York"),
    "GBP/USD": ("London", "New York"),
    "USD/JPY": ("Tokyo", "London"),
    "XAU/USD": ("London", "New York"),
}


def _aware_utc(now=None):
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Session checks require a timezone-aware datetime.")
    return now.astimezone(timezone.utc)


def forex_market_open(now=None):
    """Approximate FX week using New York 17:00 close Friday/open Sunday."""
    ny = _aware_utc(now).astimezone(ZoneInfo(SESSION_ZONES["New York"]))
    if ny.weekday() == 5:
        return False
    if ny.weekday() == 4 and ny.time() >= time(17):
        return False
    if ny.weekday() == 6 and ny.time() < time(17):
        return False
    return True


def session_snapshot(pair, now=None):
    utc_now = _aware_utc(now)
    local_now = utc_now.astimezone(ZoneInfo(config.TRADING_TIMEZONE))
    active = []
    for name, zone_name in SESSION_ZONES.items():
        centre_time = utc_now.astimezone(ZoneInfo(zone_name)).time().replace(tzinfo=None)
        start, end = SESSION_HOURS[name]
        if start <= centre_time < end:
            active.append(name)
    if "London" in active and "New York" in active:
        active.append("London/New York overlap")
    preferred = PREFERRED.get(pair.upper(), ())
    open_now = forex_market_open(utc_now)
    preferred_active = [name for name in preferred if name in active]
    allowed = open_now and bool(preferred_active)
    if not open_now:
        reason = "FX market is closed for the weekend (New York 17:00 schedule)."
    elif not preferred:
        reason = f"No preferred monitoring session is configured for {pair}."
    elif not preferred_active:
        reason = "Outside this instrument's preferred monitoring sessions."
    else:
        reason = "Preferred session is active; broker hours and trade conditions still need checking."
    return {
        "pair": pair.upper(), "utc_now": utc_now, "local_now": local_now,
        "active_sessions": active, "preferred_sessions": list(preferred),
        "preferred_active": preferred_active, "market_open": open_now,
        "signals_allowed": allowed, "reason": reason,
    }


def broker_symbol_hours(mt5, symbol, now=None):
    """Check MT5 symbol session windows when the connected package exposes them.

    Python MT5 builds without symbol_info_session_trade cannot prove broker hours;
    those builds fail closed for order preview and rely on broker order_check.
    """
    method = getattr(mt5, "symbol_info_session_trade", None)
    if method is None:
        return {"verified": False, "open": False,
                "reason": "This MT5 Python package does not expose symbol_info_session_trade; broker hours are unverified."}
    utc_now = _aware_utc(now)
    tick = mt5.symbol_info_tick(symbol)
    stamp = getattr(tick, "time", None) if tick is not None else None
    if not isinstance(stamp, (int, float)) or stamp <= 0:
        return {"verified": False, "open": False, "reason": "No timestamped live quote to align broker session time."}
    delta = stamp - utc_now.timestamp()
    offset = round(delta / 3600) * 3600
    if abs(delta - offset) > 300:
        return {"verified": False, "open": False, "reason": "Broker-time offset cannot be aligned from a fresh MT5 quote."}
    broker_now = datetime.fromtimestamp(utc_now.timestamp() + offset, timezone.utc)
    broker_weekday = (broker_now.weekday() + 1) % 7  # MT5: Sunday=0
    seconds = broker_now.hour * 3600 + broker_now.minute * 60 + broker_now.second
    found = False
    for index in range(32):
        try:
            record = method(symbol, broker_weekday, index)
        except Exception as exc:
            return {"verified": False, "open": False, "reason": f"MT5 session lookup failed: {exc}"}
        if record is None:
            break
        start = getattr(record, "from_", None)
        if start is None:
            start = getattr(record, "from", None)
        end = getattr(record, "to", None)
        if start is None and isinstance(record, (tuple, list)) and len(record) >= 2:
            start, end = record[0], record[1]
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            return {"verified": False, "open": False, "reason": "MT5 returned an unsupported session format."}
        found = True
        if start == end:
            continue
        if (start < end and start <= seconds < end) or (start > end and (seconds >= start or seconds < end)):
            return {"verified": True, "open": True, "reason": "Inside an MT5 broker trading session."}
    if not found:
        return {"verified": False, "open": False, "reason": "MT5 returned no trading sessions for this symbol and weekday."}
    return {"verified": True, "open": False, "reason": "Outside MT5 broker trading hours for this symbol."}
