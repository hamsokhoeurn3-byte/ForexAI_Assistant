"""Tests each service and says what is wrong. Run: python -m tools.check_setup"""
import requests

import config
from ai import gemini
from market.providers import get_candles
from research import news


def check(name, action):
    try:
        print(f"[ OK ] {name}: {action()}")
    except Exception as exc:
        # never print the exception from the Telegram call: it contains the token
        detail = "request failed" if name == "Telegram" else exc
        print(f"[FAIL] {name}: {detail}")


def telegram():
    data = requests.get(f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/getMe", timeout=20).json()
    if not data.get("ok"):
        raise RuntimeError
    return "@" + data["result"]["username"]


def ai():
    answer = gemini.ask("Reply with the single word OK.")
    if answer.startswith("("):
        raise RuntimeError(answer)
    return config.GEMINI_MODEL


def main():
    check("Telegram", telegram)
    print(f"[{' OK ' if config.TELEGRAM_USER_ID else 'TODO'}] TELEGRAM_USER_ID")
    check("Gemini", ai)
    check(f"Prices ({config.DATA_SOURCE})",
          lambda: ", ".join(f"{p} {get_candles(p, '5min', 10)['close'].iloc[-1]}" for p in config.PAIRS))
    check("Google News", lambda: f"{len(news.headlines('EUR/USD'))} headlines")
    check("Economic calendar", lambda: f"{len(news.calendar())} high-impact events this week")


if __name__ == "__main__":
    main()
