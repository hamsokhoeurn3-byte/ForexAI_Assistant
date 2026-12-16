"""Free research sources: Google News headlines and a weekly economic calendar."""
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import requests

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
_calendar = {"at": 0.0, "events": None}


class NewsError(RuntimeError):
    pass


def headlines(pair, limit=8):
    topic = "gold price" if pair.startswith("XAU") else f'"{pair}" forex'
    try:
        response = requests.get("https://news.google.com/rss/search",
                                params={"q": f"{topic} when:2d", "hl": "en-US",
                                        "gl": "US", "ceid": "US:en"}, timeout=20)
        response.raise_for_status()
        root = ET.fromstring(response.content)
    except (requests.RequestException, ET.ParseError) as exc:
        raise NewsError(f"Google News unavailable: {type(exc).__name__}") from exc
    return [{"title": item.findtext("title", ""), "date": item.findtext("pubDate", ""),
             "link": item.findtext("link", "")} for item in root.findall("./channel/item")[:limit]]


def calendar():
    """High-impact events this week. Cached for an hour (the feed is rate limited)."""
    if _calendar["events"] is not None and time.monotonic() - _calendar["at"] < 3600:
        return _calendar["events"]
    try:
        response = requests.get(CALENDAR_URL, timeout=20)
        response.raise_for_status()
        events = [{"title": e["title"], "currency": e["country"],
                   "time": datetime.fromisoformat(e["date"]).astimezone(timezone.utc)}
                  for e in response.json() if e.get("impact") == "High"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise NewsError(f"Economic calendar unavailable: {type(exc).__name__}") from exc
    _calendar.update(at=time.monotonic(), events=events)
    return events


def events_for(pair, hours_ahead=24, events=None, now=None):
    now = now or datetime.now(timezone.utc)
    events = calendar() if events is None else events
    currencies = set(pair.split("/")) - {"XAU"}
    return [e for e in events if e["currency"] in currencies
            and now - timedelta(hours=1) <= e["time"] <= now + timedelta(hours=hours_ahead)]


def blackout(pair, minutes, events=None, now=None):
    """Return the high-impact event that is too close to 'now', or None."""
    now = now or datetime.now(timezone.utc)
    window = timedelta(minutes=minutes)
    for event in events_for(pair, events=events, now=now):
        if abs(event["time"] - now) <= window:
            return event
    return None
