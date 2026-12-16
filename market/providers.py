"""Price candles. Only CLOSED candles are returned, so signals do not repaint."""
import threading
import time

import pandas as pd
import requests

import config
from market import mt5_client

MINUTES = {"5min": 5, "15min": 15, "4h": 240, "1day": 1440}
_MT5_FRAMES = {"5min": "TIMEFRAME_M5", "15min": "TIMEFRAME_M15",
               "4h": "TIMEFRAME_H4", "1day": "TIMEFRAME_D1"}
_cache = {}
_calls = []
_rate_lock = threading.Lock()


class MarketDataError(RuntimeError):
    pass


def get_candles(pair, interval, count=400):
    if config.DATA_SOURCE == "mt5":
        return _from_mt5(pair, interval, count)
    if config.DATA_SOURCE == "twelvedata":
        return _from_twelvedata(pair, interval, count)
    raise MarketDataError("DATA_SOURCE must be 'mt5' or 'twelvedata'.")


def _from_mt5(pair, interval, count):
    mt5 = mt5_client.connect()
    symbol = mt5_client.broker_symbol(pair)
    with mt5_client.LOCK:
        if not mt5.symbol_select(symbol, True):
            raise MarketDataError(f"MT5 has no symbol {symbol}. Check MT5_SYMBOL_SUFFIX.")
        # start position 1 skips the candle that is still forming
        rates = mt5.copy_rates_from_pos(symbol, getattr(mt5, _MT5_FRAMES[interval]), 1, count)
    if rates is None or len(rates) == 0:
        raise MarketDataError(f"No MT5 candles for {symbol} {interval}: {mt5.last_error()}")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")  # broker server time
    return df[["time", "open", "high", "low", "close"]]


def _wait_for_quota():
    """Stay within 8 requests per minute (Twelve Data free plan)."""
    with _rate_lock:
        now = time.monotonic()
        _calls[:] = [t for t in _calls if now - t < 61]
        if len(_calls) >= 8:
            time.sleep(61 - (now - _calls[0]))
        _calls.append(time.monotonic())


def _from_twelvedata(pair, interval, count):
    if not config.TWELVE_DATA_API_KEY:
        raise MarketDataError("Add TWELVE_DATA_API_KEY to .env")
    key = (pair, interval, count)
    ttl = min(MINUTES[interval] * 60 / 2, 1800)
    if key in _cache and time.monotonic() - _cache[key][0] < ttl:
        return _cache[key][1]
    _wait_for_quota()
    try:
        response = requests.get(
            "https://api.twelvedata.com/time_series",
            params={"symbol": pair, "interval": interval, "outputsize": count,
                    "timezone": "UTC"},
            headers={"Authorization": f"apikey {config.TWELVE_DATA_API_KEY}"},
            timeout=25,
        )
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise MarketDataError(f"Twelve Data request failed: {type(exc).__name__}") from exc
    if "values" not in payload:
        raise MarketDataError(payload.get("message", "Twelve Data returned no candles."))
    df = closed_only(parse_twelvedata(payload["values"]), interval)
    _cache[key] = (time.monotonic(), df)
    return df


def parse_twelvedata(values):
    df = pd.DataFrame(values).rename(columns={"datetime": "time"})
    df["time"] = pd.to_datetime(df["time"])
    for column in ("open", "high", "low", "close"):
        df[column] = pd.to_numeric(df[column], errors="coerce")
    return df.dropna().sort_values("time")[["time", "open", "high", "low", "close"]].reset_index(drop=True)


def closed_only(df, interval, now=None):
    now = now or pd.Timestamp.now(tz="UTC").tz_localize(None)
    return df[df["time"] + pd.Timedelta(minutes=MINUTES[interval]) <= now].reset_index(drop=True)
