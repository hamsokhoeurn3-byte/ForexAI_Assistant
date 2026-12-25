"""Backtest the live rules. Usage: python -m tools.backtest EUR/USD scalp"""
import sys

from analysis.strategy import MODES, evaluate
from analysis.quality import score_signal
from market.providers import get_candles


def typical_spread(pair):
    return 0.30 if pair.startswith("XAU") else 0.015 if pair.endswith("JPY") else 0.00015


def simulate(table, mode, spread, quality_threshold=None):
    """Enter at the next candle's open. Results are in R (1R = amount risked)."""
    rows = table.to_dict("records")
    results, position = [], None
    for previous, row in zip(rows, rows[1:]):
        if position is None and previous["trigger"]:
            sign, risk = previous["side"], mode.stop_atr * previous["atr"]
            if quality_threshold is not None:
                direction = "BUY" if sign == 1 else "SELL"
                sample = {
                    "direction": direction,
                    "trend": "up" if previous["trend"] == 1 else "down" if previous["trend"] == -1 else "mixed",
                    "trend_tf": mode.trend_tf,
                    "rsi": previous["rsi"], "macd": previous["macd"],
                    "macd_signal": previous["macd_signal"], "close": previous["close"],
                    "atr": previous["atr"], "support": previous["support"],
                    "resistance": previous["resistance"],
                }
                quality = score_signal(sample, spread_ratio=spread / risk, news_state="clear")
                if quality["score"] < quality_threshold:
                    continue
            entry = row["open"]
            position = (sign, entry, risk, entry - sign * risk, entry + sign * risk * mode.reward_risk)
        if position:
            sign, entry, risk, stop, target = position
            hit_stop = row["low"] <= stop if sign == 1 else row["high"] >= stop
            hit_target = row["high"] >= target if sign == 1 else row["low"] <= target
            if hit_stop or hit_target:  # both in one candle counts as a loss
                gross = -1.0 if hit_stop else mode.reward_risk
                results.append(gross - spread / risk)
                position = None
    return results


def summary(results):
    if not results:
        return "No trades in this period."
    equity = peak = drawdown = 0.0
    for r in results:
        equity += r
        peak = max(peak, equity)
        drawdown = max(drawdown, peak - equity)
    wins = sum(r > 0 for r in results)
    return (f"Trades: {len(results)}\nWin rate: {wins / len(results):.0%}\n"
            f"Total: {sum(results):+.1f}R\nAverage: {sum(results) / len(results):+.2f}R per trade\n"
            f"Worst drawdown: {drawdown:.1f}R")


def backtest_report(pair, mode_name):
    mode = MODES[mode_name]
    table = evaluate(get_candles(pair, mode.entry_tf, 5000), get_candles(pair, mode.trend_tf, 5000), mode)
    spread = typical_spread(pair)
    return (f"Backtest {pair} {mode_name}: {table['time'].iloc[0]} to {table['time'].iloc[-1]}\n"
            f"{summary(simulate(table, mode, spread))}\n"
            f"Assumes spread {spread}; no commission, swap or slippage. Past results do not predict future ones.")


def quality_backtest_report(pair, mode_name, threshold=None):
    """Compare baseline and score-filtered results in chronological windows."""
    import config

    mode = MODES[mode_name]
    threshold = threshold if threshold is not None else config.MIN_SIGNAL_QUALITY_SCORE
    table = evaluate(get_candles(pair, mode.entry_tf, 5000), get_candles(pair, mode.trend_tf, 5000), mode)
    spread = typical_spread(pair)
    baseline = simulate(table, mode, spread)
    filtered = simulate(table, mode, spread, quality_threshold=threshold)
    lines = [
        f"Quality filter comparison {pair} {mode_name}: {table['time'].iloc[0]} to {table['time'].iloc[-1]}",
        f"Baseline: {summary(baseline)}",
        f"Score >= {threshold}: {summary(filtered)}",
        "Walk-forward windows (fixed score threshold; no parameter fitting):",
    ]
    size = max(1, len(table) // 3)
    for index in range(3):
        window = table.iloc[index * size: len(table) if index == 2 else (index + 1) * size]
        if len(window) < 2:
            continue
        plain = simulate(window, mode, spread)
        scored = simulate(window, mode, spread, quality_threshold=threshold)
        lines.append(
            f"Window {index + 1}: baseline {len(plain)} trades, {sum(plain):+.1f}R; "
            f"filtered {len(scored)} trades, {sum(scored):+.1f}R"
        )
    lines.append(
        f"Assumptions: typical spread {spread}, no commission/swap/slippage, and no high-impact news. "
        "Exploratory comparison only; it does not establish profitability or a winning probability."
    )
    return "\n".join(lines)


if __name__ == "__main__":
    print(backtest_report(sys.argv[1].upper() if len(sys.argv) > 1 else "EUR/USD",
                          sys.argv[2].lower() if len(sys.argv) > 2 else "scalp"))
