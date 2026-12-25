from datetime import datetime, timedelta, timezone

import pytest
import requests

from research import intelligence, news
from storage import db


@pytest.fixture
def news_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db.config, "DB_PATH", tmp_path / "intelligence.sqlite3")
    db.init()


def test_calendar_naive_time_is_utc_and_blackout_has_post_window():
    stamp = news._utc_datetime("2026-12-22T12:00:00")
    assert stamp == datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
    event = {"title": "CPI", "currency": "USD", "time": stamp}
    now = stamp + timedelta(minutes=10)
    assert news.blackout("EUR/USD", 30, events=[event], now=now, post_minutes=15) == event
    assert news.blackout("EUR/USD", 30, events=[event], now=stamp + timedelta(minutes=20),
                         post_minutes=15) is None


def test_global_feed_normalizes_publisher_and_deduplicates_title(news_db, monkeypatch):
    xml = b'''<rss><channel><item><title>Fed holds interest rates</title>
      <link>https://example.test/item</link><description>United States rates</description>
      <pubDate>Tue, 22 Dec 2026 12:00:00 GMT</pubDate>
      <source url="https://www.federalreserve.gov/releases.htm">Federal Reserve</source>
    </item></channel></rss>'''

    class Response:
        content = xml
        def raise_for_status(self):
            pass

    monkeypatch.setattr(intelligence.requests, "get", lambda *a, **k: Response())
    first, error = intelligence._fetch_feed("central_banks", "Central banks", "test")
    second, error2 = intelligence._fetch_feed("central_banks", "Central banks", "test")
    assert error is None and error2 is None
    assert first[0]["reliability"] == "official"
    _, inserted = db.save_global_news_item(first[0])
    _, duplicate_inserted = db.save_global_news_item(second[0])
    assert inserted is True
    assert duplicate_inserted is False


def test_global_feed_failure_is_reported_without_crashing(monkeypatch):
    def unavailable(*args, **kwargs):
        raise requests.Timeout()
    monkeypatch.setattr(intelligence.requests, "get", unavailable)
    items, error = intelligence._fetch_feed("global_markets", "Global markets", "test")
    assert items == []
    assert error == "Global markets: Timeout"


def test_news_penalty_requires_recent_trusted_high_confidence_analysis(news_db):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for n, publisher in enumerate(("Reuters", "Bloomberg")):
        row = {"fingerprint": f"f{n}", "feed_category": "analyst_commentary", "publisher": publisher,
               "publisher_url": "https://publisher.test", "headline": "USD outlook", "url": f"https://x.test/{n}",
               "snippet": "", "published_at": now, "region": "United States", "currencies": ["USD"],
               "instruments": ["EUR/USD"], "category": "analyst_commentary", "reliability": "reputable"}
        record, _ = db.save_global_news_item(row)
        db.finish_global_news_analysis(record["id"], {"confidence": 0.8,
            "pair_bias": {"EUR/USD": "bearish"}, "facts": [], "opinions": [], "forecasts": [],
            "bullish_implications": [], "bearish_implications": [], "uncertainty": [],
            "conflicting_interpretations": []}, "complete")
    supporting = {"fingerprint": "support", "feed_category": "analyst_commentary", "publisher": "AP",
                  "publisher_url": "https://publisher.test", "headline": "EUR outlook", "url": "https://x.test/support",
                  "snippet": "", "published_at": now, "region": "Euro area", "currencies": ["EUR"],
                  "instruments": ["EUR/USD"], "category": "analyst_commentary", "reliability": "reputable"}
    record, _ = db.save_global_news_item(supporting)
    db.finish_global_news_analysis(record["id"], {"confidence": 0.8,
        "pair_bias": {"EUR/USD": "bullish"}, "facts": [], "opinions": [], "forecasts": [],
        "bullish_implications": [], "bearish_implications": [], "uncertainty": [],
        "conflicting_interpretations": []}, "complete")
    result = intelligence.signal_filter("EUR/USD", "BUY")
    assert result["penalty"] == 20
    assert len(result["item_ids"]) == 3
    assert result["conflict"] is True


def test_stale_items_do_not_affect_signal_filter(news_db):
    old = (datetime.now(timezone.utc) - timedelta(hours=intelligence.MAX_AGE_HOURS + 1)).isoformat()
    item = {"fingerprint": "old", "feed_category": "analyst_commentary", "publisher": "Reuters",
            "headline": "Old USD outlook", "url": "https://example.test/old", "published_at": old,
            "currencies": ["USD"], "instruments": ["EUR/USD"], "reliability": "reputable"}
    record, _ = db.save_global_news_item(item)
    db.finish_global_news_analysis(record["id"], {"confidence": 0.99,
        "pair_bias": {"EUR/USD": "bearish"}}, "complete")
    result = intelligence.signal_filter("EUR/USD", "BUY")
    assert result["penalty"] == 0
    assert result["item_ids"] == []


def test_unavailable_gemini_is_marked_without_fabricating_analysis(news_db, monkeypatch):
    item = {"fingerprint": "pending", "feed_category": "global_markets", "headline": "Gold moves",
            "url": "https://example.test", "published_at": datetime.now(timezone.utc).isoformat(),
            "currencies": ["USD"], "instruments": ["XAU/USD"], "reliability": "reputable"}
    db.save_global_news_item(item)
    monkeypatch.setattr(intelligence.gemini, "ask", lambda *a, **k: "(Gemini error 503)")
    assert intelligence.analyze_pending() == 0
    assert db.pending_global_news() == []
    assert db.recent_global_news("XAU/USD")[0]["analysis"] is None


def test_news_research_report_counts_associations_without_claiming_validation(news_db):
    item = {"fingerprint": "linked", "feed_category": "global_markets", "headline": "USD report",
            "url": "https://example.test/linked", "published_at": datetime.now(timezone.utc).isoformat(),
            "currencies": ["USD"], "instruments": ["EUR/USD"], "reliability": "reputable"}
    record, _ = db.save_global_news_item(item)
    db.run("INSERT INTO signal_journal(signal_id,quality_score,score_breakdown,approval_status,final_outcome,"
           "r_multiple,updated_at) VALUES(1,80,'{}','CLOSED','WIN',1.0,'2026-12-22T00:00:00Z')")
    db.link_global_news_to_signal([record["id"]], 1, influenced=True)
    result = intelligence.research_report()
    assert "1 news-to-signal associations" in result
    assert "mean result: +1.00R" in result
    assert "not a controlled or out-of-sample test" in result
