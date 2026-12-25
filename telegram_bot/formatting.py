def price(value):
    return f"{value:.5f}" if abs(value) < 20 else f"{value:.3f}" if abs(value) < 1000 else f"{value:.2f}"


def signal_text(s):
    icon = {"BUY": "🟢", "SELL": "🔴", "WAIT": "⚪"}[s["direction"]]
    lines = [f"{icon} {s['pair']} | {s['mode'].upper()} | {s['direction']}",
             f"Candle: {s['candle_time']} ({s['entry_tf']}), trend {s['trend_tf']}: {s['trend']}",
             f"Close {price(s['close'])} | RSI {s['rsi']:.1f} | ATR {price(s['atr'])}",
             f"Support {price(s['support'])} | Resistance {price(s['resistance'])}"]
    if s["direction"] != "WAIT":
        lines += [f"Entry ≈ {price(s['close'])}", f"Stop loss {price(s['stop_loss'])}",
                  f"Take profit {price(s['take_profit'])} (1:{s['reward_risk']})"]
    lines.append("Research only, not financial advice.")
    return "\n".join(lines)


def group_signal_text(signal, quality, conditions, expiry_text):
    """Format a factual group approval card from a live signal and diagnostics."""
    parts = [f"JARVIS — NEW TRADING SIGNAL", "",
             f"{signal['pair']} | {signal['mode'].upper()} | {signal['direction']}",
             f"Signal quality: {quality['score']}/100 (filter score, not win probability)",
             f"Timeframes: {signal['entry_tf']} entry + {signal['trend_tf']} trend ({signal['trend']})",
             f"Entry preview ≈ {price(conditions['current_price'])} (rechecked at approval)",
             f"Stop loss: {price(signal['stop_loss'])}",
             f"Take profit: {price(signal['take_profit'])}",
             f"Risk/reward: 1:{signal['reward_risk']}",
             "Score parts: " + ", ".join(
                 f"{name.title()} {points}/{ {'trend':25,'momentum':20,'structure':15,'volatility':15,'spread':15,'news':10}[name]}"
                 for name, points in quality["components"].items()
             ),
             (f"Global news adjustment: -{conditions['global_news_penalty']} points"
              if conditions.get("global_news_penalty") else "Global news adjustment: none"),
             f"RSI: {signal['rsi']:.1f} | ATR: {price(signal['atr'])}",
             f"Support: {price(signal['support'])} | Resistance: {price(signal['resistance'])}",
             f"Spread: {conditions['spread_points']} points — "
             f"{'acceptable' if conditions['spread_ok'] else 'outside limit'}",
             f"News risk: {conditions['news_state'].upper()}"
             + (f" — {conditions['news_title']}" if conditions.get("news_title") else ""),
             "", "Reasons:"]
    parts.extend(f"• {reason}" for reason in quality["reasons"] or ["No positive checks."])
    if quality["warnings"]:
        parts.extend(["", "Warnings:"])
        parts.extend(f"• {warning}" for warning in quality["warnings"])
    parts.extend(["", f"Approval expires: {expiry_text}",
                  "Only the configured owner can approve. Demo execution only."])
    return "\n".join(parts)


def chunks(text, size=4000):
    for start in range(0, len(text), size):
        yield text[start:start + size]
