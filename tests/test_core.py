from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from analysis.indicators import add_indicators
from analysis.strategy import MODES, evaluate
from market.providers import closed_only, parse_twelvedata
from research import news
from telegram_bot.bot import market_open
from tools.backtest import simulate
from trading.broker import lot_size
from trading.paper import check_exit


def candles(n, minutes, drift=0.0001, seed=1):
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(drift, 0.0004, n))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"time": pd.date_range("2026-01-05", periods=n, freq=f"{minutes}min"),
                         "open": open_, "high": np.maximum(open_, close) + 0.0003,
                         "low": np.minimum(open_, close) - 0.0003, "close": close})


def test_rsi_extremes():
    up = candles(100, 5)
    up["close"] = np.arange(100) * 0.001 + 1
    assert add_indicators(up)["rsi"].iloc[-1] == 100
    flat = up.assign(close=1.0)
    assert add_indicators(flat)["rsi"].iloc[-1] == 50


def test_no_lookahead():
    """Adding future candles must not change past signals."""
    mode = MODES["scalp"]
    entry, trend = candles(900, 5), candles(300, 15, 0.0003, seed=2)
    full = evaluate(entry, trend, mode)
    cut = 600
    end = entry["time"].iloc[cut - 1] + pd.Timedelta(minutes=5)
    early = evaluate(entry.iloc[:cut], trend[trend["time"] + pd.Timedelta(minutes=15) <= end], mode)
    pd.testing.assert_series_equal(full["side"].iloc[:cut], early["side"])
    assert full["side"].abs().sum() > 0


def test_backtest_counts_stop_first():
    table = pd.DataFrame([
        {"open": 1.0, "high": 1.0, "low": 1.0, "trigger": True, "side": 1, "atr": 0.01},
        {"open": 1.0, "high": 1.1, "low": 0.9, "trigger": False, "side": 0, "atr": 0.01}])
    assert simulate(table, MODES["scalp"], 0.0) == [-1.0]


def test_lot_size():
    assert lot_size(10000, 0.5, 200, 0.01, 50, 0.01) == 0.25
    assert lot_size(100, 0.5, 200, 0.01, 50, 0.01) == 0.0  # never round up


def test_forming_candle_dropped():
    df = parse_twelvedata([{"datetime": "2026-01-05 10:05:00", "open": "1", "high": "1", "low": "1", "close": "1"},
                           {"datetime": "2026-01-05 10:00:00", "open": "1", "high": "1", "low": "1", "close": "1"}])
    assert len(closed_only(df, "5min", pd.Timestamp("2026-01-05 10:07"))) == 1


def test_news_blackout():
    now = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
    events = [{"title": "CPI", "currency": "USD", "time": now + timedelta(minutes=10)}]
    assert news.blackout("XAU/USD", 30, events, now)
    assert not news.blackout("EUR/GBP", 30, events, now)


def test_paper_exit_and_market_hours():
    position = {"direction": "SELL", "stop_loss": 1.2, "take_profit": 1.0}
    assert check_exit(position, candles(5, 5).assign(high=1.15, low=0.99)) == 1.0
    assert not market_open(datetime(2026, 1, 10, 12, tzinfo=timezone.utc))
    assert market_open(datetime(2026, 1, 6, 12, tzinfo=timezone.utc))
