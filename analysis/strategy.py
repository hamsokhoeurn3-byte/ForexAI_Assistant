"""Rule-based strategy. Live signals and the backtest use this same code."""
from dataclasses import dataclass

import pandas as pd

from analysis.indicators import add_indicators
from market.providers import MINUTES, get_candles


@dataclass(frozen=True)
class Mode:
    name: str
    entry_tf: str
    trend_tf: str
    stop_atr: float
    reward_risk: float


MODES = {
    "scalp": Mode("scalp", "5min", "15min", stop_atr=1.5, reward_risk=1.5),
    "swing": Mode("swing", "4h", "1day", stop_atr=2.0, reward_risk=2.0),
}


def evaluate(entry_df, trend_df, mode):
    """Add 'side' (1 buy, -1 sell, 0 wait) and 'trigger' (side just appeared)."""
    entry = add_indicators(entry_df)
    trend = add_indicators(trend_df)
    trend["trend"] = 0
    trend.loc[(trend["close"] > trend["ema50"]) & (trend["ema20"] > trend["ema50"]), "trend"] = 1
    trend.loc[(trend["close"] < trend["ema50"]) & (trend["ema20"] < trend["ema50"]), "trend"] = -1
    trend.iloc[:50, trend.columns.get_loc("trend")] = 0  # warm-up

    # A higher-timeframe candle may only be used after it has closed.
    entry["closed_at"] = entry["time"] + pd.Timedelta(minutes=MINUTES[mode.entry_tf])
    trend["closed_at"] = trend["time"] + pd.Timedelta(minutes=MINUTES[mode.trend_tf])
    out = pd.merge_asof(entry, trend[["closed_at", "trend"]], on="closed_at", direction="backward")
    out["trend"] = out["trend"].fillna(0).astype(int)

    buy = ((out["trend"] == 1) & (out["close"] > out["ema20"]) & (out["ema20"] > out["ema50"])
           & (out["macd"] > out["macd_signal"]) & out["rsi"].between(50, 70))
    sell = ((out["trend"] == -1) & (out["close"] < out["ema20"]) & (out["ema20"] < out["ema50"])
            & (out["macd"] < out["macd_signal"]) & out["rsi"].between(30, 50))
    out["side"] = 0
    out.loc[buy, "side"] = 1
    out.loc[sell, "side"] = -1
    out.iloc[:50, out.columns.get_loc("side")] = 0
    out["trigger"] = (out["side"] != 0) & (out["side"] != out["side"].shift(1))
    return out


def _apply_targets(signal, direction, reward_risk):
    if direction != "WAIT":
        sign = 1 if direction == "BUY" else -1
        signal["stop_loss"] = signal["close"] - sign * signal["stop_distance"]
        signal["take_profit"] = signal["close"] + sign * signal["stop_distance"] * reward_risk
    return signal


def build_signal(pair, mode_name):
    mode = MODES[mode_name]
    table = evaluate(get_candles(pair, mode.entry_tf), get_candles(pair, mode.trend_tf), mode)
    if len(table) < 60:
        raise ValueError(f"Not enough candles for {pair} {mode_name}.")
    row = table.iloc[-1]
    direction = {1: "BUY", -1: "SELL", 0: "WAIT"}[int(row["side"])]
    signal = {
        "pair": pair, "mode": mode_name, "direction": direction, "trigger": bool(row["trigger"]),
        "candle_time": str(row["time"]), "entry_tf": mode.entry_tf, "trend_tf": mode.trend_tf,
        "trend": {1: "up", -1: "down", 0: "mixed"}[int(row["trend"])],
        "reward_risk": mode.reward_risk,
    }
    for key in ("close", "rsi", "macd", "macd_signal", "ema20", "ema50", "ema200", "atr",
                "bb_upper", "bb_lower", "support", "resistance"):
        signal[key] = float(row[key])
    signal["stop_distance"] = mode.stop_atr * signal["atr"]
    return _apply_targets(signal, direction, mode.reward_risk)


def build_manual_signal(pair, direction, mode_name="scalp"):
    """Build a manual BUY/SELL setup using live ATR stop distance and targets."""
    side = (direction or "").strip().upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("Direction must be BUY or SELL.")
    signal = build_signal(pair, mode_name)
    signal["direction"] = side
    signal["trigger"] = False
    signal["manual"] = True
    return _apply_targets(signal, side, MODES[mode_name].reward_risk)
