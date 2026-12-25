from datetime import datetime, timedelta, timezone

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import telegram_bot.bot as telegram_bot


@pytest.fixture(autouse=True)
def mock_global_news_refresh(monkeypatch):
    monkeypatch.setattr(telegram_bot.intelligence, "refresh", lambda *args, **kwargs: {
        "at": None, "new": 0, "analyzed": 0, "errors": [], "sources_ok": [], "queries": 4,
    })

import numpy as np
import pandas as pd
from analysis.indicators import add_indicators
from analysis.strategy import MODES, build_manual_signal, evaluate
from ai import gemini
import main as app_main
from market.providers import closed_only, parse_twelvedata
import config
from research import news
from telegram_bot.bot import market_open
from tools.backtest import simulate
from trading import broker
from trading.broker import lot_size
from trading.paper import check_exit


def candles(n, minutes, drift=0.0001, seed=1):
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(drift, 0.0004, n))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"time": pd.date_range("2026-01-05", periods=n, freq=f"{minutes}min"),
                         "open": open_, "high": np.maximum(open_, close) + 0.0003,
                         "low": np.minimum(open_, close) - 0.0003, "close": close})


def test_rsi_extremes():
    up = candles(100, 5)
    up["close"] = np.arange(100) * 0.001 + 1
    assert add_indicators(up)["rsi"].iloc[-1] == 100
    flat = up.assign(close=1.0)
    assert add_indicators(flat)["rsi"].iloc[-1] == 50


def test_no_lookahead():
    """Adding future candles must not change past signals."""
    mode = MODES["scalp"]
    entry, trend = candles(900, 5), candles(300, 15, 0.0003, seed=2)
    full = evaluate(entry, trend, mode)
    cut = 600
    end = entry["time"].iloc[cut - 1] + pd.Timedelta(minutes=5)
    early = evaluate(entry.iloc[:cut], trend[trend["time"] + pd.Timedelta(minutes=15) <= end], mode)
    pd.testing.assert_series_equal(full["side"].iloc[:cut], early["side"])
    assert full["side"].abs().sum() > 0


def test_backtest_counts_stop_first():
    table = pd.DataFrame([
        {"open": 1.0, "high": 1.0, "low": 1.0, "trigger": True, "side": 1, "atr": 0.01},
        {"open": 1.0, "high": 1.1, "low": 0.9, "trigger": False, "side": 0, "atr": 0.01}])
    assert simulate(table, MODES["scalp"], 0.0) == [-1.0]


def test_lot_size():
    assert lot_size(10000, 0.5, 200, 0.01, 50, 0.01) == 0.25
    assert lot_size(100, 0.5, 200, 0.01, 50, 0.01) == 0.0  # never round up


@pytest.mark.parametrize(("equity", "expected"), [(10, 0.25), (20, 0.5), (50, 1.25)])
def test_small_account_lot_size_scales_with_equity(equity, expected):
    assert lot_size(equity, 0.25, 0.1, 0.01, 100, 0.01) == pytest.approx(expected)


def test_forming_candle_dropped():
    df = parse_twelvedata([{"datetime": "2026-01-05 10:05:00", "open": "1", "high": "1", "low": "1", "close": "1"},
                           {"datetime": "2026-01-05 10:00:00", "open": "1", "high": "1", "low": "1", "close": "1"}])
    assert len(closed_only(df, "5min", pd.Timestamp("2026-01-05 10:07"))) == 1


def test_news_blackout():
    now = datetime(2026, 1, 5, 12, tzinfo=timezone.utc)
    events = [{"title": "CPI", "currency": "USD", "time": now + timedelta(minutes=10)}]
    assert news.blackout("XAU/USD", 30, events, now)
    assert not news.blackout("EUR/GBP", 30, events, now)


def test_paper_exit_and_market_hours():
    position = {"direction": "SELL", "stop_loss": 1.2, "take_profit": 1.0}
    assert check_exit(position, candles(5, 5).assign(high=1.15, low=0.99)) == 1.0
    assert not market_open(datetime(2026, 1, 10, 12, tzinfo=timezone.utc))
    assert market_open(datetime(2026, 1, 6, 12, tzinfo=timezone.utc))


def make_callback(data, message_id=123):
    query = SimpleNamespace(
        data=data,
        message=SimpleNamespace(chat_id=10, message_id=message_id),
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
    )
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(user_data={}, bot_data={})
    return update, context


def test_expired_trade_confirmation_rejected(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    update, context = make_callback("trade:confirm:oldtoken")
    context.bot_data["pending_actions"] = {"trades": {
        "oldtoken": {
            "created_at": time.monotonic() - 121,
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }}

    asyncio.run(telegram_bot.confirm(update, context))

    assert "oldtoken" not in context.bot_data["pending_actions"]["trades"]
    update.callback_query.edit_message_reply_markup.assert_awaited_once()
    update.effective_message.reply_text.assert_awaited()


def test_trade_confirmation_can_only_be_used_once(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    placed = []
    monkeypatch.setattr(
        telegram_bot.broker,
        "place_order",
        lambda signal: placed.append(signal) or "Demo order placed."
    )

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)

    update, context = make_callback("trade:confirm:onetoken")
    context.bot_data["pending_actions"] = {"trades": {
        "onetoken": {
            "created_at": time.monotonic(),
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }}

    asyncio.run(telegram_bot.confirm(update, context))
    asyncio.run(telegram_bot.confirm(update, context))

    assert len(placed) == 1
    assert "onetoken" not in context.bot_data["pending_actions"]["trades"]


def test_wrong_message_trade_confirmation_rejected(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    update, context = make_callback("trade:confirm:wrongmessage", message_id=999)
    context.bot_data["pending_actions"] = {"trades": {
        "wrongmessage": {
            "created_at": time.monotonic(),
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }}

    asyncio.run(telegram_bot.confirm(update, context))

    assert "wrongmessage" in context.bot_data["pending_actions"]["trades"]
    update.effective_message.reply_text.assert_awaited()


def test_closeall_cancel_does_not_close_positions(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    closed = []
    monkeypatch.setattr(
        telegram_bot.broker,
        "close_all",
        lambda: closed.append(True)
    )

    update, context = make_callback("closeall:cancel:canceltoken")
    context.bot_data["pending_actions"] = {"closeall": {
        "canceltoken": {
            "created_at": time.monotonic(),
            "chat_id": 10,
            "message_id": 123,
        }
    }}

    asyncio.run(telegram_bot.confirm(update, context))

    assert closed == []
    assert "canceltoken" not in context.bot_data["pending_actions"]["closeall"]
    update.effective_message.reply_text.assert_awaited()

import pytest
from storage import db


def test_daily_equity_baseline_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db.config, "TRADING_TIMEZONE", "UTC")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T00:03:00+00:00")
    db.init()

    assert db.start_of_day_equity(10000.0) == 10000.0

    # Later calls must not reset the baseline.
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T15:00:00+00:00")
    assert db.start_of_day_equity(9500.0) == 10000.0


def test_daily_equity_baseline_rejects_late_initialization(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db.config, "TRADING_TIMEZONE", "UTC")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T00:06:00+00:00")
    db.init()

    with pytest.raises(RuntimeError, match="baseline"):
        db.start_of_day_equity(9500.0)


def test_daily_guard_persists_targets_locks_and_close_state(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "guard.db")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T12:00:00+00:00")
    db.init()
    guard, created = db.create_daily_guard("2026-12-16", 100.0, 0.5)
    assert created is True
    assert guard["target_amount"] == pytest.approx(0.5)
    assert db.create_daily_guard("2026-12-16", 200.0, 1.0)[1] is False
    assert db.update_daily_pnl("2026-12-16", 0.3, 0.2)["net_pnl"] == pytest.approx(0.5)
    assert db.lock_daily_guard("2026-12-16", "PROFIT", "target reached") is True
    assert db.lock_daily_guard("2026-12-16", "PROFIT", "duplicate") is False
    guard = db.set_daily_close_status("2026-12-16", "CLOSE_FAILED", "market unavailable", True)
    assert guard["profit_locked_at"]
    assert guard["close_status"] == "CLOSE_FAILED"
    assert guard["close_attempts"] == 1


def test_daily_profit_target_locks_when_bot_realized_pnl_reaches_target(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "guard-cycle.db")
    db.init()
    today = db.trading_day_window()[0]
    start, _, _ = db.trading_day_window()
    db.create_daily_guard(start, 100.0, 0.5)
    db.save_order("EUR/USD", "BUY", 0.01, 1.1, 1.09, 1.12, 123)
    deal_time = datetime.now(timezone.utc).timestamp()
    deal = SimpleNamespace(ticket=9, time=deal_time, price=1.11, volume=0.01,
                           profit=0.6, commission=-0.1, swap=0.0, fee=0.0)
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        account_info=lambda: SimpleNamespace(trade_mode=0, equity=100.0, currency="USD"),
        positions_get=lambda: [],
        history_deals_get=lambda **kwargs: [deal],
    )
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.config, "DAILY_PROFIT_TARGET_PERCENT", 0.5)
    monkeypatch.setattr(broker.config, "DAILY_PROFIT_LOCK_ENABLED", True)
    monkeypatch.setattr(broker.config, "MAX_DAILY_LOSS_PERCENT", 1.0)
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    result = broker.daily_protection_cycle()
    assert result["day"] == today
    assert result["locked"] is True
    assert result["guard"]["net_pnl"] == pytest.approx(0.5)
    assert result["guard"]["profit_locked_at"]
    assert result["guard"]["close_status"] == "CLOSED"


def test_mt5_order_check_rejects_invalid_order():
    fake_mt5 = SimpleNamespace(
        order_check=lambda request: SimpleNamespace(
            retcode=10016,
            comment="Invalid stops"
        )
    )

    request = {"symbol": "EURUSD", "volume": 0.01}

    with pytest.raises(broker.Rejected, match="Invalid stops"):
        broker._validate_order(fake_mt5, request)


def test_rejected_order_check_prevents_order_send(monkeypatch):
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        account_info=lambda: SimpleNamespace(trade_mode=0, equity=10000),
        terminal_info=lambda: SimpleNamespace(trade_allowed=True),
        positions_get=lambda: [],
        symbol_info=lambda symbol: SimpleNamespace(
            digits=5, filling_mode=1, point=0.00001,
            trade_stops_level=10,
            trade_tick_size=0.00001, trade_tick_value=1.0, trade_contract_size=100000,
            volume_min=0.01, volume_max=100, volume_step=0.01
        ),
        symbol_info_tick=lambda symbol: SimpleNamespace(ask=1.1001, bid=1.1000),
        order_calc_profit=lambda order_type, symbol, volume, price, stop: -100 * volume,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        ORDER_TIME_GTC=0,
        TRADE_ACTION_DEAL=1,
        TRADE_RETCODE_DONE=10009,
        order_check=lambda request: SimpleNamespace(
            retcode=10016, comment="Invalid stops"
        ),
    )

    sent = []
    fake_mt5.order_send = lambda request: sent.append(request)

    monkeypatch.setattr(broker.config, "ALLOW_DEMO_TRADING", True)
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.config, "NEWS_BLACKOUT_MINUTES", 30)
    monkeypatch.setattr(broker.config, "MAX_DAILY_LOSS_PERCENT", 5)
    monkeypatch.setattr(broker.config, "MAX_TRADES_PER_DAY", 10)
    monkeypatch.setattr(broker.config, "MAX_OPEN_TRADES", 5)
    monkeypatch.setattr(broker.config, "RISK_PERCENT", 0.5)
    monkeypatch.setattr(broker.config, "SIZING_EQUITY_CAP", 10000)
    monkeypatch.setattr(broker.config, "MAX_SPREAD_FRACTION_OF_STOP", 0.3)
    monkeypatch.setattr(broker.news, "blackout", lambda *args: None)
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    monkeypatch.setattr(broker.mt5_client, "broker_symbol", lambda pair: "EURUSD")
    monkeypatch.setattr(broker.db, "start_of_day_equity", lambda equity: equity)
    monkeypatch.setattr(broker.db, "orders_today", lambda: 0)
    monkeypatch.setattr(broker.db, "get_daily_guard", lambda day: None)
    monkeypatch.setattr(broker, "daily_protection_cycle", lambda: {"locked": False})
    monkeypatch.setattr(broker.sessions, "session_snapshot", lambda pair: {"signals_allowed": True, "reason": "active"})

    signal = {
        "pair": "EUR/USD",
        "direction": "BUY",
        "stop_distance": 0.002,
        "close": 1.1001,
        "reward_risk": 2,
        "mode": "scalp",
    }

    with pytest.raises(broker.Rejected, match="Invalid stops"):
        broker.place_order(signal)

    assert sent == []

def test_close_all_rejected_check_prevents_order_send(monkeypatch):
    position = SimpleNamespace(
        magic=broker.MAGIC,
        type=0,
        volume=0.01,
        symbol="EURUSD",
        ticket=12345,
    )

    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        ORDER_TIME_GTC=0,
        TRADE_ACTION_DEAL=1,
        account_info=lambda: SimpleNamespace(trade_mode=0),
        positions_get=lambda: [position],
        symbol_info_tick=lambda symbol: SimpleNamespace(
            bid=1.1000, ask=1.1001
        ),
        symbol_info=lambda symbol: SimpleNamespace(filling_mode=1),
        order_check=lambda request: SimpleNamespace(
            retcode=10016, comment="Invalid close request"
        ),
        order_send=lambda request: pytest.fail(
            "order_send must not run after a rejected order_check"
        ),
        last_error=lambda: "test error",
    )

    monkeypatch.setattr(
        broker.mt5_client, "connect", lambda: fake_mt5
    )

    result = broker.close_all()

    assert result == "Closed 0 trade(s). FAILED to close 1: check MT5 now."

def test_close_all_missing_tick_does_not_send_order(monkeypatch):
    position = SimpleNamespace(
        magic=broker.MAGIC,
        type=0,
        volume=0.01,
        symbol="EURUSD",
        ticket=12345,
    )

    sent = []

    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        account_info=lambda: SimpleNamespace(trade_mode=0),
        positions_get=lambda: [position],
        symbol_info_tick=lambda symbol: None,
        symbol_info=lambda symbol: SimpleNamespace(filling_mode=1),
        order_send=lambda request: sent.append(request),
    )

    monkeypatch.setattr(
        broker.mt5_client, "connect", lambda: fake_mt5
    )

    result = broker.close_all()

    assert sent == []
    assert "FAILED to close 1" in result


def test_filling_prefers_supported_fok():
    mt5 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
    )
    info = SimpleNamespace(filling_mode=1, trade_exemode=2)

    assert broker._filling(mt5, info) == 0


def test_filling_uses_ioc_when_fok_unavailable():
    mt5 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
    )
    info = SimpleNamespace(filling_mode=2, trade_exemode=2)

    assert broker._filling(mt5, info) == 1


def test_filling_return_allowed_for_non_market_execution():
    mt5 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
    )
    info = SimpleNamespace(filling_mode=0, trade_exemode=0)

    assert broker._filling(mt5, info) == 2


def test_filling_rejects_unsupported_market_execution():
    mt5 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
    )
    info = SimpleNamespace(filling_mode=0, trade_exemode=2)

    with pytest.raises(broker.Rejected, match="Market Execution"):
        broker._filling(mt5, info)


def test_filling_rejects_unknown_execution_mode():
    mt5 = SimpleNamespace(
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
    )
    info = SimpleNamespace(filling_mode=0)

    with pytest.raises(broker.Rejected, match="execution mode"):
        broker._filling(mt5, info)


def test_config_rejects_risk_above_limit(monkeypatch):
    monkeypatch.setattr(config, "RISK_PERCENT", 2.1)
    with pytest.raises(ValueError, match="RISK_PERCENT"):
        config.validate()


def test_config_rejects_zero_risk(monkeypatch):
    monkeypatch.setattr(config, "RISK_PERCENT", 0)
    with pytest.raises(ValueError, match="RISK_PERCENT"):
        config.validate()


def test_config_rejects_nan_risk(monkeypatch):
    monkeypatch.setattr(config, "RISK_PERCENT", float("nan"))
    with pytest.raises(ValueError, match="RISK_PERCENT"):
        config.validate()


def test_config_rejects_invalid_scan_interval(monkeypatch):
    monkeypatch.setattr(config, "SCAN_MINUTES", 0)
    with pytest.raises(ValueError, match="SCAN_MINUTES"):
        config.validate()


def test_config_rejects_infinite_daily_loss(monkeypatch):
    monkeypatch.setattr(config, "MAX_DAILY_LOSS_PERCENT", float("inf"))
    with pytest.raises(ValueError, match="MAX_DAILY_LOSS_PERCENT"):
        config.validate()


def test_config_rejects_infinite_spread_fraction(monkeypatch):
    monkeypatch.setattr(config, "MAX_SPREAD_FRACTION_OF_STOP", float("inf"))
    with pytest.raises(ValueError, match="MAX_SPREAD_FRACTION_OF_STOP"):
        config.validate()


def test_assistant_reply_uses_local_fallback_without_api_key(monkeypatch):
    monkeypatch.setattr(gemini.config, "GEMINI_API_KEY", "")
    reply_text = gemini.assistant_reply(
        "What is the trend on EUR/USD?",
        persona="ultron",
        context_summary="EUR/USD | SCALP | WAIT",
    )
    assert reply_text.startswith("ULTRON (local risk mode):")
    assert "EUR/USD | SCALP | WAIT" in reply_text


def test_assistant_reply_falls_back_on_gemini_error(monkeypatch):
    monkeypatch.setattr(gemini.config, "GEMINI_API_KEY", "dummy-key")
    monkeypatch.setattr(gemini, "ask", lambda prompt, system=gemini.SYSTEM: "(Gemini error 429. Check the API key, GEMINI_MODEL and quota.)")
    reply_text = gemini.assistant_reply(
        "Check gold",
        persona="jarvis",
        context_summary="XAU/USD | SWING | BUY",
    )
    assert reply_text.startswith("JARVIS (local mode):")
    assert "429" in reply_text


def test_assistant_reply_uses_selected_persona_system_prompt(monkeypatch):
    captured = {}
    monkeypatch.setattr(gemini.config, "GEMINI_API_KEY", "dummy-key")

    def fake_ask(prompt, system=gemini.SYSTEM):
        captured["prompt"] = prompt
        captured["system"] = system
        return "Summary OK."

    monkeypatch.setattr(gemini, "ask", fake_ask)
    out = gemini.assistant_reply("How does USD/JPY look?", persona="ultron", context_summary="USD/JPY context")
    assert out == "Summary OK."
    assert captured["system"] == gemini.PERSONAS["ultron"]
    assert "USD/JPY context" in captured["prompt"]


def test_persona_command_switches_between_jarvis_and_ultron(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(args=["ultron"], user_data={})

    asyncio.run(telegram_bot.persona_command(update, context))
    assert context.user_data["persona"] == "ultron"
    message.reply_text.assert_awaited_with("Assistant switched to ULTRON.", disable_web_page_preview=True)


def test_chat_rejects_unauthorized_user(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    message = SimpleNamespace(text="Jarvis check EURUSD", reply_text=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=999),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(user_data={}, bot_data={})

    asyncio.run(telegram_bot.chat(update, context))
    message.reply_text.assert_awaited_with("Not authorised.")


def test_chat_enforces_cooldown_and_detects_gold(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(telegram_bot.config, "PAIRS", ["EUR/USD", "XAU/USD"])
    assert telegram_bot._detect_pair("Hey Jarvis check gold price") == "XAU/USD"

    called = []

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot, "_build_assistant_context", lambda q, a: "ctx")
    monkeypatch.setattr(
        telegram_bot.gemini,
        "assistant_reply",
        lambda text, persona, summary: called.append((persona, summary)) or f"{persona}: ok",
    )

    message = SimpleNamespace(text="ultron check gold", reply_text=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(user_data={}, bot_data={})

    asyncio.run(telegram_bot.chat(update, context))
    assert called == [("ultron", "ctx")]

    # Second immediate message hits cooldown without calling Gemini again.
    asyncio.run(telegram_bot.chat(update, context))
    assert len(called) == 1
    assert "wait" in message.reply_text.call_args.args[0].lower()


def test_instance_lock_prevents_second_process(tmp_path):
    lock_file = tmp_path / "bot.lock"
    first = app_main.acquire_instance_lock(lock_file)
    try:
        with pytest.raises(SystemExit, match="already running"):
            app_main.acquire_instance_lock(lock_file)
    finally:
        first.close()

    reacquired = app_main.acquire_instance_lock(lock_file)
    reacquired.close()


def test_build_manual_signal_sets_atr_targets(monkeypatch):
    monkeypatch.setattr(
        "analysis.strategy.get_candles",
        lambda pair, tf: candles(120, 5 if tf == "5min" else 15, drift=0.0002),
    )
    buy_sig = build_manual_signal("EUR/USD", "buy", "scalp")
    assert buy_sig["direction"] == "BUY"
    assert buy_sig["manual"] is True
    assert buy_sig["stop_loss"] < buy_sig["close"] < buy_sig["take_profit"]

    sell_sig = build_manual_signal("EUR/USD", "sell", "scalp")
    assert sell_sig["direction"] == "SELL"
    assert sell_sig["take_profit"] < sell_sig["close"] < sell_sig["stop_loss"]


def test_trade_command_accepts_manual_buy_and_waits_for_approval(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(telegram_bot.config, "PAIRS", ["EUR/USD", "XAU/USD"])
    monkeypatch.setattr(telegram_bot.broker, "daily_protection_cycle", lambda: {"locked": False})
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda s: {
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active", "spread_ok": True, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "spread_ratio": 0.04,
    })
    monkeypatch.setattr(telegram_bot, "score_signal", lambda *args, **kwargs: {"score": 100, "checks_passed": True})
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda s: {"lots": 0.01, "estimated_loss": 0.25, "account_currency": "USD", "risk_budget": 0.25})

    sample_sig = {
        "pair": "EUR/USD", "mode": "scalp", "direction": "BUY", "trigger": False,
        "manual": True, "candle_time": "2026-12-21 10:00:00", "entry_tf": "5min",
        "trend_tf": "15min", "trend": "mixed", "reward_risk": 1.5, "close": 1.1000,
        "rsi": 48.0, "atr": 0.0010, "support": 1.0980, "resistance": 1.1020,
        "stop_distance": 0.0015, "stop_loss": 1.0985, "take_profit": 1.10225,
    }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    placed = []
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot, "build_manual_signal", lambda pair, direction, mode: sample_sig)
    monkeypatch.setattr(telegram_bot.broker, "place_order", lambda sig: placed.append(sig))

    sent_msg = SimpleNamespace(chat_id=10, message_id=555)
    message = SimpleNamespace(reply_text=AsyncMock(return_value=sent_msg))
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(args=["EUR/USD", "buy"], user_data={}, bot_data={})

    asyncio.run(telegram_bot.trade(update, context))
    assert placed == []
    assert len(context.bot_data["pending_actions"]["trades"]) == 1
    markup = message.reply_text.call_args.kwargs["reply_markup"]
    assert markup.inline_keyboard[0][0].callback_data.startswith("trade:confirm:")


def test_chat_trade_intent_prepares_approval_without_auto_executing(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(telegram_bot.config, "PAIRS", ["EUR/USD", "XAU/USD"])
    monkeypatch.setattr(telegram_bot.broker, "daily_protection_cycle", lambda: {"locked": False})
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda s: {
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active", "spread_ok": True, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "spread_ratio": 0.04,
    })
    monkeypatch.setattr(telegram_bot, "score_signal", lambda *args, **kwargs: {"score": 100, "checks_passed": True})
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda s: {"lots": 0.01, "estimated_loss": 0.25, "account_currency": "USD", "risk_budget": 0.25})

    assert telegram_bot._parse_trade_intent("Should I buy gold right now?") is None
    assert telegram_bot._parse_trade_intent("Jarvis open buy gold")["direction"] == "BUY"

    sample_sig = {
        "pair": "XAU/USD", "mode": "scalp", "direction": "BUY", "trigger": False,
        "manual": True, "candle_time": "2026-12-21 10:00:00", "entry_tf": "5min",
        "trend_tf": "15min", "trend": "up", "reward_risk": 1.5, "close": 3600.0,
        "rsi": 55.0, "atr": 5.0, "support": 3590.0, "resistance": 3610.0,
        "stop_distance": 7.5, "stop_loss": 3592.5, "take_profit": 3611.25,
    }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    placed = []
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: sample_sig)
    monkeypatch.setattr(telegram_bot.broker, "place_order", lambda sig: placed.append(sig))

    sent_msg = SimpleNamespace(chat_id=10, message_id=777)
    message = SimpleNamespace(text="Jarvis open buy gold", reply_text=AsyncMock(return_value=sent_msg))
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    context = SimpleNamespace(user_data={}, bot_data={})

    asyncio.run(telegram_bot.chat(update, context))
    assert placed == []
    assert len(context.bot_data["pending_actions"]["trades"]) == 1
    assert "awaiting your approval" in message.reply_text.call_args.args[0]


def test_scan_sends_approval_buttons_that_confirm_can_execute(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(telegram_bot.config, "PAIRS", ["EUR/USD"])
    monkeypatch.setattr(telegram_bot.config, "MODES", ["scalp"])
    monkeypatch.setattr(telegram_bot, "market_open", lambda: True)
    monkeypatch.setattr(telegram_bot.paper, "update_positions", lambda: [])
    monkeypatch.setattr(telegram_bot.db, "save_signal", lambda s: True)
    monkeypatch.setattr(telegram_bot.broker, "daily_protection_cycle", lambda: {
        "locked": False, "created": False,
        "guard": {"profit_locked_at": None, "loss_locked_at": None},
    })
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda s: {"lots": 0.01, "estimated_loss": 0.25, "account_currency": "USD", "risk_budget": 0.25})
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda s: {
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active", "spread_ok": True, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "spread_ratio": 0.04,
    })
    monkeypatch.setattr(telegram_bot, "score_signal", lambda *args, **kwargs: {"score": 100, "checks_passed": True})
    monkeypatch.setattr(telegram_bot.sessions, "session_snapshot", lambda pair: {"signals_allowed": True})

    sample_sig = {
        "pair": "EUR/USD", "mode": "scalp", "direction": "BUY", "trigger": True,
        "candle_time": "2026-12-21 10:00:00", "entry_tf": "5min",
        "trend_tf": "15min", "trend": "up", "reward_risk": 1.5, "close": 1.1000,
        "rsi": 58.0, "atr": 0.0010, "support": 1.0980, "resistance": 1.1020,
        "stop_distance": 0.0015, "stop_loss": 1.0985, "take_profit": 1.10225,
    }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    placed = []
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: sample_sig)
    monkeypatch.setattr(telegram_bot.broker, "place_order", lambda sig: placed.append(sig) or "DEMO BUY placed")

    sent_msg = SimpleNamespace(chat_id=42, message_id=888)
    bot = SimpleNamespace(send_message=AsyncMock(return_value=sent_msg))
    app = SimpleNamespace(user_data={})
    scan_ctx = SimpleNamespace(bot=bot, bot_data={"autotrade": False}, application=app)

    asyncio.run(telegram_bot.scan(scan_ctx))
    assert placed == []
    pending = scan_ctx.bot_data["pending_actions"]["trades"]
    assert len(pending) == 1
    token = next(iter(pending))

    # User taps "Place demo order" using the same shared user_data bucket.
    query = SimpleNamespace(
        data=f"trade:confirm:{token}",
        message=SimpleNamespace(chat_id=42, message_id=888),
        answer=AsyncMock(),
        edit_message_reply_markup=AsyncMock(),
    )
    reply_msg = SimpleNamespace(reply_text=AsyncMock())
    confirm_update = SimpleNamespace(
        callback_query=query,
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=reply_msg,
    )
    confirm_ctx = SimpleNamespace(user_data={}, bot_data=scan_ctx.bot_data)

    asyncio.run(telegram_bot.confirm(confirm_update, confirm_ctx))
    assert len(placed) == 1
    assert scan_ctx.bot_data["pending_actions"]["trades"] == {}


def test_ensure_day_baseline_recovers_from_mt5_history(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db.config, "TRADING_TIMEZONE", "UTC")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:00:00+00:00")
    db.init()

    now_utc = datetime(2026, 12, 21, 13, 0, tzinfo=timezone.utc)
    midnight_utc = datetime(2026, 12, 21, 0, 0, tzinfo=timezone.utc)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now_utc if tz else now_utc.replace(tzinfo=None)

    monkeypatch.setattr(broker, "datetime", FixedDateTime)

    # Broker server is UTC+2 (7200s ahead of UTC).
    tick_ts = now_utc.timestamp() + 7200
    today_deal_ts = midnight_utc.timestamp() + 7200 + 3600
    yesterday_deal_ts = midnight_utc.timestamp() + 7200 - 3600

    fake_mt5 = SimpleNamespace(
        DEAL_TYPE_BUY=0,
        DEAL_TYPE_SELL=1,
        symbol_info_tick=lambda symbol: SimpleNamespace(time=tick_ts),
        history_deals_get=lambda start, end: [
            SimpleNamespace(time=yesterday_deal_ts, type=0, profit=500.0),  # ignored: yesterday
            SimpleNamespace(time=today_deal_ts, type=2, profit=1000.0),     # ignored: deposit
            SimpleNamespace(time=today_deal_ts, type=1, profit=-50.0, commission=-2.0, swap=-1.0, fee=0.0),
        ],
    )
    account = SimpleNamespace(balance=9947.0, equity=9947.0)

    baseline = broker._ensure_day_baseline(fake_mt5, account, symbol="EURUSD")
    assert baseline == 10000.0
    assert db.start_of_day_equity(9947.0) == 10000.0


def test_ensure_day_baseline_rejects_when_history_unavailable(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-21T13:00:00+00:00")
    db.init()

    fake_mt5 = SimpleNamespace(
        history_deals_get=lambda start, end: None,
        last_error=lambda: (-1, "history error"),
    )
    account = SimpleNamespace(balance=10000.0, equity=10000.0)

    with pytest.raises(broker.Rejected, match="daily equity baseline"):
        broker._ensure_day_baseline(fake_mt5, account, symbol="EURUSD")


def test_place_order_allows_manual_when_closed_candle_drifted(monkeypatch):
    sent = []
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        account_info=lambda: SimpleNamespace(trade_mode=0, equity=10000, balance=10000),
        terminal_info=lambda: SimpleNamespace(trade_allowed=True),
        positions_get=lambda: [],
        symbol_info=lambda symbol: SimpleNamespace(
            digits=5, filling_mode=1, point=0.00001,
            trade_stops_level=10,
                trade_tick_size=0.00001, trade_tick_value=1.0, trade_contract_size=100000,
            volume_min=0.01, volume_max=100, volume_step=0.01,
        ),
        symbol_info_tick=lambda symbol: SimpleNamespace(ask=1.1008, bid=1.1007),
            order_calc_profit=lambda order_type, symbol, volume, price, stop: -100 * volume,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        ORDER_TIME_GTC=0,
        TRADE_ACTION_DEAL=1,
        TRADE_RETCODE_DONE=10009,
        order_check=lambda request: SimpleNamespace(retcode=0, comment=""),
        order_send=lambda request: sent.append(request) or SimpleNamespace(retcode=10009, order=999, comment=""),
    )

    monkeypatch.setattr(broker.config, "ALLOW_DEMO_TRADING", True)
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.config, "NEWS_BLACKOUT_MINUTES", 30)
    monkeypatch.setattr(broker.config, "MAX_DAILY_LOSS_PERCENT", 5)
    monkeypatch.setattr(broker.config, "MAX_TRADES_PER_DAY", 10)
    monkeypatch.setattr(broker.config, "MAX_OPEN_TRADES", 5)
    monkeypatch.setattr(broker.config, "RISK_PERCENT", 0.5)
    monkeypatch.setattr(broker.config, "SIZING_EQUITY_CAP", 10000)
    monkeypatch.setattr(broker.config, "MAX_SPREAD_FRACTION_OF_STOP", 0.3)
    monkeypatch.setattr(broker.news, "blackout", lambda *args: None)
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    monkeypatch.setattr(broker.mt5_client, "broker_symbol", lambda pair: "EURUSD")
    monkeypatch.setattr(broker.db, "start_of_day_equity", lambda equity: equity)
    monkeypatch.setattr(broker.db, "orders_today", lambda: 0)
    monkeypatch.setattr(broker.db, "get_daily_guard", lambda day: None)
    monkeypatch.setattr(broker.db, "save_order", lambda *args: None)
    monkeypatch.setattr(broker, "daily_protection_cycle", lambda: {"locked": False})
    monkeypatch.setattr(broker.sessions, "session_snapshot", lambda pair: {"signals_allowed": True, "reason": "active"})

    base = {
        "pair": "EUR/USD",
        "direction": "BUY",
        "stop_distance": 0.0010,
        "close": 1.1000,  # 0.0008 away (> 0.3 * 0.0010)
        "reward_risk": 1.5,
        "mode": "scalp",
    }

    # Strategy signal must still reject on stale candle drift.
    with pytest.raises(broker.Rejected, match="moved too far"):
        broker.place_order(dict(base))
    assert sent == []

    # Manual signal executes at live price when no preview drift violation occurs.
    manual_sig = dict(base, manual=True)
    result = broker.place_order(manual_sig)
    assert "DEMO BUY" in result
    assert len(sent) == 1
    assert sent[0]["price"] == 1.1008


def test_readiness_report_shows_algo_spreads_and_blackout(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    db.init()
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        account_info=lambda: SimpleNamespace(trade_mode=0, login=117189135),
        terminal_info=lambda: SimpleNamespace(connected=True, trade_allowed=True),
        symbol_info_tick=lambda sym: SimpleNamespace(ask=1.1002, bid=1.1000),
        symbol_info=lambda sym: SimpleNamespace(point=0.00001),
    )
    monkeypatch.setattr(broker.config, "ALLOW_DEMO_TRADING", True)
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.config, "PAIRS", ["EUR/USD"])
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    monkeypatch.setattr(broker.mt5_client, "broker_symbol", lambda pair: "EURUSD")
    monkeypatch.setattr(broker.news, "blackout", lambda pair, mins: None)

    report = broker.readiness_report()
    assert "Algo Trading: ON" in report
    assert "EUR/USD 20pts" in report
    assert "News blackout: none" in report


def test_close_ticket_and_move_to_breakeven(monkeypatch):
    sent = []
    pos_profit = SimpleNamespace(
        ticket=777, symbol="EURUSD", type=0, volume=0.10,
        price_open=1.1000, sl=1.0980, tp=1.1040, profit=15.0, magic=broker.MAGIC,
    )
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        ORDER_FILLING_FOK=0,
        ORDER_FILLING_IOC=1,
        ORDER_FILLING_RETURN=2,
        ORDER_TIME_GTC=0,
        TRADE_ACTION_DEAL=1,
        TRADE_ACTION_SLTP=2,
        TRADE_RETCODE_DONE=10009,
        account_info=lambda: SimpleNamespace(trade_mode=0),
        terminal_info=lambda: SimpleNamespace(trade_allowed=True),
        positions_get=lambda: [pos_profit],
        symbol_info_tick=lambda sym: SimpleNamespace(ask=1.1016, bid=1.1015),
        symbol_info=lambda sym: SimpleNamespace(digits=5, point=0.00001, trade_stops_level=5, filling_mode=1),
        order_check=lambda req: SimpleNamespace(retcode=0, comment=""),
        order_send=lambda req: sent.append(req) or SimpleNamespace(retcode=10009, comment=""),
    )
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)

    be_msg = broker.move_to_breakeven(777)
    assert "breakeven (1.1)" in be_msg
    assert sent[-1]["action"] == 2
    assert sent[-1]["sl"] == 1.1

    close_msg = broker.close_ticket(777)
    assert "Closed EURUSD #777" in close_msg
    assert sent[-1]["action"] == 1


def test_closed_trade_notifications_reports_once(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    db.init()
    db.save_order("EUR/USD", "BUY", 0.1, 1.1000, 1.0980, 1.1030, 555)

    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        DEAL_ENTRY_OUT=1,
        DEAL_ENTRY_OUT_BY=3,
        account_info=lambda: SimpleNamespace(trade_mode=0, balance=10030.0, currency="USD"),
        positions_get=lambda: [],
        history_deals_get=lambda position=None: [
            SimpleNamespace(entry=0, price=1.1000, profit=0.0),
            SimpleNamespace(entry=1, price=1.1030, profit=30.0, commission=0.0, swap=0.0, fee=0.0),
        ],
    )
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)

    first = broker.closed_trade_notifications()
    assert len(first) == 1
    assert "#555" in first[0]
    assert "+30.00 USD" in first[0]

    # Second scan must not duplicate the notification.
    assert broker.closed_trade_notifications() == []


def test_account_buttons_dispatch_pos_close(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    snapshot = (
        "Demo balance 10000.00, equity 10010.00 USD\n#777 EURUSD BUY 0.1 P/L +10.00",
        [{"ticket": 777, "symbol": "EURUSD", "side": "BUY", "volume": 0.1, "profit": 10.0}],
    )

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    closed = []
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot.broker, "account_snapshot", lambda: snapshot)
    monkeypatch.setattr(telegram_bot.broker, "close_ticket", lambda t: closed.append(t) or f"Closed #{t}")

    sent_msg = SimpleNamespace(chat_id=10, message_id=901)
    msg = SimpleNamespace(reply_text=AsyncMock(return_value=sent_msg))
    upd = SimpleNamespace(
        effective_user=SimpleNamespace(id=42),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=msg,
    )
    ctx = SimpleNamespace(user_data={}, bot_data={})

    asyncio.run(telegram_bot.account(upd, ctx))
    markup = msg.reply_text.call_args.kwargs["reply_markup"]
    close_cb = markup.inline_keyboard[0][0].callback_data
    be_cb = markup.inline_keyboard[0][1].callback_data
    assert close_cb.startswith("pos:close:")
    assert be_cb.startswith("pos:be:")

    cb_update, _ = make_callback(close_cb, message_id=901)
    asyncio.run(telegram_bot.confirm(cb_update, ctx))
    assert closed == [777]


def test_scan_sends_signal_notice_when_approval_rejected(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(telegram_bot.config, "PAIRS", ["EUR/USD"])
    monkeypatch.setattr(telegram_bot.config, "MODES", ["scalp"])
    monkeypatch.setattr(telegram_bot.config, "GROUP_SIGNAL_NOTIFICATIONS", False)
    monkeypatch.setattr(telegram_bot, "market_open", lambda: True)
    monkeypatch.setattr(telegram_bot.paper, "update_positions", lambda: [])
    monkeypatch.setattr(telegram_bot.broker, "closed_trade_notifications", lambda: [])
    monkeypatch.setattr(telegram_bot.db, "save_signal", lambda s: True)
    monkeypatch.setattr(telegram_bot.sessions, "session_snapshot", lambda pair: {"signals_allowed": True})

    sample_sig = {
        "pair": "EUR/USD", "mode": "scalp", "direction": "BUY", "trigger": True,
        "candle_time": "2026-12-25 10:00:00", "entry_tf": "5min",
        "trend_tf": "15min", "trend": "up", "reward_risk": 1.5, "close": 1.1000,
        "rsi": 58.0, "atr": 0.0010, "support": 1.0980, "resistance": 1.1020,
        "stop_distance": 0.0015, "stop_loss": 1.0985, "take_profit": 1.10225,
    }

    async def fake_to_thread(func, *args, **kwargs):
        return func(*args, **kwargs)

    async def fake_reject(*args, **kwargs):
        raise telegram_bot.broker.Rejected("Live spread, price drift, or broker stop-distance check failed.")

    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: sample_sig)
    monkeypatch.setattr(telegram_bot, "_send_trade_approval", fake_reject)

    bot = SimpleNamespace(send_message=AsyncMock())
    scan_ctx = SimpleNamespace(bot=bot, bot_data={"autotrade": False})

    asyncio.run(telegram_bot.scan(scan_ctx))
    bot.send_message.assert_awaited_once()
    sent_text = bot.send_message.call_args.args[1]
    assert "EUR/USD | SCALP | BUY" in sent_text
    assert "Order button skipped: Live spread, price drift, or broker stop-distance check failed." in sent_text


def test_ultron_bridge_pair_preview_and_telegram(monkeypatch):
    from tools import ultron_bridge

    monkeypatch.setattr(ultron_bridge.config, "PAIRS", ["EUR/USD", "XAU/USD"])
    monkeypatch.setattr(ultron_bridge.config, "MODES", ["scalp", "swing"])
    assert ultron_bridge.normalize_pair("gold") == "XAU/USD"
    assert ultron_bridge.normalize_pair("eurusd") == "EUR/USD"

    sample_sig = {
        "pair": "XAU/USD", "mode": "scalp", "direction": "BUY", "trigger": False,
        "manual": True, "candle_time": "2026-12-25 10:00:00", "entry_tf": "5min",
        "trend_tf": "15min", "trend": "up", "reward_risk": 1.5, "close": 3600.0,
        "rsi": 55.0, "atr": 5.0, "support": 3590.0, "resistance": 3610.0,
        "stop_distance": 7.5, "stop_loss": 3592.5, "take_profit": 3611.25,
    }
    monkeypatch.setattr(ultron_bridge, "build_manual_signal", lambda p, d, m: sample_sig)
    monkeypatch.setattr(ultron_bridge.broker, "daily_protection_cycle", lambda: {"locked": False})
    monkeypatch.setattr(ultron_bridge.broker, "preview_order", lambda s: {"lots": 0.02, "estimated_loss": 50.0, "account_currency": "USD"})
    monkeypatch.setattr(ultron_bridge.broker, "signal_market_conditions", lambda s: {
        "spread_ok": True, "spread_points": 15, "trade_allowed": True,
        "broker_hours_ok": True, "broker_hours_reason": "open",
        "news_state": "clear", "news_title": "", "session_ok": True, "session_reason": "ok",
    })

    prev = ultron_bridge.cmd_preview(SimpleNamespace(pair="gold", mode="scalp", direction="buy"))
    assert prev["ok"] is True
    assert prev["preview"]["lots"] == 0.02

    posted = []
    monkeypatch.setattr(ultron_bridge.config, "TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setattr(ultron_bridge.config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(
        ultron_bridge.requests,
        "post",
        lambda url, json, timeout: posted.append((url, json)) or SimpleNamespace(ok=True, status_code=200, json=lambda: {"ok": True}),
    )
    tg = ultron_bridge.cmd_telegram(SimpleNamespace(text="hello from ultron"))
    assert tg["sent"] is True
    assert posted[0][1]["chat_id"] == 42
