from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from market import sessions


def at(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def test_cambodia_timezone_conversion(monkeypatch):
    monkeypatch.setattr(sessions.config, "TRADING_TIMEZONE", "Asia/Phnom_Penh")
    result = sessions.session_snapshot("EUR/USD", at("2026-01-05T00:00:00Z"))
    assert result["local_now"].strftime("%Y-%m-%d %H:%M %Z") == "2026-01-05 07:00 +07"


@pytest.mark.parametrize("instant", ["2026-01-05T21:30:00Z", "2026-07-06T22:30:00Z"])
def test_sydney_session_tracks_southern_hemisphere_dst(instant):
    assert "Sydney" in sessions.session_snapshot("AUD/USD", at(instant))["active_sessions"]


def test_london_dst_changes_utc_session_start():
    winter = sessions.session_snapshot("EUR/USD", at("2026-01-05T07:30:00Z"))
    summer = sessions.session_snapshot("EUR/USD", at("2026-07-06T07:30:00Z"))
    assert "London" not in winter["active_sessions"]
    assert "London" in summer["active_sessions"]


def test_new_york_dst_changes_utc_session_start():
    winter = sessions.session_snapshot("EUR/USD", at("2026-01-05T12:30:00Z"))
    summer = sessions.session_snapshot("EUR/USD", at("2026-07-06T12:30:00Z"))
    assert "New York" not in winter["active_sessions"]
    assert "New York" in summer["active_sessions"]


@pytest.mark.parametrize("instant", ["2026-01-05T14:00:00Z", "2026-07-06T12:30:00Z"])
def test_london_new_york_overlap(instant):
    result = sessions.session_snapshot("EUR/USD", at(instant))
    assert "London/New York overlap" in result["active_sessions"]


@pytest.mark.parametrize("instant", [
    "2026-05-30T12:00:00Z",  # Saturday
    "2026-05-29T21:30:00Z",  # Friday after 17:00 New York
    "2026-05-31T20:59:00Z",  # Sunday before 17:00 New York
])
def test_weekend_fx_closure(instant):
    result = sessions.session_snapshot("EUR/USD", at(instant))
    assert not result["market_open"]
    assert not result["signals_allowed"]


def test_fx_opens_at_new_york_sunday_1700():
    assert sessions.forex_market_open(at("2026-05-31T21:00:00Z"))


def test_pair_preferences_and_session_change_across_dates():
    tokyo = sessions.session_snapshot("USD/JPY", at("2026-01-05T01:00:00Z"))
    london = sessions.session_snapshot("USD/JPY", at("2026-01-05T09:00:00Z"))
    new_york = sessions.session_snapshot("USD/JPY", at("2026-01-05T18:00:00Z"))
    assert tokyo["signals_allowed"]
    assert london["signals_allowed"]
    assert not new_york["signals_allowed"]


def test_broker_symbol_hours_checked_when_mt5_exposes_session_api():
    now = at("2026-01-05T12:00:00Z")

    def session(symbol, weekday, index):
        if index:
            return None
        assert weekday == 1  # MT5 enum: Monday=1
        return SimpleNamespace(**{"from": 14 * 3600, "to": 16 * 3600})

    mt5 = SimpleNamespace(
        symbol_info_tick=lambda symbol: SimpleNamespace(time=now.timestamp() + 3 * 3600),
        symbol_info_session_trade=session,
    )
    assert sessions.broker_symbol_hours(mt5, "EURUSD", now)["open"]

    def closed(symbol, weekday, index):
        return None if index else SimpleNamespace(**{"from": 8 * 3600, "to": 10 * 3600})

    mt5.symbol_info_session_trade = closed
    result = sessions.broker_symbol_hours(mt5, "EURUSD", now)
    assert result["verified"] and not result["open"]


def test_broker_hours_fail_closed_when_python_api_does_not_expose_sessions():
    result = sessions.broker_symbol_hours(SimpleNamespace(), "EURUSD", datetime.now(timezone.utc))
    assert not result["verified"] and not result["open"]

