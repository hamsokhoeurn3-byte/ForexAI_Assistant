import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import config
import telegram_bot.bot as telegram_bot


@pytest.fixture(autouse=True)
def mock_global_news_refresh(monkeypatch):
    monkeypatch.setattr(telegram_bot.intelligence, "refresh", lambda *args, **kwargs: {
        "at": None, "new": 0, "analyzed": 0, "errors": [], "sources_ok": [], "queries": 4,
    })
from analysis.quality import score_signal
from storage import db
from trading import broker


def sample_signal(direction="BUY"):
    return {
        "pair": "EUR/USD", "mode": "scalp", "direction": direction,
        "candle_time": "2026-12-21T12:00:00+00:00", "entry_tf": "5min", "trend_tf": "15min",
        "trend": "up" if direction == "BUY" else "down", "close": 1.1000,
        "stop_loss": 1.0985 if direction == "BUY" else 1.1015,
        "take_profit": 1.10225 if direction == "BUY" else 1.09775,
        "reward_risk": 1.5, "stop_distance": 0.0015, "rsi": 60 if direction == "BUY" else 40,
        "macd": 0.002 if direction == "BUY" else -0.002,
        "macd_signal": 0.001 if direction == "BUY" else -0.001,
        "atr": 0.001, "support": 1.0995, "resistance": 1.1005,
    }


@pytest.fixture
def journal_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "group-signals.db")
    db.init()


def create_pending(signal=None, expires=None, token="group-token"):
    signal = signal or sample_signal()
    expires = expires or (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds")
    signal_id = db.record_scored_signal(
        signal, 90, {"components": {"trend": 25}}, expires, token, 42, "DELIVERING"
    )
    db.mark_signal_delivered(signal_id, -100123, 567)
    return signal_id


def make_group_callback(data, user_id=42, chat_id=-100123, message_id=567):
    query = SimpleNamespace(
        data=data, message=SimpleNamespace(chat_id=chat_id, message_id=message_id),
        answer=AsyncMock(), edit_message_reply_markup=AsyncMock(),
    )
    update = SimpleNamespace(
        callback_query=query, effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(type="supergroup", id=chat_id),
        effective_message=SimpleNamespace(reply_text=AsyncMock()),
    )
    context = SimpleNamespace(bot_data={}, bot=SimpleNamespace(send_message=AsyncMock()))
    return update, context


def test_quality_score_components_are_bounded_and_momentum_is_capped():
    scored = score_signal(sample_signal(), spread_ratio=0.04, news_state="clear")
    assert scored["score"] == 100
    assert sum(scored["components"].values()) == scored["score"]
    assert scored["components"]["momentum"] == 20
    assert sum({"trend": 25, "momentum": 20, "structure": 15,
                "volatility": 15, "spread": 15, "news": 10}.values()) == 100


def test_quality_fails_closed_for_unknown_news_or_spread():
    signal = sample_signal()
    assert not score_signal(signal, spread_ratio=None, news_state="clear")["checks_passed"]
    assert not score_signal(signal, spread_ratio=0.05, news_state="unknown")["checks_passed"]
    assert not score_signal(signal, spread_ratio=0.30, news_state="clear")["checks_passed"]


def test_market_condition_check_reports_live_spread_price_and_news(monkeypatch):
    fake_mt5 = SimpleNamespace(
        ACCOUNT_TRADE_MODE_DEMO=0,
        account_info=lambda: SimpleNamespace(trade_mode=0),
        terminal_info=lambda: SimpleNamespace(trade_allowed=True),
        symbol_info=lambda symbol: SimpleNamespace(point=0.00001, trade_stops_level=5),
        symbol_info_tick=lambda symbol: SimpleNamespace(ask=1.1001, bid=1.0999),
    )
    monkeypatch.setattr(broker.config, "DATA_SOURCE", "mt5")
    monkeypatch.setattr(broker.mt5_client, "connect", lambda: fake_mt5)
    monkeypatch.setattr(broker.mt5_client, "broker_symbol", lambda pair: "EURUSD")
    monkeypatch.setattr(broker.news, "events_for", lambda *args, **kwargs: [])
    result = broker.signal_market_conditions(sample_signal())
    assert result["spread_points"] == 20
    assert result["spread_ok"] and result["price_ok"] and result["stop_ok"]
    assert result["trade_allowed"] and result["news_state"] == "clear"


def test_group_threshold_blocks_approval(monkeypatch):
    monkeypatch.setattr(config, "MIN_SIGNAL_QUALITY_SCORE", 80)
    quality = {"score": 79, "checks_passed": True}
    conditions = {"spread_ok": True, "price_ok": True, "stop_ok": True, "trade_allowed": True,
                  "session_ok": True, "broker_hours_ok": True, "broker_preflight_ok": True}
    assert not telegram_bot._group_signal_eligible(quality, conditions)
    quality["score"] = 80
    assert telegram_bot._group_signal_eligible(quality, conditions)


def test_config_requires_explicit_group_id_and_owner(monkeypatch):
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    monkeypatch.setattr(config, "SIGNAL_QUALITY_ENABLED", True)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", 0)
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 0)
    with pytest.raises(ValueError, match="TELEGRAM_GROUP_CHAT_ID"):
        config.validate()


def test_signal_journal_deduplicates_and_persists_breakdown(journal_db):
    expires = (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(timespec="seconds")
    signal = sample_signal()
    signal_id = db.record_scored_signal(signal, 88, {"trend": 25}, expires, "unique-token", 42, "DELIVERING")
    assert signal_id is not None
    assert db.record_scored_signal(signal, 88, {}, expires, "another-token", 42, "DELIVERING") is None
    row = db.run("SELECT quality_score,score_breakdown,entry_tf,trend_tf FROM signal_journal WHERE signal_id=?",
                 (signal_id,))[0][0]
    assert row["quality_score"] == 88
    assert '"trend": 25' in row["score_breakdown"]
    assert (row["entry_tf"], row["trend_tf"]) == ("5min", "15min")


def test_database_migration_preserves_existing_order_rows(monkeypatch, tmp_path):
    path = tmp_path / "legacy.db"
    monkeypatch.setattr(db.config, "DB_PATH", path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE orders (id INTEGER PRIMARY KEY,created_at TEXT,pair TEXT,direction TEXT,lots REAL,"
            "price REAL,stop_loss REAL,take_profit REAL,ticket INTEGER)"
        )
        connection.execute(
            "INSERT INTO orders(created_at,pair,direction,lots,price,stop_loss,take_profit,ticket) "
            "VALUES('old','EUR/USD','BUY',0.01,1.1,1.09,1.12,123)"
        )
    db.init()
    row = db.run("SELECT pair,ticket,signal_id,risk_amount,closed_notified FROM orders")[0][0]
    assert row["pair"] == "EUR/USD" and row["ticket"] == 123
    assert row["signal_id"] is None and row["risk_amount"] is None and row["closed_notified"] == 0


def test_qualified_scan_sends_group_card_and_persists_message(monkeypatch, journal_db):
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "MIN_SIGNAL_QUALITY_SCORE", 70)
    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", immediate)
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda signal: {
        "spread_ratio": 0.04, "spread_ok": True, "spread_points": 4, "price_ok": True,
        "current_price": 1.1001, "stop_ok": True, "trade_allowed": True,
        "news_state": "clear", "news_title": "", "session_ok": True, "broker_hours_ok": True, "session_reason": "active",
    })
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda signal: {"lots": 0.01, "estimated_loss": 0.1, "risk_budget": 0.25, "account_currency": "USD"})
    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(chat_id=-100123, message_id=567)))
    context = SimpleNamespace(bot=bot)
    asyncio.run(telegram_bot._publish_group_signal(context, sample_signal()))
    assert bot.send_message.await_count == 1
    body = bot.send_message.call_args.args[1]
    markup = bot.send_message.call_args.kwargs["reply_markup"]
    assert "Signal quality: 100/100" in body
    assert markup.inline_keyboard[0][0].callback_data.startswith("gs:open:")
    row = db.run("SELECT approval_status,group_chat_id,group_message_id FROM signal_journal")[0][0]
    assert (row["approval_status"], row["group_chat_id"], row["group_message_id"]) == ("PENDING", -100123, 567)


def test_low_score_signal_is_journaled_without_approval(monkeypatch, journal_db):
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "MIN_SIGNAL_QUALITY_SCORE", 70)
    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", immediate)
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda signal: {
        "spread_ratio": 0.04, "spread_ok": True, "spread_points": 4, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "news_title": "",
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active",
    })
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda signal: {"lots": 0.01, "estimated_loss": 0.1, "risk_budget": 0.25, "account_currency": "USD"})
    poor = sample_signal()
    poor.update(trend="mixed", rsi=80, macd=-0.002, macd_signal=0.001, support=1.08)
    bot = SimpleNamespace(send_message=AsyncMock())
    asyncio.run(telegram_bot._publish_group_signal(SimpleNamespace(bot=bot), poor))
    assert bot.send_message.await_count == 0
    assert db.run("SELECT approval_status FROM signal_journal")[0][0]["approval_status"] == "FILTERED"


def test_expired_group_signal_cannot_be_claimed(journal_db):
    create_pending(expires="2020-01-01T00:00:00+00:00")
    state, _ = db.claim_group_signal("group-token", 42, -100123, 567, "open")
    assert state == "EXPIRED"


def test_group_token_binds_owner_chat_and_message(journal_db):
    create_pending()
    assert db.claim_group_signal("group-token", 7, -100123, 567, "open")[0] == "INVALID"
    assert db.claim_group_signal("group-token", 42, -100999, 567, "open")[0] == "INVALID"
    assert db.claim_group_signal("group-token", 42, -100123, 568, "open")[0] == "INVALID"


def test_concurrent_group_approval_is_single_use(journal_db):
    create_pending()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(
            lambda _: db.claim_group_signal("group-token", 42, -100123, 567, "open")[0], range(2)
        ))
    assert sorted(results) == ["CLAIMED", "USED"]


def test_unauthorized_group_member_cannot_approve(monkeypatch, journal_db):
    create_pending()
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    update, context = make_group_callback("gs:open:group-token", user_id=77)
    asyncio.run(telegram_bot.confirm(update, context))
    update.callback_query.answer.assert_awaited_with("Not authorised.", show_alert=True)
    assert db.run("SELECT approval_status FROM signal_journal")[0][0]["approval_status"] == "PENDING"


def test_owner_rejection_is_recorded_and_notifies_group(monkeypatch, journal_db):
    signal_id = create_pending()
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    update, context = make_group_callback("gs:reject:group-token")
    asyncio.run(telegram_bot.confirm(update, context))
    assert db.run("SELECT approval_status FROM signal_journal WHERE signal_id=?", (signal_id,))[0][0]["approval_status"] == "REJECTED"
    assert context.bot.send_message.await_count == 1
    assert db.run("SELECT action FROM approval_events WHERE signal_id=? ORDER BY id DESC", (signal_id,))[0][0]["action"] == "REJECTED"


def test_owner_approval_rechecks_and_records_demo_execution(monkeypatch, journal_db):
    signal_id = create_pending()
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    monkeypatch.setattr(config, "MIN_SIGNAL_QUALITY_SCORE", 70)
    sample = sample_signal()
    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", immediate)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: sample)
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda signal: {
        "spread_ratio": 0.04, "spread_ok": True, "spread_points": 4, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "news_title": "",
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active",
    })
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda signal: {"lots": 0.01, "estimated_loss": 0.1, "risk_budget": 0.25, "account_currency": "USD"})
    placed = []
    def place(signal):
        placed.append(signal)
        signal["mt5_ticket"] = 909
        return "DEMO BUY 0.01 EURUSD @ 1.1"
    monkeypatch.setattr(telegram_bot.broker, "place_order", place)
    update, context = make_group_callback("gs:open:group-token")
    asyncio.run(telegram_bot.confirm(update, context))
    assert len(placed) == 1 and placed[0]["signal_id"] == signal_id
    row = db.run("SELECT approval_status,mt5_ticket FROM signal_journal WHERE signal_id=?", (signal_id,))[0][0]
    assert (row["approval_status"], row["mt5_ticket"]) == ("APPROVED", 909)


def test_stale_signal_does_not_call_broker(monkeypatch, journal_db):
    signal_id = create_pending()
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", immediate)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: dict(sample_signal(), direction="WAIT"))
    monkeypatch.setattr(telegram_bot.broker, "place_order", lambda signal: pytest.fail("stale signal must not place"))
    update, context = make_group_callback("gs:open:group-token")
    asyncio.run(telegram_bot.confirm(update, context))
    assert db.run("SELECT approval_status FROM signal_journal WHERE signal_id=?", (signal_id,))[0][0]["approval_status"] == "EXECUTION_FAILED"


def test_broker_risk_rejection_is_recorded_and_reported(monkeypatch, journal_db):
    signal_id = create_pending()
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    monkeypatch.setattr(config, "TELEGRAM_GROUP_CHAT_ID", -100123)
    monkeypatch.setattr(config, "GROUP_SIGNAL_NOTIFICATIONS", True)
    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)
    monkeypatch.setattr(telegram_bot.asyncio, "to_thread", immediate)
    monkeypatch.setattr(telegram_bot, "build_signal", lambda pair, mode: sample_signal())
    monkeypatch.setattr(telegram_bot.broker, "signal_market_conditions", lambda signal: {
        "spread_ratio": 0.04, "spread_ok": True, "spread_points": 4, "price_ok": True,
        "stop_ok": True, "trade_allowed": True, "news_state": "clear", "news_title": "",
        "session_ok": True, "broker_hours_ok": True, "session_reason": "active",
    })
    monkeypatch.setattr(telegram_bot.broker, "preview_order", lambda signal: {"lots": 0.01, "estimated_loss": 0.1, "risk_budget": 0.25, "account_currency": "USD"})
    monkeypatch.setattr(telegram_bot.broker, "place_order",
                        lambda signal: (_ for _ in ()).throw(broker.Rejected("Daily loss limit reached.")))
    update, context = make_group_callback("gs:open:group-token")
    asyncio.run(telegram_bot.confirm(update, context))
    status = db.run("SELECT approval_status FROM signal_journal WHERE signal_id=?", (signal_id,))[0][0]["approval_status"]
    assert status == "EXECUTION_FAILED"
    assert "Daily loss limit" in context.bot.send_message.call_args.args[1]


def test_group_order_close_persists_pnl_and_r_multiple(journal_db):
    signal_id = create_pending()
    db.save_order("EUR/USD", "BUY", 0.10, 1.1000, 1.0980, 1.1030, 909, signal_id, 4.0)
    order_id = db.run("SELECT id FROM orders WHERE ticket=909")[0][0]["id"]
    db.mark_order_notified(order_id, 8.0, 1.1020)
    row = db.run("SELECT approval_status,profit_loss,r_multiple,final_outcome FROM signal_journal WHERE signal_id=?",
                 (signal_id,))[0][0]
    assert row["approval_status"] == "CLOSED"
    assert row["profit_loss"] == 8.0 and row["r_multiple"] == 2.0
    assert row["final_outcome"] == "exit=1.102"
    order = db.trade_history(5)[0]
    assert order["status"] == "CLOSED"
    assert order["ticket"] == 909 and order["profit_loss"] == 8.0


def test_history_command_lists_bot_orders(monkeypatch, journal_db):
    monkeypatch.setattr(config, "TELEGRAM_USER_ID", 42)
    db.save_order("EUR/USD", "BUY", 0.01, 1.1000, 1.0990, 1.1015, 818)
    message = SimpleNamespace(reply_text=AsyncMock())
    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=42), effective_chat=SimpleNamespace(type="private"),
        effective_message=message,
    )
    asyncio.run(telegram_bot.history(update, SimpleNamespace(args=[])))
    message.reply_text.assert_awaited()
    output = message.reply_text.call_args.args[0]
    assert "Bot-managed MT5 history" in output and "#818 EUR/USD BUY 0.01 lots | OPEN" in output

