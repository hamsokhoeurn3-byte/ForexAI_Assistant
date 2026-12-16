import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY, created_at TEXT, pair TEXT, mode TEXT, direction TEXT,
  candle_time TEXT, entry REAL, stop_loss REAL, take_profit REAL,
  UNIQUE(pair, mode, candle_time));
CREATE TABLE IF NOT EXISTS paper (
  id INTEGER PRIMARY KEY, opened_at TEXT, pair TEXT, mode TEXT, direction TEXT, candle_time TEXT,
  entry REAL, stop_loss REAL, take_profit REAL, status TEXT DEFAULT 'OPEN',
  exit_price REAL, result_r REAL);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY, created_at TEXT, pair TEXT, direction TEXT, lots REAL,
  price REAL, stop_loss REAL, take_profit REAL, ticket INTEGER);
CREATE TABLE IF NOT EXISTS day_equity (day TEXT PRIMARY KEY, equity REAL);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(sql, args=()):
    """Run one statement and return (rows, lastrowid, rowcount)."""
    with closing(sqlite3.connect(config.DB_PATH)) as db:
        db.row_factory = sqlite3.Row
        with db:
            cursor = db.execute(sql, args)
            return cursor.fetchall(), cursor.lastrowid, cursor.rowcount


def init():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(config.DB_PATH)) as db:
        db.executescript(SCHEMA)


def save_signal(s):
    """True if this is new for that candle (prevents duplicate alerts and orders)."""
    _, _, count = run(
        "INSERT OR IGNORE INTO signals(created_at,pair,mode,direction,candle_time,entry,stop_loss,take_profit)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (_now(), s["pair"], s["mode"], s["direction"], s["candle_time"], s["close"],
         s.get("stop_loss"), s.get("take_profit")))
    return count == 1


def open_paper(s):
    _, rowid, _ = run(
        "INSERT INTO paper(opened_at,pair,mode,direction,candle_time,entry,stop_loss,take_profit)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (_now(), s["pair"], s["mode"], s["direction"], s["candle_time"], s["close"],
         s["stop_loss"], s["take_profit"]))
    return rowid


def open_positions():
    return run("SELECT * FROM paper WHERE status='OPEN' ORDER BY id")[0]


def close_paper(position, price):
    risk = abs(position["entry"] - position["stop_loss"])
    sign = 1 if position["direction"] == "BUY" else -1
    result = (price - position["entry"]) * sign / risk
    run("UPDATE paper SET status='CLOSED', exit_price=?, result_r=? WHERE id=?",
        (price, result, position["id"]))
    return result


def paper_stats():
    row = run("SELECT COUNT(*) n, COALESCE(SUM(result_r>0),0) wins, COALESCE(SUM(result_r),0) total"
              " FROM paper WHERE status='CLOSED'")[0][0]
    return row["n"], row["wins"], row["total"]


def signals_today():
    return run("SELECT COUNT(*) n FROM signals WHERE direction!='WAIT' AND substr(created_at,1,10)=?",
               (_now()[:10],))[0][0]["n"]


def save_order(pair, direction, lots, price, sl, tp, ticket):
    run("INSERT INTO orders(created_at,pair,direction,lots,price,stop_loss,take_profit,ticket)"
        " VALUES(?,?,?,?,?,?,?,?)", (_now(), pair, direction, lots, price, sl, tp, ticket))


def orders_today():
    return run("SELECT COUNT(*) n FROM orders WHERE substr(created_at,1,10)=?", (_now()[:10],))[0][0]["n"]


def start_of_day_equity(current):
    now = datetime.fromisoformat(_now())
    day = now.date().isoformat()

    # Preserve an existing baseline, including after a restart.
    existing = run("SELECT equity FROM day_equity WHERE day=?", (day,))[0]
    if existing:
        return existing[0]["equity"]

    # Never invent a daily starting balance after the initialization window.
    seconds_since_midnight = now.hour * 3600 + now.minute * 60 + now.second
    if seconds_since_midnight > 300:
        raise RuntimeError(
            "Daily equity baseline is missing after the first 5 minutes UTC. "
            "Trading is disabled for today."
        )

    run(
        "INSERT OR IGNORE INTO day_equity(day,equity) VALUES(?,?)",
        (day, current),
    )

    # Read again in case another process initialized it concurrently.
    return run("SELECT equity FROM day_equity WHERE day=?", (day,))[0][0]["equity"]
