"""MT5 order execution. DEMO ACCOUNTS ONLY, with hard risk limits."""
import math

import config
from market import mt5_client
from research import news
from storage import db

MAGIC = 20261215


class Rejected(RuntimeError):
    """An order was not sent; the message says why."""


def lot_size(equity, risk_percent, loss_per_lot, minimum, maximum, step):
    """Lots that lose at most risk_percent of equity at the stop, or 0 if too small."""
    if loss_per_lot <= 0 or step <= 0:
        return 0.0
    lots = math.floor(equity * risk_percent / 100 / loss_per_lot / step + 1e-9) * step
    if lots < minimum:
        return 0.0
    return round(min(lots, maximum), 8)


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
    """Reject an order if MT5's pre-trade check does not pass."""
    result = mt5.order_check(request)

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
        if not mt5.terminal_info().trade_allowed:
            raise Rejected("Turn on the 'Algo Trading' button in MT5.")
        check_day_limits(account.equity)
        positions = _bot_positions(mt5)
        if len(positions) >= config.MAX_OPEN_TRADES:
            raise Rejected("Maximum open trades reached.")
        if any(p.symbol == symbol for p in positions):
            raise Rejected(f"There is already an open trade on {symbol}.")

        info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
        if info is None or tick is None or tick.ask <= 0 or tick.bid <= 0:
            raise Rejected(f"No live price for {symbol}. The market may be closed.")
        buy = signal["direction"] == "BUY"
        sign = 1 if buy else -1
        price = tick.ask if buy else tick.bid
        distance = signal["stop_distance"]
        if tick.ask - tick.bid > distance * config.MAX_SPREAD_FRACTION_OF_STOP:
            raise Rejected("Spread is too wide for this stop.")
        if abs(price - signal["close"]) > distance * 0.3:
            raise Rejected("Price has moved too far from the signal. Skipped.")
        if distance <= info.trade_stops_level * info.point:
            raise Rejected("Stop is closer than the broker allows.")
        stop = round(price - sign * distance, info.digits)
        target = round(price + sign * distance * signal["reward_risk"], info.digits)

        order_type = mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL
        loss = mt5.order_calc_profit(order_type, symbol, 1.0, price, stop)
        if loss is None:
            raise Rejected(f"MT5 cannot calculate the risk: {mt5.last_error()}")
        lots = lot_size(account.equity, config.RISK_PERCENT, abs(loss),
                        info.volume_min, info.volume_max, info.volume_step)
        if not lots:
            raise Rejected("Balance is too small for the minimum lot at your risk setting.")

        request = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": lots,
                   "type": order_type, "price": price, "sl": stop, "tp": target,
                   "deviation": 20, "magic": MAGIC, "comment": f"forexai {signal['mode']}",
                   "type_time": mt5.ORDER_TIME_GTC, "type_filling": _filling(mt5, info)}
        _validate_order(mt5, request)
        result = mt5.order_send(request)
    if result is None or result.retcode != mt5.TRADE_RETCODE_DONE:
        reason = mt5.last_error() if result is None else f"{result.retcode} {result.comment}"
        raise Rejected(f"Broker rejected the order: {reason}")
    db.save_order(pair, signal["direction"], lots, price, stop, target, result.order)
    return f"DEMO {signal['direction']} {lots} {symbol} @ {price}\nSL {stop}  TP {target}"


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


def account_report():
    mt5 = mt5_client.connect()
    with mt5_client.LOCK:
        account = _demo_account(mt5)
        lines = [f"Demo balance {account.balance:.2f}, equity {account.equity:.2f} {account.currency}"]
        lines += [f"{p.symbol} {'BUY' if p.type == mt5.ORDER_TYPE_BUY else 'SELL'} {p.volume} P/L {p.profit:+.2f}"
                  for p in _bot_positions(mt5)] or ["No open bot trades."]
    return "\n".join(lines)


def close_all():
    """Close every trade this bot opened (demo only)."""
    mt5 = mt5_client.connect()
    closed, failed = 0, 0

    with mt5_client.LOCK:
        _demo_account(mt5)

        for p in _bot_positions(mt5):
            try:
                if p.type not in (mt5.ORDER_TYPE_BUY, mt5.ORDER_TYPE_SELL):
                    failed += 1
                    continue

                if not math.isfinite(p.volume) or p.volume <= 0:
                    failed += 1
                    continue

                tick = mt5.symbol_info_tick(p.symbol)
                info = mt5.symbol_info(p.symbol)

                if tick is None or info is None:
                    failed += 1
                    continue

                buy = p.type == mt5.ORDER_TYPE_BUY
                price = tick.bid if buy else tick.ask

                if not math.isfinite(price) or price <= 0:
                    failed += 1
                    continue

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
                    closed += 1
                else:
                    failed += 1

            except Exception:
                failed += 1

    return f"Closed {closed} trade(s)." + (
        f" FAILED to close {failed}: check MT5 now." if failed else ""
    )
