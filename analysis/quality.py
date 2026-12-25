"""Deterministic signal-quality scoring. Scores are filters, not win probabilities."""
import math

import config

WEIGHTS = {
    "trend": 25,
    "momentum": 20,
    "structure": 15,
    "volatility": 15,
    "spread": 15,
    "news": 10,
}


def score_signal(signal, spread_ratio=None, news_state="unknown", max_spread_ratio=None):
    """Return total score, component points, reasons, warnings and hard-check status.

    Momentum is deliberately one capped category: RSI and MACD jointly contribute
    at most 20 points, avoiding a full separate weight for correlated indicators.
    """
    direction = signal.get("direction")
    if direction not in ("BUY", "SELL"):
        return {"score": 0, "components": {name: 0 for name in WEIGHTS},
                "reasons": [], "warnings": ["No actionable direction."], "checks_passed": False}

    reasons, warnings = [], []
    components = {name: 0 for name in WEIGHTS}
    expected_trend = "up" if direction == "BUY" else "down"
    if signal.get("trend") == expected_trend:
        components["trend"] = WEIGHTS["trend"]
        reasons.append(f"{signal.get('trend_tf', 'Higher timeframe')} trend aligns with {direction}.")
    else:
        warnings.append("Higher-timeframe trend does not align with the trade direction.")

    rsi = signal.get("rsi")
    rsi_aligned = isinstance(rsi, (int, float)) and (
        50 <= rsi <= 70 if direction == "BUY" else 30 <= rsi <= 50
    )
    macd = signal.get("macd")
    macd_signal = signal.get("macd_signal")
    macd_aligned = isinstance(macd, (int, float)) and isinstance(macd_signal, (int, float)) and (
        macd > macd_signal if direction == "BUY" else macd < macd_signal
    )
    if rsi_aligned and macd_aligned:
        components["momentum"] = 20
        reasons.append("RSI and MACD momentum align.")
    elif rsi_aligned or macd_aligned:
        components["momentum"] = 10
        warnings.append("Momentum indicators are only partly aligned.")
    else:
        warnings.append("Momentum indicators do not confirm the direction.")

    close, atr = signal.get("close"), signal.get("atr")
    level = signal.get("support") if direction == "BUY" else signal.get("resistance")
    if all(isinstance(v, (int, float)) and math.isfinite(v) for v in (close, atr, level)) and atr > 0:
        level_distance = (close - level) if direction == "BUY" else (level - close)
        if 0 <= level_distance <= atr:
            components["structure"] = 15
            reasons.append("Price is within one ATR of the relevant support/resistance level.")
        elif 0 <= level_distance <= 2 * atr:
            components["structure"] = 8
            reasons.append("Price is within two ATR of the relevant support/resistance level.")
        else:
            warnings.append("Price is extended from the relevant support/resistance level.")

        atr_ratio = atr / abs(close) if close else 0
        if 0.0001 <= atr_ratio <= 0.02:
            components["volatility"] = 15
            reasons.append("ATR is within the configured broad suitability band.")
        elif 0.00005 <= atr_ratio <= 0.04:
            components["volatility"] = 8
            warnings.append("ATR is near the edge of the broad suitability band.")
        else:
            warnings.append("ATR is outside the broad suitability band.")

    if spread_ratio is None or not math.isfinite(spread_ratio):
        warnings.append("Spread is unavailable; approval is blocked.")
    elif spread_ratio <= 0.05:
        components["spread"] = 15
        reasons.append("Spread is small relative to the stop distance.")
    elif spread_ratio <= 0.10:
        components["spread"] = 12
        reasons.append("Spread is within the configured limit.")
    elif spread_ratio <= 0.15:
        components["spread"] = 8
        warnings.append("Spread is close to the configured limit.")
    elif spread_ratio <= 0.25:
        components["spread"] = 4
        warnings.append("Spread exceeds the configured limit.")
    else:
        warnings.append("Spread is too wide.")

    if news_state == "clear":
        components["news"] = 10
        reasons.append("No high-impact event is near the configured blackout window.")
    elif news_state == "upcoming":
        components["news"] = 5
        warnings.append("A high-impact event is approaching.")
    elif news_state == "blocked":
        warnings.append("High-impact news blackout is active.")
    else:
        warnings.append("News status is unavailable; approval is blocked.")

    max_spread_ratio = config.MAX_SPREAD_FRACTION_OF_STOP if max_spread_ratio is None else max_spread_ratio
    checks_passed = (
        spread_ratio is not None and math.isfinite(spread_ratio) and spread_ratio <= max_spread_ratio
        and news_state in ("clear", "upcoming")
    )
    return {
        "score": sum(components.values()),
        "components": components,
        "reasons": reasons,
        "warnings": warnings,
        "checks_passed": checks_passed,
    }

