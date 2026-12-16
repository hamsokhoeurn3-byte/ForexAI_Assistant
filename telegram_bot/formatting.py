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


def chunks(text, size=4000):
    for start in range(0, len(text), size):
        yield text[start:start + size]
