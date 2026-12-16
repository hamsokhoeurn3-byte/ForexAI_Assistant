"""Simulated trades. No money and no broker orders."""
import pandas as pd

from analysis.strategy import MODES
from market.providers import MINUTES, get_candles
from storage import db


def check_exit(position, candles):
    """Price at which stop or target was hit, else None. Stop wins if both are in one candle."""
    buy = position["direction"] == "BUY"
    for candle in candles.itertuples():
        if (candle.low <= position["stop_loss"]) if buy else (candle.high >= position["stop_loss"]):
            return position["stop_loss"]
        if (candle.high >= position["take_profit"]) if buy else (candle.low <= position["take_profit"]):
            return position["take_profit"]
    return None


def update_positions():
    """Close paper trades whose stop or target was reached. Returns messages."""
    messages = []
    for position in db.open_positions():
        interval = MODES[position["mode"]].entry_tf
        candles = get_candles(position["pair"], interval, 500)
        # skip the candle in which the trade was opened
        after = pd.Timestamp(position["candle_time"]) + pd.Timedelta(minutes=MINUTES[interval])
        price = check_exit(position, candles[candles["time"] > after])
        if price is not None:
            result = db.close_paper(position, price)
            messages.append(f"Paper #{position['id']} {position['pair']} closed at {price:.5f}: {result:+.2f}R")
    return messages
