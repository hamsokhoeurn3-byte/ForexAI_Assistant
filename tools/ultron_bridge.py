"""JSON CLI bridge so Ultron desktop can query ForexAI_Assistant, MT5, and Telegram."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
from ai import gemini
from analysis.quality import score_signal
from analysis.strategy import MODES, build_manual_signal, build_signal
from research import news
from storage import db
from telegram_bot.formatting import signal_text
from trading import broker


def normalize_pair(raw: str | None) -> str:
    text = (raw or "").strip().upper()
    if not text:
        return config.PAIRS[0]
    if "GOLD" in text and "XAU/USD" in config.PAIRS:
        return "XAU/USD"
    compact = text.replace("/", "").replace("-", "").replace(" ", "")
    for pair in config.PAIRS:
        if pair == text or pair.replace("/", "") == compact:
            return pair
    raise ValueError(f"Pair must be one of: {', '.join(config.PAIRS)}")


def normalize_mode(raw: str | None) -> str:
    mode = (raw or config.MODES[0]).strip().lower()
    if mode not in MODES:
        raise ValueError(f"Mode must be one of: {', '.join(MODES)}")
    return mode


def _build_trade_signal(pair: str, mode: str, direction: str | None):
    if direction and direction.strip():
        side = direction.strip().upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("Direction must be BUY or SELL.")
        return build_manual_signal(pair, side, mode)
    sig = build_signal(pair, mode)
    if sig["direction"] == "WAIT":
        raise broker.Rejected(
            f"Strategy is WAIT on {pair} {mode}. Specify direction BUY or SELL to prepare a manual demo order."
        )
    return sig


def cmd_status(_args) -> dict:
    readiness = broker.readiness_report()
    return {
        "ok": True,
        "data_source": config.DATA_SOURCE,
        "allow_demo_trading": config.ALLOW_DEMO_TRADING,
        "pairs": config.PAIRS,
        "modes": config.MODES,
        "signals_today": db.signals_today(),
        "readiness": readiness,
    }


def cmd_analyze(args) -> dict:
    pair = normalize_pair(args.pair)
    signals = [build_signal(pair, mode) for mode in config.MODES]
    out_signals = []
    for sig in signals:
        item = {
            "mode": sig["mode"],
            "direction": sig["direction"],
            "trigger": sig["trigger"],
            "candle_time": sig["candle_time"],
            "trend": sig["trend"],
            "close": sig["close"],
            "rsi": round(sig["rsi"], 2),
            "atr": sig["atr"],
            "support": sig["support"],
            "resistance": sig["resistance"],
            "text": signal_text(sig),
        }
        if config.DATA_SOURCE == "mt5":
            try:
                cond = broker.signal_market_conditions(sig)
                q = score_signal(
                    sig,
                    spread_ratio=cond["spread_ratio"],
                    news_state=cond["news_state"],
                    max_spread_ratio=config.MAX_SPREAD_FRACTION_OF_STOP,
                )
                item["conditions"] = cond
                item["quality_score"] = q["score"]
            except Exception as exc:
                item["conditions_error"] = str(exc)
        out_signals.append(item)

    events = []
    try:
        events = [
            {"time": f"{e['time']:%Y-%m-%d %H:%M} UTC", "currency": e["currency"], "title": e["title"]}
            for e in news.events_for(pair, hours_ahead=24)[:5]
        ]
    except news.NewsError as exc:
        events = [{"error": str(exc)}]

    headlines = []
    try:
        headlines = [{"title": h["title"], "date": h.get("date", "")} for h in news.headlines(pair)[:4]]
    except news.NewsError as exc:
        headlines = [{"error": str(exc)}]

    return {
        "ok": True,
        "pair": pair,
        "signals": out_signals,
        "events_24h": events,
        "headlines": headlines,
        "commentary": gemini.commentary(signals) if args.with_ai else "",
    }


def cmd_account(_args) -> dict:
    report, positions = broker.account_snapshot()
    return {"ok": True, "report": report, "positions": positions}


def cmd_preview(args) -> dict:
    pair = normalize_pair(args.pair)
    mode = normalize_mode(args.mode)
    signal = _build_trade_signal(pair, mode, args.direction)
    guard = broker.daily_protection_cycle()
    if guard["locked"]:
        raise broker.Rejected("Daily protection is locked. Trading is disabled for today.")
    preview = broker.preview_order(signal)
    cond = broker.signal_market_conditions(signal)
    return {
        "ok": True,
        "pair": pair,
        "mode": mode,
        "direction": signal["direction"],
        "manual": bool(signal.get("manual")),
        "signal_text": signal_text(signal),
        "preview": preview,
        "conditions": {
            "spread_ok": cond["spread_ok"],
            "spread_points": cond["spread_points"],
            "trade_allowed": cond["trade_allowed"],
            "broker_hours_ok": cond["broker_hours_ok"],
            "broker_hours_reason": cond["broker_hours_reason"],
            "news_state": cond["news_state"],
            "news_title": cond["news_title"],
            "session_ok": cond["session_ok"],
            "session_reason": cond["session_reason"],
        },
    }


def cmd_place(args) -> dict:
    pair = normalize_pair(args.pair)
    mode = normalize_mode(args.mode)
    signal = _build_trade_signal(pair, mode, args.direction)
    result = broker.place_order(signal)
    return {"ok": True, "pair": pair, "mode": mode, "direction": signal["direction"], "result": result}


def cmd_close(args) -> dict:
    if args.all:
        return {"ok": True, "result": broker.close_all()}
    if not args.ticket:
        raise ValueError("Provide --ticket or --all.")
    return {"ok": True, "result": broker.close_ticket(int(args.ticket))}


def cmd_breakeven(args) -> dict:
    if not args.ticket:
        raise ValueError("Provide --ticket.")
    return {"ok": True, "result": broker.move_to_breakeven(int(args.ticket))}


def cmd_telegram(args) -> dict:
    text = (args.text or "").strip()
    if not text:
        raise ValueError("Message text cannot be empty.")
    if not config.TELEGRAM_BOT_TOKEN or not config.TELEGRAM_USER_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_USER_ID must be set in .env.")
    resp = requests.post(
        f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
        json={"chat_id": config.TELEGRAM_USER_ID, "text": text[:4000], "disable_web_page_preview": True},
        timeout=15,
    )
    data = resp.json()
    if not resp.ok or not data.get("ok"):
        raise RuntimeError(data.get("description") or f"Telegram API HTTP {resp.status_code}")
    return {"ok": True, "chat_id": config.TELEGRAM_USER_ID, "sent": True}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Ultron <-> ForexAI_Assistant bridge")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("status")

    p_an = sub.add_parser("analyze")
    p_an.add_argument("--pair", default="")
    p_an.add_argument("--with-ai", action="store_true")

    sub.add_parser("account")

    for name in ("preview", "place"):
        p_tr = sub.add_parser(name)
        p_tr.add_argument("--pair", default="")
        p_tr.add_argument("--mode", default="")
        p_tr.add_argument("--direction", default="")

    p_cl = sub.add_parser("close")
    p_cl.add_argument("--ticket", type=int, default=0)
    p_cl.add_argument("--all", action="store_true")

    p_be = sub.add_parser("breakeven")
    p_be.add_argument("--ticket", type=int, required=True)

    p_tg = sub.add_parser("telegram")
    p_tg.add_argument("--text", required=True)

    args = parser.parse_args(argv)
    try:
        config.validate()
        db.init()
        handlers = {
            "status": cmd_status,
            "analyze": cmd_analyze,
            "account": cmd_account,
            "preview": cmd_preview,
            "place": cmd_place,
            "close": cmd_close,
            "breakeven": cmd_breakeven,
            "telegram": cmd_telegram,
        }
        payload = handlers[args.command](args)
    except Exception as exc:
        payload = {"ok": False, "error": str(exc)}
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
