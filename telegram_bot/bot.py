"""Telegram commands, scheduled scan and daily report."""
import asyncio
import datetime as dt
import logging
import re
import secrets
import time
from datetime import datetime, timedelta, timezone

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
from market import sessions
from ai import gemini
from analysis.quality import score_signal
from analysis.strategy import MODES, build_manual_signal, build_signal
from research import news
from research import intelligence
from storage import db
from telegram_bot.formatting import chunks, group_signal_text, price, signal_text
from tools.backtest import backtest_report, quality_backtest_report as backtest_report_quality
from trading import broker, paper

log = logging.getLogger(__name__)

HELP = """/signal EUR/USD [scalp|swing] - current signal
/analyze EUR/USD - both styles + Gemini comment
/news EUR/USD - events and headlines
/market - global financial market intelligence summary
/backtest EUR/USD scalp - test the rules on history
/qualitytest EUR/USD scalp - compare quality-filtered historical results
/paper EUR/USD swing - open a simulated trade
/positions - paper trades and results
/history [limit] - bot-managed MT5 trade history
/close ID - close a paper trade
/trade EUR/USD [buy|sell] [scalp|swing] - demo order (asks to confirm)
/autotrade on|off - automatic demo trading
/account - demo account and bot trades
/stop - turn auto trading off
/closeall - close all bot demo trades
/status - bot status
/daily - daily protection, P/L, and lock status
/sessions - current market sessions and instrument windows
/groupid - show this chat ID to the configured owner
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


async def send_group(context, text):
    if not (config.GROUP_SIGNAL_NOTIFICATIONS and config.TELEGRAM_GROUP_CHAT_ID):
        return False
    for part in chunks(text):
        await context.bot.send_message(config.TELEGRAM_GROUP_CHAT_ID, part, disable_web_page_preview=True)
    return True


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


async def groupid(update, context):
    if not update.effective_user or update.effective_user.id != config.TELEGRAM_USER_ID:
        await reply(update, "Not authorised.")
        return
    await reply(update, f"This chat ID: {update.effective_chat.id}")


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
    await reply(update, await asyncio.to_thread(intelligence.news_report, pair))


@owner_only
async def market_command(update, context):
    await reply(update, await asyncio.to_thread(intelligence.market_report, session_summary()))


@owner_only
async def backtest_command(update, context):
    pair, mode = parse(context.args)
    await reply(update, "Running backtest ...")
    await reply(update, await asyncio.to_thread(backtest_report, pair, mode))


@owner_only
async def qualitytest_command(update, context):
    pair, mode = parse(context.args)
    await reply(update, "Running exploratory quality-filter comparison ...")
    await reply(update, await asyncio.to_thread(backtest_report_quality, pair, mode))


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
    lines.insert(0, "Paper trades only (not live MT5 orders).")
    lines.append(f"Paper closed: {count}, wins: {wins}, total: {total:+.2f}R")
    await reply(update, "\n".join(lines))


@owner_only
async def history(update, context):
    limit = 20
    if context.args:
        if not context.args[0].isdigit():
            raise ValueError("Usage: /history [limit up to 100]")
        limit = int(context.args[0])
        if not 1 <= limit <= 100:
            raise ValueError("History limit must be between 1 and 100.")
    rows = db.trade_history(limit)
    if not rows:
        await reply(
            update,
            "No bot-managed MT5 trades are recorded yet. /positions shows paper trades only. "
            "Trades opened manually in MT5 are not currently imported into bot history.",
        )
        return
    lines = [f"Bot-managed MT5 history (newest {len(rows)}):"]
    for row in rows:
        opened = (row["created_at"] or "").replace("T", " ").replace("+00:00", " UTC")
        item = (f"#{row['ticket']} {row['pair']} {row['direction']} {row['lots']:g} lots | {row['status']}\n"
                f"Opened {opened} @ {price(row['price'])} | SL {price(row['stop_loss'])} | "
                f"TP {price(row['take_profit'])}")
        if row["status"] == "CLOSED":
            item += (f"\nClosed @ {price(row['exit_price'])} | P/L {row['profit_loss']:+.2f} | "
                     f"R {row['r_multiple']:+.2f}" if row["profit_loss"] is not None else "\nClosed")
        elif row["status"] == "CLOSED_UNKNOWN":
            item += "\nClosed; detailed result was not available when it was first recorded."
        lines.append(item)
    await reply(update, "\n\n".join(lines))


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


def _pending_bucket(context, kind):
    """Store callback state in mutable bot data so job and update contexts share it."""
    return context.bot_data.setdefault("pending_actions", {}).setdefault(kind, {})


def _parse_trade_args(args):
    tokens = [a.strip() for a in args if a.strip()]
    direction = None
    filtered = []
    for token in tokens:
        upper = token.upper()
        if upper in ("BUY", "SELL") and direction is None:
            direction = upper
        else:
            filtered.append(token)
    pair, mode = parse(filtered, default_mode=config.MODES[0])
    return pair, mode, direction


def _parse_trade_intent(text):
    lower = (text or "").strip().lower()
    if re.search(r"\b(should i|would you|why|when|what|is it)\b", lower):
        return None
    has_open_verb = bool(re.search(r"\b(open|place|enter|trade)\b", lower))
    direction = None
    if re.search(r"\b(buy|long)\b", lower):
        direction = "BUY"
    elif re.search(r"\b(sell|short)\b", lower):
        direction = "SELL"
    if not has_open_verb and not direction:
        return None
    if not has_open_verb and "?" in lower:
        return None
    pair = _detect_pair(text)
    if not pair:
        if direction and has_open_verb:
            return {"missing_pair": True, "direction": direction}
        return None
    mode = "swing" if re.search(r"\bswing\b", lower) else (
        "scalp" if re.search(r"\bscalp\b", lower) else config.MODES[0]
    )
    return {"pair": pair, "mode": mode, "direction": direction}


async def _send_trade_approval(send_fn, context, signal, note=""):
    try:
        await asyncio.to_thread(intelligence.refresh)
    except Exception:
        log.exception("Global news refresh failed before trade approval")
    guard = await asyncio.to_thread(broker.daily_protection_cycle)
    if guard["locked"]:
        raise broker.Rejected("Daily protection is locked. New approvals are disabled today.")
    conditions = await asyncio.to_thread(broker.signal_market_conditions, signal)
    if not conditions["session_ok"]:
        raise broker.Rejected(conditions["session_reason"])
    if (not conditions["spread_ok"] or not conditions["price_ok"] or not conditions["stop_ok"]
            or not conditions.get("broker_hours_ok", False)):
        raise broker.Rejected("Live spread, price drift, or broker stop-distance check failed.")
    if not conditions["trade_allowed"] or conditions["news_state"] in ("blocked", "unknown"):
        raise broker.Rejected("MT5 Algo Trading or news checks are not currently passing.")
    quality = score_signal(signal, spread_ratio=conditions["spread_ratio"],
                           news_state=conditions["news_state"],
                           max_spread_ratio=config.MAX_SPREAD_FRACTION_OF_STOP)
    fundamental = intelligence.signal_filter(signal["pair"], signal["direction"])
    quality["score"] = max(0, quality["score"] - fundamental["penalty"])
    conditions["global_news_penalty"] = fundamental["penalty"]
    quality.setdefault("reasons", []).extend(fundamental["reasons"])
    if not quality["checks_passed"] or quality["score"] < config.MIN_SIGNAL_QUALITY_SCORE:
        raise broker.Rejected(f"Signal quality {quality['score']}/{config.MIN_SIGNAL_QUALITY_SCORE} is below the approval threshold.")
    risk = await asyncio.to_thread(broker.preview_order, signal)
    pending = _pending_bucket(context, "trades")
    now = time.monotonic()
    for old_token, item in list(pending.items()):
        if now - item["created_at"] > 120:
            pending.pop(old_token, None)

    token = secrets.token_urlsafe(9)
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("Place demo order", callback_data=f"trade:confirm:{token}"),
        InlineKeyboardButton("Cancel", callback_data=f"trade:cancel:{token}"),
    ]])
    risk_line = (f"\nVolume {risk['lots']:g} lots | estimated SL risk "
                 f"{risk['estimated_loss']:.2f} {risk['account_currency']} "
                 f"(limit {risk['risk_budget']:.2f})")
    intel_text, _ = intelligence.format_pair_news(signal["pair"], signal["direction"], limit=2)
    body = (f"{note}\n\n{signal_text(signal)}\nQuality {quality['score']}/100{risk_line}\n\n{intel_text}" if note
            else signal_text(signal) + f"\nQuality {quality['score']}/100" + risk_line + f"\n\n{intel_text}")
    sent = await send_fn(body, reply_markup=buttons)
    pending[token] = {
        "created_at": time.monotonic(),
        "signal": signal,
        "chat_id": sent.chat_id,
        "message_id": sent.message_id,
    }


@owner_only
async def trade(update, context):
    pair, mode, direction = _parse_trade_args(context.args)
    if direction:
        signal = await asyncio.to_thread(build_manual_signal, pair, direction, mode)
        note = "Manual demo order — tap Place demo order to approve:"
    else:
        signal = await asyncio.to_thread(build_signal, pair, mode)
        note = ""

    if signal["direction"] == "WAIT":
        await reply(
            update,
            f"No strategy setup on {pair} right now. Use /trade {pair} buy (or sell) to prepare a manual demo order.",
        )
        return

    await _send_trade_approval(
        lambda text, reply_markup: update.effective_message.reply_text(
            text, reply_markup=reply_markup, disable_web_page_preview=True
        ),
        context,
        signal,
        note=note,
    )


async def _confirm_group_signal(update, context, action, token):
    query = update.callback_query
    if (not query.message or not config.GROUP_SIGNAL_NOTIFICATIONS
            or query.message.chat_id != config.TELEGRAM_GROUP_CHAT_ID):
        await query.answer("This group approval is not configured.", show_alert=True)
        return
    state, journal = await asyncio.to_thread(
        db.claim_group_signal,
        token,
        update.effective_user.id,
        query.message.chat_id,
        query.message.message_id,
        action,
    )
    if state != "CLAIMED":
        note = {"INVALID": "Invalid approval token or message.",
                "USED": "This signal was already handled.",
                "EXPIRED": "This signal has expired."}.get(state, "Approval unavailable.")
        await query.answer(note, show_alert=True)
        if state == "EXPIRED":
            await send_group(context, f"Signal expired: {journal['pair']} {journal['direction']}.")
        return

    await query.answer()
    await query.edit_message_reply_markup(None)
    if action == "reject":
        message = f"Signal rejected by owner: {journal['pair']} {journal['direction']} ({journal['mode']})."
        await send_group(context, message)
        return

    signal_id = journal["signal_id"]
    try:
        await asyncio.to_thread(intelligence.refresh)
        current = await asyncio.to_thread(build_signal, journal["pair"], journal["mode"])
        if current["direction"] != journal["direction"]:
            raise broker.Rejected(
                f"Signal is stale: current strategy now says {current['direction']}. No order sent."
            )
        conditions = await asyncio.to_thread(broker.signal_market_conditions, current)
        current_risk = await asyncio.to_thread(broker.preview_order, current)
        conditions["broker_preflight_ok"] = True  # MT5 order_check accepted this request.
        conditions["risk_preview"] = current_risk
        quality = score_signal(
            current,
            spread_ratio=conditions["spread_ratio"],
            news_state=conditions["news_state"],
            max_spread_ratio=config.MAX_SPREAD_FRACTION_OF_STOP,
        )
        current_fundamental = intelligence.signal_filter(current["pair"], current["direction"])
        quality["score"] = max(0, quality["score"] - current_fundamental["penalty"])
        fundamental = intelligence.signal_filter(current["pair"], current["direction"])
        quality["score"] = max(0, quality["score"] - fundamental["penalty"])
        if (not quality["checks_passed"] or not conditions["spread_ok"] or not conditions["price_ok"]
                or not conditions.get("stop_ok", False) or not conditions.get("trade_allowed", False)
                or not conditions.get("session_ok", False) or not conditions.get("broker_hours_ok", False)
                or not conditions.get("broker_preflight_ok", False)
                or quality["score"] < config.MIN_SIGNAL_QUALITY_SCORE):
            raise broker.Rejected(
                f"Approval recheck failed (quality {quality['score']}/{config.MIN_SIGNAL_QUALITY_SCORE}, "
                f"spread {'OK' if conditions['spread_ok'] else 'too wide'}, "
                f"price {'OK' if conditions['price_ok'] else 'moved'}, "
                f"stops {'OK' if conditions.get('stop_ok') else 'invalid'}, "
                f"trading {'enabled' if conditions.get('trade_allowed') else 'disabled'}, "
                f"news {conditions['news_state']})."
            )
        current["signal_id"] = signal_id
        result = await asyncio.to_thread(broker.place_order, current)
        ticket = current.get("mt5_ticket")
        await asyncio.to_thread(db.finish_group_signal, signal_id, "APPROVED", result, ticket)
        await send_group(context, f"Owner approved demo trade.\n{journal['pair']} {journal['direction']}\n{result}")
    except broker.Rejected as exc:
        await asyncio.to_thread(db.finish_group_signal, signal_id, "EXECUTION_FAILED", str(exc))
        await send_group(context, f"Demo order not placed for {journal['pair']} {journal['direction']}: {exc}")
    except Exception as exc:
        log.exception("Group signal approval failed for journal #%s", signal_id)
        await asyncio.to_thread(db.finish_group_signal, signal_id, "EXECUTION_FAILED", str(exc))
        await send_group(context, f"Demo order failed for {journal['pair']} {journal['direction']}. Check bot logs.")


async def confirm(update, context):
    query = update.callback_query

    parts = (query.data or "").split(":")
    if len(parts) == 3 and parts[0] == "gs":
        if (not update.effective_user or update.effective_user.id != config.TELEGRAM_USER_ID
                or parts[1] not in ("open", "reject")):
            await query.answer("Not authorised.", show_alert=True)
            return
        await _confirm_group_signal(update, context, parts[1], parts[2])
        return

    if not is_owner(update):
        await query.answer("Not authorised.", show_alert=True)
        return

    await query.answer()
    parts = (query.data or "").split(":")
    if len(parts) != 3:
        return

    kind, action, token = parts
    if kind == "trade":
        pending_map = _pending_bucket(context, "trades")
    elif kind == "closeall":
        pending_map = _pending_bucket(context, "closeall")
    elif kind == "pos":
        pending_map = _pending_bucket(context, "positions")
    else:
        return

    if action not in ("confirm", "cancel", "close", "be"):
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

    expiry = 30 if kind == "closeall" else 120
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
        elif kind == "pos" and action == "close":
            result = await asyncio.to_thread(broker.close_ticket, item["ticket"])
        elif kind == "pos" and action == "be":
            result = await asyncio.to_thread(broker.move_to_breakeven, item["ticket"])
        else:
            result = await asyncio.to_thread(broker.close_all)
        await reply(update, result)
        await send_group(context, result)
    except broker.Rejected as exc:
        await reply(update, f"No order: {exc}")
        await send_group(context, f"Trade action blocked: {exc}")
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
        protection = await asyncio.to_thread(broker.daily_protection_cycle)
        if protection["locked"]:
            context.bot_data["autotrade"] = False
            await reply(update, "Auto trading stays OFF: daily protection is locked until the next trading day.")
            return
        context.bot_data["autotrade"] = True
    elif choice == "off":
        context.bot_data["autotrade"] = False
    state = "ON" if context.bot_data.get("autotrade") else "OFF"
    await reply(update, f"Auto demo trading is {state}.")


@owner_only
async def stop(update, context):
    context.bot_data["autotrade"] = False
    context.bot_data.pop("pending_actions", None)
    await reply(update, "Auto trading is OFF. Pending confirmations cleared. Existing trades are unchanged.")


@owner_only
async def closeall(update, context):
    context.bot_data["autotrade"] = False
    pending = _pending_bucket(context, "closeall")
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
    report, positions_list = await asyncio.to_thread(broker.account_snapshot)
    if not positions_list:
        await reply(update, report)
        return

    pending = _pending_bucket(context, "positions")
    now = time.monotonic()
    for old_token, item in list(pending.items()):
        if now - item["created_at"] > 120:
            pending.pop(old_token, None)

    rows = []
    created = []
    for p in positions_list:
        row_buttons = []
        close_tok = secrets.token_urlsafe(9)
        row_buttons.append(InlineKeyboardButton(
            f"Close {p['symbol']} #{p['ticket']}", callback_data=f"pos:close:{close_tok}"
        ))
        created.append((close_tok, p["ticket"]))
        if p["profit"] > 0:
            be_tok = secrets.token_urlsafe(9)
            row_buttons.append(InlineKeyboardButton(
                f"Breakeven #{p['ticket']}", callback_data=f"pos:be:{be_tok}"
            ))
            created.append((be_tok, p["ticket"]))
        rows.append(row_buttons)

    sent = await update.effective_message.reply_text(
        report, reply_markup=InlineKeyboardMarkup(rows), disable_web_page_preview=True
    )
    for tok, ticket in created:
        pending[tok] = {
            "created_at": time.monotonic(),
            "ticket": ticket,
            "chat_id": sent.chat_id,
            "message_id": sent.message_id,
        }


@owner_only
async def status(update, context):
    persona = context.user_data.get("persona", "jarvis")
    try:
        readiness = await asyncio.to_thread(broker.readiness_report)
    except Exception as exc:
        readiness = f"MT5 readiness unavailable: {exc}"
    try:
        daily = await asyncio.to_thread(broker.daily_protection_cycle)
        guard = daily["guard"]
        reason = "PROFIT TARGET REACHED" if guard["profit_locked_at"] else "DAILY LOSS LIMIT REACHED"
        state = ("ACTIVE" if not (guard["profit_locked_at"] or guard["loss_locked_at"]) else
                 "CLOSING POSITIONS" if guard["close_status"] == "CLOSING" else
                 "WAITING FOR NEXT TRADING DAY" if guard["close_status"] == "CLOSED" else
                 f"LOCKED ({reason})")
        protection = (f"Daily protection: {state} | net bot P/L {guard['net_pnl']:+.2f} "
                      f"{daily['currency']} / target {guard['target_amount']:.2f} | "
                      f"positions remaining {daily['positions']} ({guard['close_status']})")
    except Exception as exc:
        protection = f"Daily protection unavailable: {exc}"
    await reply(
        update,
        f"Data: {config.DATA_SOURCE}\nPairs: {', '.join(config.PAIRS)}\n"
        f"Styles: {', '.join(config.MODES)}\nGemini key set: {bool(config.GEMINI_API_KEY)}\n"
        f"Assistant persona: {persona}\n"
        f"Auto alerts: {config.AUTO_ALERTS} (every {config.SCAN_MINUTES} min)\n"
        f"Group signals: {config.GROUP_SIGNAL_NOTIFICATIONS} | quality threshold: {config.MIN_SIGNAL_QUALITY_SCORE}/100\n"
        f"Auto demo trading: {bool(context.bot_data.get('autotrade'))}\n"
        f"Signals today: {db.signals_today()}\n{protection}\n{session_summary()}\n\n{readiness}",
    )


@owner_only
async def daily(update, context):
    """Show account-wide loss guard and bot-only daily profit tracking."""
    try:
        result = await asyncio.to_thread(broker.daily_protection_cycle)
        guard = result["guard"]
        reason = "PROFIT TARGET LOCKED" if guard["profit_locked_at"] else "DAILY LOSS LOCKED"
        state = ("ACTIVE" if not (guard["profit_locked_at"] or guard["loss_locked_at"]) else
                 "CLOSING POSITIONS" if guard["close_status"] == "CLOSING" else reason)
        report = await asyncio.to_thread(intelligence.daily_summary)
        await reply(update,
                    f"Daily protection ({result['day']} {config.TRADING_TIMEZONE})\n"
                    f"State: {state} | close status: {guard['close_status']}\n"
                    f"Start equity: {guard['start_equity']:.2f} {result['currency']} | "
                    f"Current equity: {result['equity']:.2f} {result['currency']}\n"
                    f"Bot realized: {guard['realized_net_pnl']:+.2f} | "
                    f"floating: {guard['floating_net_pnl']:+.2f} | net: {guard['net_pnl']:+.2f}\n"
                    f"Profit target: {guard['target_amount']:.2f} ({guard['target_percent']:.2f}%) | "
                    f"account loss limit: {config.MAX_DAILY_LOSS_PERCENT:.2f}%\n"
                    f"Bot positions remaining: {result['positions']} | "
                    f"trades opened today: {db.orders_today()}/{config.MAX_TRADES_PER_DAY}\n\n"
                    f"Relevant market developments:\n{report}")
    except Exception as exc:
        await reply(update, f"Daily protection unavailable: {exc}")


@owner_only
async def sessions_command(update, context):
    await reply(update, session_summary(include_pairs=True))


def session_summary(include_pairs=False):
    snapshot = sessions.session_snapshot(config.PAIRS[0] if config.PAIRS else "")
    lines = [f"Cambodia time: {snapshot['local_now']:%Y-%m-%d %H:%M:%S %Z}",
             "Active sessions: " + (", ".join(snapshot["active_sessions"]) or "none"),
             f"FX market: {'open' if snapshot['market_open'] else 'closed'}",
             "Broker hours: MT5 order_check is required for each trade preview and send."]
    if include_pairs:
        for pair in config.PAIRS:
            item = sessions.session_snapshot(pair)
            pref = ", ".join(item["preferred_sessions"])
            state = "ALLOWED" if item["signals_allowed"] else "BLOCKED"
            lines.append(f"{pair}: preferred {pref}; signals {state}. {item['reason']}")
    else:
        lines.append("Preferred window: " + (", ".join(snapshot["preferred_sessions"]) or "none"))
        lines.append(f"Signal monitoring: {'ALLOWED' if snapshot['signals_allowed'] else 'BLOCKED'} — {snapshot['reason']}")
    return "\n".join(lines)


def _detect_pair(text):
    upper = (text or "").upper()
    compact = upper.replace("/", "").replace("-", "").replace(" ", "")
    for pair in config.PAIRS:
        if pair in upper or pair.replace("/", "") in compact:
            return pair
    if "GOLD" in upper and "XAU/USD" in config.PAIRS:
        return "XAU/USD"
    return None


def _is_current_signal_request(text):
    """Recognize a request to inspect the current signal, not place a trade."""
    lower = (text or "").lower()
    asks_current = bool(re.search(r"\b(current|currently|now|latest|right now)\b", lower))
    asks_signal = bool(re.search(r"\b(signal|signals|setup|buy or sell)\b", lower))
    asks_direction = bool(re.search(r"\b(buy or sell|buy|sell|direction)\b", lower))
    asks_action = bool(re.search(r"\b(check|show|tell|what|which|is)\b", lower))
    return asks_signal and (asks_current or (asks_direction and asks_action))


def _is_waiting_for_signal(text):
    """Recognize a user saying they are waiting for the next alert."""
    lower = (text or "").lower().strip()
    return bool(re.search(
        r"\b(await|waiting for|wait for|looking forward to)\b.*\b(signal|alert|setup)\b|"
        r"\b(signal|alert)\b.*\b(await|waiting|coming)\b",
        lower,
    ))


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

    persona = context.user_data.get("persona", "jarvis")
    lower = text.lower()
    for name in gemini.PERSONAS:
        if lower.startswith((f"{name} ", f"{name},", f"{name}:", f"hey {name}")):
            persona = name
            break

    if _is_waiting_for_signal(text):
        alerts = "ON" if config.AUTO_ALERTS else "OFF"
        await reply(
            update,
            f"{persona.upper()}: Understood. Automatic signal alerts are {alerts}. "
            f"When alerts are on and the bot is running, it checks every {config.SCAN_MINUTES} "
            "minutes and will message you when a new BUY or SELL setup triggers. "
            "It won't send repeated alerts while the same setup remains active. "
            "You can check the current reading anytime with /signal.",
        )
        return

    if _is_current_signal_request(text):
        pair = _detect_pair(text) or config.PAIRS[0]
        mode = "swing" if re.search(r"\bswing\b", lower) else (
            "scalp" if re.search(r"\bscalp\b", lower) else config.MODES[0]
        )
        try:
            signal = await asyncio.to_thread(build_signal, pair, mode)
        except Exception as exc:
            log.exception("Current signal request failed for %s %s", pair, mode)
            await reply(update, f"{persona.upper()}: I couldn't retrieve the current {pair} {mode} signal: {exc}")
            return
        await reply(update, f"{persona.upper()} — current strategy signal:\n\n{signal_text(signal)}")
        return

    intent = _parse_trade_intent(text)
    if intent:
        if intent.get("missing_pair"):
            await reply(update, f"Which pair? Example: open {intent['direction'].lower()} {config.PAIRS[0]}")
            return
        pair, mode, direction = intent["pair"], intent["mode"], intent["direction"]
        signal = await asyncio.to_thread(build_signal, pair, mode)
        if signal["direction"] == "WAIT" or (direction and signal["direction"] != direction):
            requested = f"{direction} requested; " if direction else ""
            await reply(
                update,
                f"{persona.upper()}: WAIT on {pair} {mode}. {requested}Current strategy signal: "
                f"{signal['direction']}. I won't prepare an order unless the strategy signal matches.",
            )
            return
        note = f"{persona.upper()} found a matching {signal['direction']} setup (awaiting your approval):"
        await _send_trade_approval(
            lambda msg, reply_markup: update.effective_message.reply_text(
                msg, reply_markup=reply_markup, disable_web_page_preview=True
            ),
            context,
            signal,
            note=note,
        )
        return

    now = time.monotonic()
    last = context.user_data.get("last_chat_at", 0.0)
    if now - last < CHAT_COOLDOWN_SECONDS:
        wait = max(1, int(CHAT_COOLDOWN_SECONDS - (now - last) + 0.99))
        await reply(update, f"Please wait {wait}s before sending another question (free-tier guard).")
        return
    context.user_data["last_chat_at"] = now

    summary = await asyncio.to_thread(
        _build_assistant_context, text, bool(context.bot_data.get("autotrade"))
    )
    answer = await asyncio.to_thread(gemini.assistant_reply, text, persona, summary)
    await reply(update, answer)


def market_open(now=None):
    """Use the NY 17:00 FX week boundary, including US daylight-saving changes."""
    return sessions.forex_market_open(now)


async def _publish_group_signal(context, signal):
    """Score, journal and deliver a single qualified group approval card."""
    conditions = {
        "spread_ratio": None, "spread_ok": False, "spread_points": "unavailable",
        "price_ok": False, "stop_ok": False, "trade_allowed": False,
        "news_state": "unknown", "news_title": "",
    }
    try:
        conditions = await asyncio.to_thread(broker.signal_market_conditions, signal)
        risk_preview = await asyncio.to_thread(broker.preview_order, signal)
        conditions["risk_preview"] = risk_preview
        conditions["broker_preflight_ok"] = True  # MT5 order_check accepted this request.
    except Exception as exc:
        log.exception("Live checks failed for group signal %s %s", signal["pair"], signal["mode"])
        conditions["check_error"] = str(exc)

    quality = score_signal(
        signal,
        spread_ratio=conditions.get("spread_ratio"),
        news_state=conditions.get("news_state", "unknown"),
        max_spread_ratio=config.MAX_SPREAD_FRACTION_OF_STOP,
    )
    fundamental = intelligence.signal_filter(signal["pair"], signal["direction"])
    quality["score"] = max(0, quality["score"] - fundamental["penalty"])
    eligible = _group_signal_eligible(quality, conditions)
    token = secrets.token_urlsafe(9) if eligible else None
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=config.SIGNAL_EXPIRY_MINUTES))
    signal_id = await asyncio.to_thread(
        db.record_scored_signal,
        signal,
        quality["score"],
        {"components": quality["components"], "reasons": quality["reasons"] + fundamental["reasons"],
         "warnings": quality["warnings"], "conditions": conditions,
         "global_news_penalty": fundamental["penalty"],
         "global_news_item_ids": fundamental["item_ids"]},
        expires_at.isoformat(timespec="seconds"),
        token,
        config.TELEGRAM_USER_ID,
        "DELIVERING" if eligible else "FILTERED",
    )
    if signal_id is None:
        return
    await asyncio.to_thread(db.link_global_news_to_signal, fundamental["item_ids"], signal_id,
                            bool(fundamental["penalty"]))
    if not eligible:
        log.info("Filtered group signal %s %s quality=%s threshold=%s",
                 signal["pair"], signal["mode"], quality["score"], config.MIN_SIGNAL_QUALITY_SCORE)
        return

    expiry_label = expires_at.astimezone().strftime("%Y-%m-%d %H:%M %Z")
    body = group_signal_text(signal, quality, conditions, expiry_label)
    intel_text, intel_context = intelligence.format_pair_news(signal["pair"], signal["direction"], limit=2)
    body += "\n\n" + intel_text
    if conditions.get("risk_preview"):
        risk = conditions["risk_preview"]
        body += (f"\nVolume {risk['lots']:g} lots | estimated SL risk "
                 f"{risk['estimated_loss']:.2f} {risk['account_currency']} "
                 f"(limit {risk['risk_budget']:.2f})")
    buttons = InlineKeyboardMarkup([[
        InlineKeyboardButton("OPEN DEMO", callback_data=f"gs:open:{token}"),
        InlineKeyboardButton("REJECT", callback_data=f"gs:reject:{token}"),
    ]])
    try:
        sent = await context.bot.send_message(
            config.TELEGRAM_GROUP_CHAT_ID, body, reply_markup=buttons,
            disable_web_page_preview=True,
        )
        await asyncio.to_thread(db.mark_signal_delivered, signal_id, sent.chat_id, sent.message_id)
    except Exception as exc:
        await asyncio.to_thread(db.fail_signal_delivery, signal_id, exc)
        log.exception("Group signal delivery failed for journal #%s", signal_id)


def _group_signal_eligible(quality, conditions):
    return (
        config.SIGNAL_QUALITY_ENABLED
        and quality["score"] >= config.MIN_SIGNAL_QUALITY_SCORE
        and quality["checks_passed"]
        and conditions.get("spread_ok", False)
        and conditions.get("price_ok", False)
        and conditions.get("stop_ok", False)
        and conditions.get("trade_allowed", False)
        and conditions.get("session_ok", False)
        and conditions.get("broker_hours_ok", False)
        and conditions.get("broker_preflight_ok", False)
    )


async def scan(context: ContextTypes.DEFAULT_TYPE):
    try:
        daily = await asyncio.to_thread(broker.daily_protection_cycle)
        if daily["created"] and not daily["locked"]:
            prefix = "Daily protection resumed for the new trading day" if daily.get("resumed") else "Daily protection started"
            await send(context, f"{prefix} ({daily['day']}): target "
                       f"{daily['guard']['target_amount']:.2f} {daily['currency']}; "
                       f"loss limit {config.MAX_DAILY_LOSS_PERCENT:.2f}%.")
        guard = daily["guard"]
        if daily["locked"]:
            context.bot_data["autotrade"] = False
            _pending_bucket(context, "trades").clear()
            await asyncio.to_thread(db.invalidate_pending_group_signals, "Daily protection lock")
            for action, ticket, detail in daily.get("events", []):
                if action == "CLOSE_STARTED":
                    await send(context, "Daily protection: closing bot-managed positions now.")
                elif action == "POSITION_CLOSED":
                    await send(context, f"Daily protection: MT5 confirmed {detail} #{ticket} closed.")
                elif action == "CLOSE_FAILED":
                    await send(context, f"Daily protection: could not confirm close for #{ticket}: {detail}. "
                               "Trading remains locked; another close attempt will run on a later scan.")
            notice_state = (daily["day"], bool(guard["profit_locked_at"]),
                            guard["close_status"], daily["positions"])
            if context.bot_data.get("daily_lock_notice") != notice_state:
                context.bot_data["daily_lock_notice"] = notice_state
                await send(context, f"JARVIS — {'DAILY PROFIT TARGET REACHED' if guard['profit_locked_at'] else 'DAILY LOSS LIMIT REACHED'}\n"
                           f"Starting Equity: {guard['start_equity']:.2f} {daily['currency']}\n"
                           f"Daily Target: {guard['target_percent']:.2f}% | Target Amount: "
                           f"{guard['target_amount']:.2f} {daily['currency']}\n"
                           f"Daily Net P/L: {guard['net_pnl']:+.2f} {daily['currency']}\n"
                           f"Trading Status: LOCKED\nBot-managed positions: {daily['positions']} "
                           f"remaining ({guard['close_status']}).")
            return
    except Exception as exc:
        log.exception("Daily protection check failed; scan stopped to prevent unguarded orders")
        message = str(exc)
        if context.bot_data.get("daily_guard_error") != message:
            context.bot_data["daily_guard_error"] = message
            await send(context, f"Daily protection is unavailable ({message}). Scanning and trading are paused "
                       "until the MT5 connection and daily guard can be verified.")
        return
    if not market_open():
        return
    try:
        intel_state = await asyncio.to_thread(intelligence.refresh)
        if intel_state.get("errors"):
            log.warning("Global news collection partial: %s", "; ".join(intel_state["errors"]))
    except Exception:
        log.exception("Global news refresh failed; signals continue with existing news/calendar gates")
    try:
        for message in await asyncio.to_thread(paper.update_positions):
            await send(context, message)
    except Exception:
        log.exception("Paper update failed")
    try:
        for message in await asyncio.to_thread(broker.closed_trade_notifications):
            await send(context, message)
            await send_group(context, message)
    except Exception:
        log.exception("MT5 closed trade check failed")
    for mode in config.MODES:
        for pair in config.PAIRS:
            try:
                s = await asyncio.to_thread(build_signal, pair, mode)
                # alert only when a setup first appears, once per candle
                if not s["trigger"]:
                    continue
                session = sessions.session_snapshot(pair)
                if not session["signals_allowed"]:
                    log.info("Skipped %s %s signal: %s", pair, mode, session["reason"])
                    continue
                if config.GROUP_SIGNAL_NOTIFICATIONS:
                    await _publish_group_signal(context, s)
                    continue
                if not db.save_signal(s):
                    continue
                if context.bot_data.get("autotrade"):
                    try:
                        conditions = await asyncio.to_thread(broker.signal_market_conditions, s)
                        quality = score_signal(s, spread_ratio=conditions["spread_ratio"],
                                               news_state=conditions["news_state"],
                                               max_spread_ratio=config.MAX_SPREAD_FRACTION_OF_STOP)
                        fundamental = intelligence.signal_filter(pair, s["direction"])
                        quality["score"] = max(0, quality["score"] - fundamental["penalty"])
                        if (not conditions["session_ok"] or not conditions["spread_ok"]
                                or not conditions["price_ok"] or not conditions["stop_ok"]
                                or not conditions["trade_allowed"] or not conditions["broker_hours_ok"]
                                or conditions["news_state"] in ("blocked", "unknown")
                                or not quality["checks_passed"]
                                or quality["score"] < config.MIN_SIGNAL_QUALITY_SCORE):
                            raise broker.Rejected(f"Live checks/quality blocked order ({quality['score']}/100).")
                        await send(context, signal_text(s) + f"\nQuality {quality['score']}/100")
                        await send(context, await asyncio.to_thread(broker.place_order, s))
                    except broker.Rejected as exc:
                        await send(context, f"No order for {pair}: {exc}")
                else:
                    try:
                        await _send_trade_approval(
                            lambda msg, reply_markup: context.bot.send_message(
                                config.TELEGRAM_USER_ID, msg, reply_markup=reply_markup,
                                disable_web_page_preview=True,
                            ),
                            context,
                            s,
                            note="New setup — tap Place demo order to approve:",
                        )
                    except broker.Rejected as exc:
                        await send(context, f"{signal_text(s)}\n\nOrder button skipped: {exc}")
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
    lines.append(await asyncio.to_thread(intelligence.daily_summary))
    await send(context, "\n".join(lines))


async def post_init(app):
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in (
        ("signal", "Current signal"), ("analyze", "Analysis with Gemini"), ("news", "News and events"),
        ("market", "Global market intelligence"),
        ("backtest", "Historical rule test"), ("qualitytest", "Quality filter comparison"),
        ("positions", "Paper trades"), ("history", "Bot-managed MT5 trade history"),
        ("daily", "Daily profit/loss protection status"),
        ("sessions", "Current market sessions and pair windows"),
        ("persona", "Switch Jarvis/Ultron"),
        ("status", "Bot status"), ("groupid", "Show this chat ID"),
        ("stop", "Stop auto trading"), ("help", "All commands"))])


def build_app():
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).post_init(post_init).build()
    for name, handler in (("start", start), ("help", help_command), ("signal", signal_command),
                          ("analyze", analyze), ("news", news_command), ("market", market_command),
                          ("backtest", backtest_command),
                          ("qualitytest", qualitytest_command),
                          ("paper", paper_command), ("positions", positions), ("history", history),
                          ("close", close),
                          ("trade", trade), ("autotrade", autotrade), ("account", account),
                          ("stop", stop), ("closeall", closeall), ("status", status),
                          ("daily", daily),
                          ("sessions", sessions_command),
                          ("groupid", groupid),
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
