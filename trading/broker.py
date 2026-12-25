"""MT5 order execution. DEMO ACCOUNTS ONLY, with hard risk limits."""
from datetime import datetime, timedelta, timezone
import math

import config
from market import mt5_client
from market import sessions
from research import news
from storage import db

MAGIC = 20261215


class Rejected(RuntimeError):
    """An order was not sent; the message says why."""


def lot_size(equity, risk_percent, loss_per_lot, minimum, maximum, step):
    """Lots that lose at most risk_percent of equity at the stop, or 0 if too small."""
    values = (equity, risk_percent, loss_per_lot, minimum, maximum, step)
    if not all(math.isfinite(value) for value in values):
        return 0.0
    if equity <= 0 or not 0 < risk_percent <= 100 or loss_per_lot <= 0 or step <= 0:
        return 0.0
    if minimum <= 0 or maximum < minimum:
        return 0.0
    lots = math.floor(equity * risk_percent / 100 / loss_per_lot / step + 1e-9) * step
    if lots < minimum:
        return 0.0
    return round(min(lots, maximum), 8)


def _order_preview_locked(mt5, account, signal, symbol):
    """Calculate an account-currency risk estimate using MT5's live symbol model."""
    session = sessions.session_snapshot(signal["pair"])
    if not session["signals_allowed"]:
        raise Rejected(session["reason"])
    info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
    if info is None or tick is None:
        raise Rejected(f"Missing live quote or symbol specification for {symbol}.")
    required_specs = (
        getattr(info, "point", None), getattr(info, "trade_tick_size", None),
        getattr(info, "trade_contract_size", None), getattr(info, "volume_min", None),
        getattr(info, "volume_max", None), getattr(info, "volume_step", None),
    )
    tick_value = getattr(info, "trade_tick_value", None)
    if tick_value is None or tick_value == 0:
        tick_value = getattr(info, "trade_tick_value_profit", None)
    numeric_specs = (*required_specs, tick_value, tick.ask, tick.bid, account.equity)
    if not all(isinstance(value, (int, float)) and math.isfinite(value) for value in numeric_specs):
        raise Rejected(f"Invalid or unavailable tick, contract, volume, or equity specification for {symbol}.")
    if (info.point <= 0 or info.trade_tick_size <= 0 or info.trade_contract_size <= 0
            or tick_value <= 0 or info.volume_min <= 0 or info.volume_step <= 0
            or info.volume_max < info.volume_min or account.equity <= 0
            or tick.ask <= 0 or tick.bid <= 0):
        raise Rejected(f"Invalid tick value, contract size, volume range, price, or equity for {symbol}.")
    if signal["direction"] not in ("BUY", "SELL"):
        raise Rejected("No BUY or SELL setup right now.")
    distance = signal.get("stop_distance")
    reward_risk = signal.get("reward_risk")
    signal_close = signal.get("close")
    if not all(isinstance(value, (int, float)) and math.isfinite(value) and value > 0
               for value in (distance, reward_risk, signal_close)):
        raise Rejected("Signal has invalid stop distance, entry price, or reward/risk values.")

    buy = signal["direction"] == "BUY"
    sign = 1 if buy else -1
    price = tick.ask if buy else tick.bid
    spread = tick.ask - tick.bid
    if spread < 0 or spread > distance * config.MAX_SPREAD_FRACTION_OF_STOP:
        raise Rejected("Spread is too wide for this stop.")
    if signal.get("manual"):
        preview_price = signal.get("preview_price")
        if preview_price is not None and (not math.isfinite(preview_price)
                                          or abs(price - preview_price) > distance * 0.5):
            raise Rejected("Price has moved too far from the manual preview. Skipped.")
    elif abs(price - signal_close) > distance * 0.3:
        raise Rejected("Price has moved too far from the signal. Skipped.")
    if distance <= info.trade_stops_level * info.point:
        raise Rejected("Stop is closer than the broker allows.")

    digits = getattr(info, "digits", None)
    if not isinstance(digits, int) or digits < 0:
        raise Rejected(f"Invalid price precision for {symbol}.")
    stop = round(price - sign * distance, digits)
    target = round(price + sign * distance * reward_risk, digits)
    if not (math.isfinite(stop) and math.isfinite(target) and stop > 0 and target > 0
            and (stop < price < target if buy else target < price < stop)):
        raise Rejected("Calculated stop loss or take profit is invalid for the trade direction.")

    order_type = mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL
    loss_per_lot = mt5.order_calc_profit(order_type, symbol, 1.0, price, stop)
    if loss_per_lot is None or not math.isfinite(loss_per_lot) or loss_per_lot >= 0:
        raise Rejected(f"MT5 could not calculate a valid stop loss in account currency for {symbol}.")
    sizing_equity = min(account.equity, config.SIZING_EQUITY_CAP)
    risk_budget = sizing_equity * config.RISK_PERCENT / 100
    lots = lot_size(sizing_equity, config.RISK_PERCENT, abs(loss_per_lot),
                    info.volume_min, info.volume_max, info.volume_step)
    if not lots:
        minimum_loss = abs(loss_per_lot) * info.volume_min
        raise Rejected(
            f"Minimum lot risks {minimum_loss:.2f} {getattr(account, 'currency', 'account currency')}, above the "
            f"{risk_budget:.2f} {getattr(account, 'currency', 'account currency')} limit. No order was sent."
        )
    step_units = lots / info.volume_step
    if (lots < info.volume_min - 1e-9 or lots > info.volume_max + 1e-9
            or abs(step_units - round(step_units)) > 1e-7):
        raise Rejected(f"Calculated volume violates broker min/max/step for {symbol}.")
    loss_at_stop = mt5.order_calc_profit(order_type, symbol, lots, price, stop)
    if loss_at_stop is None or not math.isfinite(loss_at_stop) or loss_at_stop >= 0:
        raise Rejected(f"MT5 returned an invalid estimated loss for {lots} lots of {symbol}.")
    estimated_loss = abs(loss_at_stop)
    if estimated_loss > risk_budget + max(1e-9, risk_budget * 1e-6):
        raise Rejected("Calculated volume exceeds the permitted risk after broker rounding.")
    broker_hours = sessions.broker_symbol_hours(mt5, symbol)
    if broker_hours["verified"] and not broker_hours["open"]:
        raise Rejected(broker_hours["reason"])
    request = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": lots,
               "type": order_type, "price": price, "sl": stop, "tp": target,
               "deviation": 20, "magic": MAGIC, "comment": f"forexai {signal.get('mode', 'scalp')}",
               "type_time": mt5.ORDER_TIME_GTC, "type_filling": _filling(mt5, info)}
    _validate_order(mt5, request)
    return {
        "symbol": symbol, "price": price, "stop_loss": stop, "take_profit": target,
        "lots": lots, "risk_budget": risk_budget, "estimated_loss": estimated_loss,
        "account_currency": getattr(account, "currency", "account currency"),
        "broker_hours_verified": broker_hours["verified"],
        "broker_hours_status": broker_hours["reason"],
    }


def preview_order(signal):
    """Return a risk preview without sending an order; execution recalculates it."""
    if not config.ALLOW_DEMO_TRADING or config.DATA_SOURCE != "mt5":
        raise Rejected("Order preview needs ALLOW_DEMO_TRADING=true and DATA_SOURCE=mt5.")
    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        terminal = mt5.terminal_info()
        if not terminal or not terminal.trade_allowed:
            raise Rejected("Turn on the 'Algo Trading' button in MT5.")
        preview = _order_preview_locked(mt5, account, signal, mt5_client.broker_symbol(signal["pair"]))
    return preview


def _demo_account(mt5):
    account = mt5.account_info()
    if account is None:
        raise Rejected("MT5 is not logged in.")
    if account.trade_mode != mt5.ACCOUNT_TRADE_MODE_DEMO:
        raise Rejected("This is not a demo account. The bot refuses to trade on it.")
    return account


def _bot_positions(mt5):
    positions = mt5.positions_get()
    if positions is None:
        raise Rejected(f"Cannot read open positions: {mt5.last_error()}")
    return [p for p in positions if p.magic == MAGIC]


def signal_market_conditions(signal):
    """Return live spread, price-drift and news checks for a signal preview."""
    if config.DATA_SOURCE != "mt5":
        raise Rejected("Group trade approvals need DATA_SOURCE=mt5 to verify live spread.")
    mt5 = mt5_client.connect()
    symbol = mt5_client.broker_symbol(signal["pair"])
    with mt5_client.LOCK:
        _demo_account(mt5)
        info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
        if info is None or tick is None or info.point <= 0 or tick.ask <= 0 or tick.bid <= 0:
            raise Rejected("Cannot verify a live quote and spread for this signal.")
        terminal = mt5.terminal_info()
        spread_ratio = (tick.ask - tick.bid) / signal["stop_distance"]
        current_price = tick.ask if signal["direction"] == "BUY" else tick.bid
        price_ok = abs(current_price - signal["close"]) <= signal["stop_distance"] * 0.3
        stop_ok = signal["stop_distance"] > info.trade_stops_level * info.point
        session = sessions.session_snapshot(signal["pair"])
        broker_hours = sessions.broker_symbol_hours(mt5, symbol)

    news_state, news_title = "unknown", ""
    try:
        now = datetime.now(timezone.utc)
        relevant = news.events_for(signal["pair"], hours_ahead=24)
        blocked = news.blackout(signal["pair"], config.NEWS_BLACKOUT_MINUTES,
                                events=relevant, now=now,
                                post_minutes=config.NEWS_POST_EVENT_BLACKOUT_MINUTES)
        upcoming = [event for event in relevant if event["time"] >= now]
        nearest = min(upcoming, key=lambda event: event["time"], default=None)
        if blocked:
            news_title = blocked["title"]
            news_state = "blocked"
        elif nearest is None:
            news_state = "clear"
        else:
            minutes = (nearest["time"] - now).total_seconds() / 60
            news_title = nearest["title"]
            news_state = "blocked" if minutes <= config.NEWS_BLACKOUT_MINUTES else ("upcoming" if minutes <= 60 else "clear")
    except news.NewsError:
        news_state = "unknown"
    session_ok = session["signals_allowed"]
    broker_check_ok = broker_hours["verified"] and broker_hours["open"]
    return {"spread_ratio": spread_ratio, "spread_ok": spread_ratio <= config.MAX_SPREAD_FRACTION_OF_STOP,
            "spread_points": round((tick.ask - tick.bid) / info.point), "price_ok": price_ok,
            "stop_ok": stop_ok, "trade_allowed": bool(terminal and terminal.trade_allowed),
            "current_price": current_price, "news_state": news_state, "news_title": news_title,
            "session_ok": session_ok, "session_reason": session["reason"],
            "active_sessions": session["active_sessions"],
            "preferred_sessions": session["preferred_sessions"],
            "broker_hours_ok": broker_check_ok, "broker_hours_reason": broker_hours["reason"]}


def _ensure_day_baseline(mt5, account, symbol=None):
    """Recover today's 00:00 UTC balance from MT5 deal history if bot started late."""
    try:
        return db.start_of_day_equity(account.equity)
    except RuntimeError as exc:
        history_fn = getattr(mt5, "history_deals_get", None)
        if history_fn is None:
            raise Rejected(str(exc)) from exc
        now_utc = datetime.now(timezone.utc)
        _, day_start, _ = db.trading_day_window(now_utc)
        midnight_utc = datetime.fromisoformat(day_start)
        deals = history_fn(midnight_utc - timedelta(days=1), now_utc + timedelta(days=1))
        if deals is None:
            raise Rejected(f"Cannot verify daily equity baseline: {mt5.last_error()}") from exc
        offset_sec = 0
        if symbol:
            tick = mt5.symbol_info_tick(symbol)
            tick_time = getattr(tick, "time", None) if tick is not None else None
            if isinstance(tick_time, (int, float)) and tick_time > 0:
                offset_sec = round((tick_time - now_utc.timestamp()) / 1800) * 1800
        cutoff = midnight_utc.timestamp() + offset_sec
        trade_types = (getattr(mt5, "DEAL_TYPE_BUY", 0), getattr(mt5, "DEAL_TYPE_SELL", 1))
        realized_today = sum(d.profit + getattr(d, "commission", 0.0) + getattr(d, "swap", 0.0) + getattr(d, "fee", 0.0)
                             for d in deals if d.time >= cutoff and d.type in trade_types)
        return db.set_day_equity_if_missing(getattr(account, "balance", account.equity) - realized_today)


def daily_protection_cycle():
    """Persist daily P/L and lock/close bot positions when a limit is reached."""
    if config.DATA_SOURCE != "mt5":
        raise Rejected("Daily account protection needs DATA_SOURCE=mt5.")
    mt5 = mt5_client.connect()
    day, start_utc, end_utc = db.trading_day_window()
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        positions = _bot_positions(mt5)
        guard = db.get_daily_guard(day)
        created = False
        if guard is None:
            baseline = _ensure_day_baseline(mt5, account)
            guard, created = db.create_daily_guard(day, baseline, config.DAILY_PROFIT_TARGET_PERCENT)

        previous = db.latest_daily_guard(before_day=day)
        resumed = bool(created and previous and (previous["profit_locked_at"] or previous["loss_locked_at"])
                       and previous["close_status"] == "CLOSED")
        if (previous
                and (previous["profit_locked_at"] or previous["loss_locked_at"])
                and previous["close_status"] != "CLOSED"):
            db.lock_daily_guard(day, "LOSS", "Prior-day protection close is unresolved")

        history_fn = getattr(mt5, "history_deals_get", None)
        if history_fn is None:
            raise Rejected("MT5 deal history is unavailable; daily protection cannot verify P/L.")
        start, end = datetime.fromisoformat(start_utc), datetime.fromisoformat(end_utc)
        realized, seen = 0.0, set()
        for row in db.bot_order_tickets():
            if not row["ticket"]:
                continue
            deals = history_fn(position=row["ticket"])
            if deals is None:
                raise Rejected(f"Cannot read MT5 deal history for bot ticket #{row['ticket']}.")
            for deal in deals:
                stamp = datetime.fromtimestamp(deal.time, timezone.utc)
                key = getattr(deal, "ticket", (row["ticket"], deal.time, deal.price, deal.volume))
                if start <= stamp < end and key not in seen:
                    seen.add(key)
                    realized += sum(float(getattr(deal, name, 0.0) or 0.0)
                                    for name in ("profit", "commission", "swap", "fee"))
        floating = sum(float(getattr(p, "profit", 0.0) or 0.0)
                       + float(getattr(p, "swap", 0.0) or 0.0)
                       + float(getattr(p, "commission", 0.0) or 0.0) for p in positions)
        guard = db.update_daily_pnl(day, realized, floating)
        if (config.DAILY_PROFIT_LOCK_ENABLED and not guard["profit_locked_at"]
                and guard["net_pnl"] >= guard["target_amount"]):
            db.lock_daily_guard(day, "PROFIT", f"net_pnl={guard['net_pnl']:.2f}")
        loss_floor = guard["start_equity"] * (1 - config.MAX_DAILY_LOSS_PERCENT / 100)
        if not guard["loss_locked_at"] and account.equity <= loss_floor:
            db.lock_daily_guard(day, "LOSS", f"equity={account.equity:.2f};floor={loss_floor:.2f}")
        guard = db.get_daily_guard(day)
        locked = bool(guard["profit_locked_at"] or guard["loss_locked_at"])
        errors = []
        events = []
        if locked and positions:
            db.set_daily_close_status(day, "CLOSING", "Automatic close attempt", True)
            events.append(("CLOSE_STARTED", 0, "Automatic close attempt started"))
            for position in positions:
                try:
                    ok, reason = _close_position(mt5, position)
                    remaining_for_ticket = any(p.ticket == position.ticket for p in _bot_positions(mt5))
                    if ok and not remaining_for_ticket:
                        events.append(("POSITION_CLOSED", position.ticket, position.symbol))
                    else:
                        detail = reason if not ok else "MT5 still reports the position open after close request"
                        errors.append(f"#{position.ticket}: {detail}")
                        events.append(("CLOSE_FAILED", position.ticket, detail))
                except Exception as exc:
                    errors.append(f"#{position.ticket}: {exc}")
                    events.append(("CLOSE_FAILED", position.ticket, str(exc)))
        remaining = _bot_positions(mt5)
        if locked:
            detail = "; ".join(errors) if errors else (f"{len(remaining)} position(s) remain" if remaining else "All bot positions confirmed closed")
            db.set_daily_close_status(day, "CLOSE_FAILED" if errors or remaining else "CLOSED", detail)
        return {"day": day, "guard": db.get_daily_guard(day), "equity": account.equity,
                "currency": account.currency, "positions": len(remaining), "created": created,
                "locked": locked, "events": events, "resumed": resumed}


def check_day_limits(equity):
    try:
        start = db.start_of_day_equity(equity)
    except RuntimeError as exc:
        raise Rejected(str(exc)) from exc
    if equity <= start * (1 - config.MAX_DAILY_LOSS_PERCENT / 100):
        raise Rejected("Daily loss limit reached. No more trades today.")
    if db.orders_today() >= config.MAX_TRADES_PER_DAY:
        raise Rejected("Maximum trades per day reached.")


def _validate_order(mt5, request):
    checker = getattr(mt5, "order_check", None)
    if not callable(checker):
        raise Rejected("MT5 order_check is unavailable; broker trading hours and request cannot be verified.")
    result = checker(request)
    if result is None:
        raise Rejected(f"MT5 order check failed: {mt5.last_error()}")
    if result.retcode != 0:
        reason = getattr(result, "comment", "") or "No broker explanation"
        raise Rejected(f"MT5 order check rejected the request: {reason} (code {result.retcode}).")
    return result


def place_order(signal):
    if not config.ALLOW_DEMO_TRADING:
        raise Rejected("Trading is off. Set ALLOW_DEMO_TRADING=true in .env.")
    if config.DATA_SOURCE != "mt5":
        raise Rejected("Trading needs DATA_SOURCE=mt5.")
    if signal["direction"] not in ("BUY", "SELL"):
        raise Rejected("No BUY or SELL setup right now.")
    protection = daily_protection_cycle()
    if protection["locked"]:
        raise Rejected("Daily protection is locked. No more orders today.")
    pair = signal["pair"]
    try:
        event = news.blackout(pair, config.NEWS_BLACKOUT_MINUTES)
    except news.NewsError as exc:
        raise Rejected(f"{exc}. No order without the news check.") from exc
    if event:
        raise Rejected(f"High-impact news nearby: {event['currency']} {event['title']}.")
    mt5 = mt5_client.connect()
    symbol = mt5_client.broker_symbol(pair)
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        terminal = mt5.terminal_info()
        if not terminal or not terminal.trade_allowed:
            raise Rejected("Turn on the 'Algo Trading' button in MT5.")
        day, _, _ = db.trading_day_window()
        daily = db.get_daily_guard(day)
        if daily and (daily["profit_locked_at"] or daily["loss_locked_at"]):
            raise Rejected("Daily protection is locked. No more orders today.")
        _ensure_day_baseline(mt5, account, symbol=symbol)
        check_day_limits(account.equity)
        positions = _bot_positions(mt5)
        if len(positions) >= config.MAX_OPEN_TRADES:
            raise Rejected("Maximum open trades reached.")
        if any(p.symbol == symbol for p in positions):
            raise Rejected(f"There is already an open trade on {symbol}.")
        preview = _order_preview_locked(mt5, account, signal, symbol)
        info = mt5.symbol_info(symbol)
        price, stop, target, lots = (preview[k] for k in ("price", "stop_loss", "take_profit", "lots"))
        order_type = mt5.ORDER_TYPE_BUY if signal["direction"] == "BUY" else mt5.ORDER_TYPE_SELL
        request = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": lots,
                   "type": order_type, "price": price, "sl": stop, "tp": target,
                   "deviation": 20, "magic": MAGIC, "comment": f"forexai {signal['mode']}",
                   "type_time": mt5.ORDER_TIME_GTC, "type_filling": _filling(mt5, info)}
        _validate_order(mt5, request)
        result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        reason = mt5.last_error() if result is None else f"{result.retcode} {result.comment}"
        raise Rejected(f"Broker rejected the order: {reason}")
    db.save_order(pair, signal["direction"], lots, price, stop, target, result.order,
                  signal.get("signal_id"), preview["estimated_loss"])
    signal["mt5_ticket"] = result.order
    return f"DEMO {signal['direction']} {lots} {symbol} @ {price}\nSL {stop}  TP {target} | ticket #{result.order}"


def _filling(mt5, info):
    """Select a filling policy supported by the symbol and execution mode."""
    if info.filling_mode & 1:
        return mt5.ORDER_FILLING_FOK

    if info.filling_mode & 2:
        return mt5.ORDER_FILLING_IOC

    execution = getattr(info, "trade_exemode", None)

    if execution is None:
        raise Rejected("Cannot determine symbol execution mode. Order rejected.")

    if execution != mt5.SYMBOL_TRADE_EXECUTION_MARKET:
        return mt5.ORDER_FILLING_RETURN

    raise Rejected(
        "No supported FOK or IOC filling mode for this Market Execution symbol."
    )


def _position_dict(mt5, p):
    return {
        "ticket": p.ticket,
        "symbol": p.symbol,
        "side": "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL",
        "volume": p.volume,
        "price_open": getattr(p, "price_open", 0.0),
        "sl": getattr(p, "sl", 0.0),
        "tp": getattr(p, "tp", 0.0),
        "profit": p.profit,
    }


def account_snapshot():
    """Return (summary_text, open_bot_positions_list) for demo accounts."""
    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        positions = [_position_dict(mt5, p) for p in _bot_positions(mt5)]
        lines = [f"Demo balance {account.balance:.2f}, equity {account.equity:.2f} {account.currency}"]
        lines += [
            f"#{p['ticket']} {p['symbol']} {p['side']} {p['volume']:.2f} P/L {p['profit']:+.2f}"
            for p in positions
        ] or ["No open bot trades."]
    return "\n".join(lines), positions


def account_report():
    text, _ = account_snapshot()
    return text


def readiness_report():
    """Summarize MT5 trading readiness, spreads, daily baseline, and news blackouts."""
    lines = [f"ALLOW_DEMO_TRADING: {config.ALLOW_DEMO_TRADING}"]
    if config.DATA_SOURCE != "mt5":
        lines.append(f"MT5 readiness: skipped (DATA_SOURCE={config.DATA_SOURCE})")
        return "\n".join(lines)

    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        terminal = mt5.terminal_info()
        algo = bool(terminal and terminal.trade_allowed)
        connected = bool(terminal and terminal.connected)
        baseline = db.today_baseline()
        baseline_str = f"{baseline:.2f}" if baseline is not None else "auto on first trade"
        lines.append(
            f"MT5: {'connected' if connected else 'disconnected'} | "
            f"Algo Trading: {'ON' if algo else 'OFF'} | Demo #{account.login}"
        )
        lines.append(
            f"Day baseline: {baseline_str} | Trades today: {db.orders_today()}/{config.MAX_TRADES_PER_DAY}"
        )
        spreads = []
        for pair in config.PAIRS:
            sym = mt5_client.broker_symbol(pair)
            tick = mt5.symbol_info_tick(sym)
            info = mt5.symbol_info(sym)
            if tick is not None and info is not None and info.point > 0:
                pts = round((tick.ask - tick.bid) / info.point)
                spreads.append(f"{pair} {pts}pts")
        if spreads:
            lines.append("Spreads: " + ", ".join(spreads))

    blackouts = []
    for pair in config.PAIRS:
        try:
            event = news.blackout(pair, config.NEWS_BLACKOUT_MINUTES)
            if event:
                blackouts.append(f"{pair} ({event['currency']} {event['title']})")
        except news.NewsError as exc:
            blackouts.append(f"{pair} (calendar error: {exc})")
    lines.append("News blackout: " + (", ".join(blackouts) if blackouts else "none"))
    return "\n".join(lines)


def _close_position(mt5, p):
    if p.type not in (mt5.ORDER_TYPE_BUY, mt5.ORDER_TYPE_SELL):
        return False, "Unsupported position type."
    if not math.isfinite(p.volume) or p.volume <= 0:
        return False, "Invalid volume."

    tick = mt5.symbol_info_tick(p.symbol)
    info = mt5.symbol_info(p.symbol)
    if tick is None or info is None:
        return False, "Missing tick or symbol info."

    buy = p.type == mt5.ORDER_TYPE_BUY
    price = tick.bid if buy else tick.ask
    if not math.isfinite(price) or price <= 0:
        return False, "Invalid market price."

    request = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": p.ticket,
        "symbol": p.symbol,
        "volume": p.volume,
        "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY,
        "price": price,
        "deviation": 30,
        "magic": MAGIC,
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": _filling(mt5, info),
    }

    _validate_order(mt5, request)
    result = mt5.order_send(request)
    if result is not None and result.retcode == mt5.TRADE_RETCODE_DONE:
        return True, ""
    reason = mt5.last_error() if result is None else f"{result.retcode} {result.comment}"
    return False, str(reason)


def close_ticket(ticket):
    """Close one open bot demo position by MT5 ticket."""
    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        _demo_account(mt5)
        if not mt5.terminal_info().trade_allowed:
            raise Rejected("Turn on the 'Algo Trading' button in MT5.")
        pos = next((p for p in _bot_positions(mt5) if p.ticket == ticket), None)
        if pos is None:
            raise Rejected(f"Position #{ticket} is no longer open.")
        ok, err = _close_position(mt5, pos)
        if not ok:
            raise Rejected(f"Failed to close #{ticket}: {err}")
        return f"Closed {pos.symbol} #{ticket} (P/L {pos.profit:+.2f})."


def move_to_breakeven(ticket):
    """Move stop loss to entry price for a profitable bot demo position."""
    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        _demo_account(mt5)
        if not mt5.terminal_info().trade_allowed:
            raise Rejected("Turn on the 'Algo Trading' button in MT5.")
        pos = next((p for p in _bot_positions(mt5) if p.ticket == ticket), None)
        if pos is None:
            raise Rejected(f"Position #{ticket} is no longer open.")
        if pos.profit <= 0:
            raise Rejected(f"Position #{ticket} is not in profit yet ({pos.profit:+.2f}).")

        info = mt5.symbol_info(pos.symbol)
        tick = mt5.symbol_info_tick(pos.symbol)
        if info is None or tick is None:
            raise Rejected(f"Missing live quote for {pos.symbol}.")

        entry = round(pos.price_open, info.digits)
        buy = pos.type == mt5.ORDER_TYPE_BUY
        if buy and pos.sl >= entry and pos.sl > 0:
            raise Rejected(f"#{ticket} SL is already at or above breakeven ({pos.sl}).")
        if (not buy) and pos.sl <= entry and pos.sl > 0:
            raise Rejected(f"#{ticket} SL is already at or below breakeven ({pos.sl}).")

        min_dist = info.trade_stops_level * info.point
        current = tick.bid if buy else tick.ask
        if (buy and current - entry <= min_dist) or ((not buy) and entry - current <= min_dist):
            raise Rejected("Price is too close to entry for the broker stops level.")

        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": pos.ticket,
            "symbol": pos.symbol,
            "sl": entry,
            "tp": pos.tp,
            "magic": MAGIC,
        }
        _validate_order(mt5, request)
        result = mt5.order_send(request)
        if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
            reason = mt5.last_error() if result is None else f"{result.retcode} {result.comment}"
            raise Rejected(f"Failed to move SL on #{ticket}: {reason}")
        return f"Moved SL to breakeven ({entry}) on {pos.symbol} #{ticket}."


def closed_trade_notifications():
    """Detect closed MT5 bot orders and return formatted Telegram messages once each."""
    if config.DATA_SOURCE != "mt5":
        return []
    tracked = db.open_order_tickets()
    if not tracked:
        return []

    mt5 = mt5_client.connect()
    messages = []
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        open_ids = {
            p.ticket for p in _bot_positions(mt5)
        } | {
            getattr(p, "identifier", p.ticket) for p in _bot_positions(mt5)
        }
        history_fn = getattr(mt5, "history_deals_get", None)
        out_entries = (
            getattr(mt5, "DEAL_ENTRY_OUT", 1),
            getattr(mt5, "DEAL_ENTRY_OUT_BY", 3),
        )
        for row in tracked:
            ticket = row["ticket"]
            if ticket in open_ids:
                continue
            deals = history_fn(position=ticket) if history_fn else ()
            if deals is None:
                continue
            closing = [d for d in deals if getattr(d, "entry", None) in out_entries]
            if not closing:
                if deals:
                    # Has entry deal but no closing deal yet; skip until settled.
                    continue
                db.mark_order_notified(row["id"])
                continue
            pnl = sum(
                d.profit + getattr(d, "commission", 0.0) + getattr(d, "swap", 0.0) + getattr(d, "fee", 0.0)
                for d in closing
            )
            exit_price = closing[-1].price
            db.mark_order_notified(row["id"], pnl, exit_price)
            messages.append(
                f"Demo trade closed: {row['pair']} {row['direction']} #{ticket}\n"
                f"Volume {row['lots']} | Entry {row['price']} | Exit {exit_price}\n"
                f"P/L {pnl:+.2f} {account.currency}\n"
                f"Balance {account.balance:.2f} {account.currency}"
            )
    return messages


def close_all():
    """Close every trade this bot opened (demo only)."""
    mt5 = mt5_client.connect()
    closed, failed = 0, 0

    with mt5_client.LOCK:
        _demo_account(mt5)

        for p in _bot_positions(mt5):
            try:
                ok, _ = _close_position(mt5, p)
                if ok:
                    closed += 1
                else:
                    failed += 1
            except Exception:
                failed += 1

    return f"Closed {closed} trade(s)." + (
        f" FAILED to close {failed}: check MT5 now." if failed else ""
    )
