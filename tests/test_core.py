from datetime import datetime, timedelta, timezone

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import telegram_bot.bot as telegram_bot

import numpy as np
import pandas as pd
import pytest

from analysis.indicators import add_indicators
from analysis.strategy import MODES, evaluate
from ai import gemini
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
    context = SimpleNamespace(user_data={})
    return update, context


def test_expired_trade_confirmation_rejected(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    update, context = make_callback("trade:confirm:oldtoken")
    context.user_data["pending_trades"] = {
        "oldtoken": {
            "created_at": time.monotonic() - 121,
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }

    asyncio.run(telegram_bot.confirm(update, context))

    assert "oldtoken" not in context.user_data["pending_trades"]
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
    context.user_data["pending_trades"] = {
        "onetoken": {
            "created_at": time.monotonic(),
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }

    asyncio.run(telegram_bot.confirm(update, context))
    asyncio.run(telegram_bot.confirm(update, context))

    assert len(placed) == 1
    assert "onetoken" not in context.user_data["pending_trades"]


def test_wrong_message_trade_confirmation_rejected(monkeypatch):
    monkeypatch.setattr(telegram_bot.config, "TELEGRAM_USER_ID", 42)

    update, context = make_callback("trade:confirm:wrongmessage", message_id=999)
    context.user_data["pending_trades"] = {
        "wrongmessage": {
            "created_at": time.monotonic(),
            "signal": {"direction": "BUY"},
            "chat_id": 10,
            "message_id": 123,
        }
    }

    asyncio.run(telegram_bot.confirm(update, context))

    assert "wrongmessage" in context.user_data["pending_trades"]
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
    context.user_data["pending_closeall"] = {
        "canceltoken": {
            "created_at": time.monotonic(),
            "chat_id": 10,
            "message_id": 123,
        }
    }

    asyncio.run(telegram_bot.confirm(update, context))

    assert closed == []
    assert "canceltoken" not in context.user_data["pending_closeall"]
    update.effective_message.reply_text.assert_awaited()

import pytest
from storage import db


def test_daily_equity_baseline_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T00:03:00+00:00")
    db.init()

    assert db.start_of_day_equity(10000.0) == 10000.0

    # Later calls must not reset the baseline.
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T15:00:00+00:00")
    assert db.start_of_day_equity(9500.0) == 10000.0


def test_daily_equity_baseline_rejects_late_initialization(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "_now", lambda: "2026-12-16T00:06:00+00:00")
    db.init()

    with pytest.raises(RuntimeError, match="baseline"):
        db.start_of_day_equity(9500.0)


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
            volume_min=0.01, volume_max=100, volume_step=0.01
        ),
        symbol_info_tick=lambda symbol: SimpleNamespace(ask=1.1001, bid=1.1000),
        order_calc_profit=lambda *args: -100,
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
    monkeypatch.setattr(broker.config, "MAX_SPREAD_FRACTION_OF_STOP", 0.3)
    monkeypatch.setattr(broker.news, "blackout", lambda *args: None)
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    monkeypatch.setattr(broker.mt5_client, "broker_symbol", lambda pair: "EURUSD")
    monkeypatch.setattr(broker.db, "start_of_day_equity", lambda equity: equity)
    monkeypatch.setattr(broker.db, "orders_today", lambda: 0)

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
