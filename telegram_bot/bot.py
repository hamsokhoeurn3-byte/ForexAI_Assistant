"""Telegram commands, scheduled scan and daily report."""
import asyncio
import datetime as dt
import logging
import secrets
import time

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
from ai import gemini
from analysis.strategy import MODES, build_signal
from research import news
from storage import db
from telegram_bot.formatting import chunks, price, signal_text
from tools.backtest import backtest_report
from trading import broker, paper

log = logging.getLogger(__name__)

HELP = """/signal EUR/USD [scalp|swing] - current signal
/analyze EUR/USD - both styles + Gemini comment
/news EUR/USD - events and headlines
/backtest EUR/USD scalp - test the rules on history
/paper EUR/USD swing - open a simulated trade
/positions - paper trades and results
/close ID - close a paper trade
/trade EUR/USD scalp - demo order (asks to confirm)
/autotrade on|off - automatic demo trading
/account - demo account and bot trades
/stop - turn auto trading off
/closeall - close all bot demo trades
/status - bot status
/persona jarvis|ultron - switch AI assistant style

You can also send a normal text message to ask Jarvis/Ultron about pairs, news, or your demo account."""

CHAT_COOLDOWN_SECONDS = 5


def is_owner(update):
    return bool(config.TELEGRAM_USER_ID and update.effective_user
                and update.effective_user.id == config.TELEGRAM_USER_ID
                and update.effective_chat.type == "private")


def owner_only(handler):
    async def wrapped(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_owner(update):
            await update.effective_message.reply_text("Not authorised.")
            return
        try:
            await handler(update, context)
        except broker.Rejected as exc:
            await reply(update, f"No order: {exc}")
        except Exception as exc:
            log.exception("Command failed")
            await reply(update, f"Error: {exc}")
    return wrapped


async def reply(update, text):
    for part in chunks(text):
        await update.effective_message.reply_text(part, disable_web_page_preview=True)


async def send(context, text):
    for part in chunks(text):
        await context.bot.send_message(config.TELEGRAM_USER_ID, part, disable_web_page_preview=True)


def parse(args, default_mode="scalp"):
    pair = args[0].upper().replace("-", "/") if args else config.PAIRS[0]
    if "/" not in pair and len(pair) == 6:
        pair = f"{pair[:3]}/{pair[3:]}"
    if pair not in config.PAIRS:
        raise ValueError(f"Pair must be one of: {', '.join(config.PAIRS)}")
    mode = args[1].lower() if len(args) > 1 else default_mode
    if mode not in MODES:
        raise ValueError("Style must be scalp or swing.")
    return pair, mode


async def start(update, context):
    if is_owner(update):
        await reply(update, "Forex AI Assistant is online.\n\n" + HELP)
    elif not config.TELEGRAM_USER_ID:
        await reply(update, f"Your Telegram user ID is {update.effective_user.id}\n"
                            "Put it in .env as TELEGRAM_USER_ID and restart the bot.")
    else:
        await reply(update, "This is a private bot.")


@owner_only
async def help_command(update, context):
    await reply(update, HELP)


@owner_only
async def signal_command(update, context):
    pair, mode = parse(context.args)
    result = await asyncio.to_thread(build_signal, pair, mode)
    await reply(update, signal_text(result))


@owner_only
async def analyze(update, context):
    pair, _ = parse(context.args[:1])
    await reply(update, f"Analyzing {pair} ...")
    signals = [await asyncio.to_thread(build_signal, pair, m) for m in config.MODES]
    comment = await asyncio.to_thread(gemini.commentary, signals)
    await reply(update, "\n\n".join(signal_text(s) for s in signals) + "\n\nGemini:\n" + comment)


@owner_only
async def news_command(update, context):
    pair, _ = parse(context.args[:1])
    await reply(update, await asyncio.to_thread(gemini.news_report, pair))


@owner_only
async def backtest_command(update, context):
    pair, mode = parse(context.args)
    await reply(update, "Running backtest ...")
    await reply(update, await asyncio.to_thread(backtest_report, pair, mode))


@owner_only
async def paper_command(update, context):
    pair, mode = parse(context.args)
    s = await asyncio.to_thread(build_signal, pair, mode)
    if s["direction"] == "WAIT":
        await reply(update, "No setup right now, so no paper trade.")
        return
    number = db.open_paper(s)
    await reply(update, f"Paper trade #{number} opened.\n\n{signal_text(s)}")


@owner_only
async def positions(update, context):
    for message in await asyncio.to_thread(paper.update_positions):
        await reply(update, message)
    lines = [f"#{p['id']} {p['pair']} {p['mode']} {p['direction']} entry {price(p['entry'])} "
             f"SL {price(p['stop_loss'])} TP {price(p['take_profit'])}" for p in db.open_positions()]
    count, wins, total = db.paper_stats()
    lines.append(f"Closed: {count}, wins: {wins}, total: {total:+.2f}R")
    await reply(update, "\n".join(lines))


@owner_only
async def close(update, context):
    number = int(context.args[0]) if context.args and context.args[0].isdigit() else None
    position = next((p for p in db.open_positions() if p["id"] == number), None)
    if not position:
        await reply(update, "Usage: /close ID (see /positions)")
        return
    from market.providers import get_candles
    candles = await asyncio.to_thread(get_candles, position["pair"], MODES[position["mode"]].entry_tf)
    result = db.close_paper(position, float(candles["close"].iloc[-1]))
    await reply(update, f"Paper trade #{number} closed: {result:+.2f}R")


@owner_only
async def trade(update, context):
    pair, mode = parse(context.args)
    signal = await asyncio.to_thread(build_signal, pair, mode)

    if signal["direction"] == "WAIT":
        await reply(update, "No setup right now, so nothing to trade.")
        return

    pending = context.user_data.setdefault("pending_trades", {})
    now = time.monotonic()
    for old_token, item in list(pending.items()):
        if now - item["created_at"] > 120:
            pending.pop(old_token, None)

    token = secrets.token_urlsafe(9)
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("Place demo order", callback_data=f"trade:confirm:{token}"),
        InlineKeyboardButton("Cancel", callback_data=f"trade:cancel:{token}"),
    ]])

    sent = await update.effective_message.reply_text(
        signal_text(signal), reply_markup=buttons
    )
    pending[token] = {
        "created_at": time.monotonic(),
        "signal": signal,
        "chat_id": sent.chat_id,
        "message_id": sent.message_id,
    }


async def confirm(update, context):
    query = update.callback_query

    if not is_owner(update):
        await query.answer("Not authorised.", show_alert=True)
        return

    await query.answer()
    parts = (query.data or "").split(":")
    if len(parts) != 3:
        return

    kind, action, token = parts
    if kind == "trade":
        pending_map = context.user_data.setdefault("pending_trades", {})
    elif kind == "closeall":
        pending_map = context.user_data.setdefault("pending_closeall", {})
    else:
        return

    if action not in ("confirm", "cancel"):
        return

    item = pending_map.get(token)
    if (
        not item
        or not query.message
        or item["chat_id"] != query.message.chat_id
        or item["message_id"] != query.message.message_id
    ):
        await query.edit_message_reply_markup(None)
        await reply(update, "This confirmation is invalid or already used.")
        return

    expiry = 120 if kind == "trade" else 30
    if time.monotonic() - item["created_at"] > expiry:
        pending_map.pop(token, None)
        await query.edit_message_reply_markup(None)
        await reply(update, "That request expired. Please try again.")
        return

    # Consume the token before taking any action.
    pending_map.pop(token, None)
    await query.edit_message_reply_markup(None)

    if action == "cancel":
        await reply(update, "Cancelled. No action was taken.")
        return

    try:
        if kind == "trade":
            result = await asyncio.to_thread(broker.place_order, item["signal"])
        else:
            result = await asyncio.to_thread(broker.close_all)
        await reply(update, result)
    except Exception:
        log.exception("Confirmation action failed")
        await reply(update, "Action failed. Check the bot logs and MT5 terminal.")


@owner_only
async def autotrade(update, context):
    choice = context.args[0].lower() if context.args else ""
    if choice == "on":
        if not (config.ALLOW_DEMO_TRADING and config.DATA_SOURCE == "mt5" and config.AUTO_ALERTS):
            await reply(update, "Needs ALLOW_DEMO_TRADING=true, DATA_SOURCE=mt5 and AUTO_ALERTS=true.")
            return
        await asyncio.to_thread(broker.account_report)  # fails unless it is a demo account
        context.bot_data["autotrade"] = True
    elif choice == "off":
        context.bot_data["autotrade"] = False
    state = "ON" if context.bot_data.get("autotrade") else "OFF"
    await reply(update, f"Auto demo trading is {state}.")


@owner_only
async def stop(update, context):
    context.bot_data["autotrade"] = False
    context.user_data.pop("pending", None)
    context.user_data.pop("pending_trades", None)
    context.user_data.pop("pending_closeall", None)
    await reply(update, "Auto trading is OFF. Pending confirmations cleared. Existing trades are unchanged.")


@owner_only
async def closeall(update, context):
    context.bot_data["autotrade"] = False
    pending = context.user_data.setdefault("pending_closeall", {})
    token = secrets.token_urlsafe(9)
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("Confirm close all", callback_data=f"closeall:confirm:{token}"),
        InlineKeyboardButton("Cancel", callback_data=f"closeall:cancel:{token}"),
    ]])
    sent = await update.effective_message.reply_text(
        "Confirm closing all open bot trades? This cannot be undone.",
        reply_markup=buttons,
    )
    pending[token] = {
        "created_at": time.monotonic(),
        "chat_id": sent.chat_id,
        "message_id": sent.message_id,
    }


@owner_only
async def account(update, context):
    await reply(update, await asyncio.to_thread(broker.account_report))


@owner_only
async def status(update, context):
    persona = context.user_data.get("persona", "jarvis")
    await reply(update, f"Data: {config.DATA_SOURCE}\nPairs: {', '.join(config.PAIRS)}\n"
                        f"Styles: {', '.join(config.MODES)}\nGemini key set: {bool(config.GEMINI_API_KEY)}\n"
                        f"Assistant persona: {persona}\n"
                        f"Auto alerts: {config.AUTO_ALERTS} (every {config.SCAN_MINUTES} min)\n"
                        f"Auto demo trading: {bool(context.bot_data.get('autotrade'))}\n"
                        f"Signals today: {db.signals_today()}")


def _detect_pair(text):
    upper = (text or "").upper()
    compact = upper.replace("/", "").replace("-", "").replace(" ", "")
    for pair in config.PAIRS:
        if pair in upper or pair.replace("/", "") in compact:
            return pair
    if "GOLD" in upper and "XAU/USD" in config.PAIRS:
        return "XAU/USD"
    return None


def _build_assistant_context(question, autotrade_on=False):
    count, wins, total = db.paper_stats()
    lines = [
        f"Data source: {config.DATA_SOURCE}",
        f"Auto demo trading: {'ON' if autotrade_on else 'OFF'}",
        f"Signals today: {db.signals_today()} | Paper closed: {count}, wins: {wins}, total: {total:+.2f}R",
    ]
    lower = (question or "").lower()
    if any(word in lower for word in ("account", "balance", "equity", "position", "trade", "demo", "margin")):
        try:
            lines.append(broker.account_report())
        except Exception as exc:
            lines.append(f"Account unavailable: {exc}")

    pair = _detect_pair(question)
    if pair:
        for mode in config.MODES:
            try:
                lines.append(signal_text(build_signal(pair, mode)))
            except Exception as exc:
                lines.append(f"{pair} {mode} signal unavailable: {exc}")
        try:
            events = news.events_for(pair, hours_ahead=24)
            if events:
                lines.append("Upcoming events (24h UTC): " + "; ".join(
                    f"{e['time']:%H:%M} {e['currency']} {e['title']}" for e in events[:4]
                ))
        except news.NewsError as exc:
            lines.append(f"Calendar unavailable: {exc}")
        try:
            headlines = news.headlines(pair)
            if headlines:
                lines.append("Headlines: " + " | ".join(item["title"] for item in headlines[:3]))
        except news.NewsError as exc:
            lines.append(f"Headlines unavailable: {exc}")
    return "\n".join(lines)


@owner_only
async def persona_command(update, context):
    if not context.args:
        current = context.user_data.get("persona", "jarvis")
        await reply(update, f"Current persona: {current}\nUsage: /persona jarvis or /persona ultron")
        return
    chosen = gemini.normalize_persona(context.args[0])
    context.user_data["persona"] = chosen
    await reply(update, f"Assistant switched to {chosen.upper()}.")


@owner_only
async def chat(update, context):
    text = (update.effective_message.text or "").strip()
    if not text:
        return
    now = time.monotonic()
    last = context.user_data.get("last_chat_at", 0.0)
    if now - last < CHAT_COOLDOWN_SECONDS:
        wait = max(1, int(CHAT_COOLDOWN_SECONDS - (now - last) + 0.99))
        await reply(update, f"Please wait {wait}s before sending another question (free-tier guard).")
        return
    context.user_data["last_chat_at"] = now

    persona = context.user_data.get("persona", "jarvis")
    lower = text.lower()
    for name in gemini.PERSONAS:
        if lower.startswith((f"{name} ", f"{name},", f"{name}:", f"hey {name}")):
            persona = name
            break

    summary = await asyncio.to_thread(
        _build_assistant_context, text, bool(context.bot_data.get("autotrade"))
    )
    answer = await asyncio.to_thread(gemini.assistant_reply, text, persona, summary)
    await reply(update, answer)


def market_open(now=None):
    """Forex is roughly closed from Friday 22:00 to Sunday 22:00 UTC."""
    now = now or dt.datetime.now(dt.timezone.utc)
    day, hour = now.weekday(), now.hour
    return not (day == 5 or (day == 4 and hour >= 22) or (day == 6 and hour < 22))


async def scan(context: ContextTypes.DEFAULT_TYPE):
    if not market_open():
        return
    try:
        for message in await asyncio.to_thread(paper.update_positions):
            await send(context, message)
    except Exception:
        log.exception("Paper update failed")
    for mode in config.MODES:
        for pair in config.PAIRS:
            try:
                s = await asyncio.to_thread(build_signal, pair, mode)
                # alert only when a setup first appears, once per candle
                if not (s["trigger"] and db.save_signal(s)):
                    continue
                await send(context, signal_text(s))
                if context.bot_data.get("autotrade"):
                    try:
                        await send(context, await asyncio.to_thread(broker.place_order, s))
                    except broker.Rejected as exc:
                        await send(context, f"No order for {pair}: {exc}")
            except Exception:
                log.exception("Scan failed for %s %s", pair, mode)


async def daily_report(context: ContextTypes.DEFAULT_TYPE):
    if not market_open():
        return
    lines = ["📋 Daily report"]
    for pair in config.PAIRS:
        try:
            s = await asyncio.to_thread(build_signal, pair, "swing")
            lines.append(f"{pair}: {price(s['close'])}, trend {s['trend']}, {s['direction']}")
        except Exception as exc:
            lines.append(f"{pair}: unavailable ({exc})")
        try:
            lines += [f"   news {e['time']:%H:%M} UTC {e['currency']} {e['title']}"
                      for e in await asyncio.to_thread(news.events_for, pair)]
        except news.NewsError:
            pass
    count, wins, total = db.paper_stats()
    lines.append(f"Signals today: {db.signals_today()}\nPaper: {count} closed, {wins} wins, {total:+.2f}R")
    await send(context, "\n".join(lines))


async def post_init(app):
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in (
        ("signal", "Current signal"), ("analyze", "Analysis with Gemini"), ("news", "News and events"),
        ("positions", "Paper trades"), ("persona", "Switch Jarvis/Ultron"),
        ("status", "Bot status"), ("stop", "Stop auto trading"), ("help", "All commands"))])


def build_app():
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    for name, handler in (("start", start), ("help", help_command), ("signal", signal_command),
                          ("analyze", analyze), ("news", news_command), ("backtest", backtest_command),
                          ("paper", paper_command), ("positions", positions), ("close", close),
                          ("trade", trade), ("autotrade", autotrade), ("account", account),
                          ("stop", stop), ("closeall", closeall), ("status", status),
                          ("persona", persona_command)):
        app.add_handler(CommandHandler(name, handler))
    app.add_handler(CallbackQueryHandler(confirm))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, chat))
    if config.TELEGRAM_USER_ID:
        if config.AUTO_ALERTS:
            app.job_queue.run_repeating(scan, interval=config.SCAN_MINUTES * 60, first=15,
                                        job_kwargs={"max_instances": 1, "coalesce": True})
        app.job_queue.run_daily(daily_report, time=dt.time(config.DAILY_REPORT_HOUR_UTC % 24,
                                                           tzinfo=dt.timezone.utc))
    return app
