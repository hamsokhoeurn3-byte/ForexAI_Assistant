import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from zoneinfo import ZoneInfo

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
  price REAL, stop_loss REAL, take_profit REAL, ticket INTEGER,
  closed_notified INTEGER DEFAULT 0, signal_id INTEGER, risk_amount REAL,
  status TEXT DEFAULT 'OPEN', closed_at TEXT, exit_price REAL,
  profit_loss REAL, r_multiple REAL);
CREATE TABLE IF NOT EXISTS day_equity (day TEXT PRIMARY KEY, equity REAL);
CREATE TABLE IF NOT EXISTS daily_guard (
  day TEXT PRIMARY KEY, start_equity REAL NOT NULL, target_percent REAL NOT NULL,
  target_amount REAL NOT NULL, realized_net_pnl REAL NOT NULL DEFAULT 0,
  floating_net_pnl REAL NOT NULL DEFAULT 0, net_pnl REAL NOT NULL DEFAULT 0,
  profit_locked_at TEXT, loss_locked_at TEXT, close_status TEXT NOT NULL DEFAULT 'NONE',
  close_attempts INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS daily_guard_events (
  id INTEGER PRIMARY KEY, day TEXT NOT NULL, action TEXT NOT NULL,
  detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signal_journal (
  signal_id INTEGER PRIMARY KEY, quality_score INTEGER NOT NULL, score_breakdown TEXT NOT NULL,
  expires_at TEXT, approval_status TEXT NOT NULL, approval_token TEXT UNIQUE,
  entry_tf TEXT, trend_tf TEXT,
  owner_id INTEGER, group_chat_id INTEGER, group_message_id INTEGER, mt5_ticket INTEGER,
  final_outcome TEXT, profit_loss REAL, r_multiple REAL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS approval_events (
  id INTEGER PRIMARY KEY, signal_id INTEGER NOT NULL, owner_id INTEGER,
  action TEXT NOT NULL, chat_id INTEGER, message_id INTEGER, detail TEXT, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS global_news (
  id INTEGER PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE, feed_category TEXT NOT NULL,
  publisher TEXT, publisher_url TEXT, headline TEXT NOT NULL, url TEXT NOT NULL,
  snippet TEXT, published_at TEXT, retrieved_at TEXT NOT NULL,
  region TEXT, currencies TEXT NOT NULL DEFAULT '[]', instruments TEXT NOT NULL DEFAULT '[]',
  category TEXT, reliability TEXT NOT NULL DEFAULT 'named-publisher',
  analysis_json TEXT, analysis_status TEXT NOT NULL DEFAULT 'pending',
  influenced_filter INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS global_news_signal_links (
  news_id INTEGER NOT NULL, signal_id INTEGER NOT NULL, influenced_filter INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL, PRIMARY KEY(news_id,signal_id));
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
        cols = {row[1] for row in db.execute("PRAGMA table_info(orders)").fetchall()}
        if "closed_notified" not in cols:
            db.execute("ALTER TABLE orders ADD COLUMN closed_notified INTEGER DEFAULT 0")
        if "signal_id" not in cols:
            db.execute("ALTER TABLE orders ADD COLUMN signal_id INTEGER")
        if "risk_amount" not in cols:
            db.execute("ALTER TABLE orders ADD COLUMN risk_amount REAL")
        if "status" not in cols:
            db.execute("ALTER TABLE orders ADD COLUMN status TEXT DEFAULT 'OPEN'")
            db.execute("UPDATE orders SET status='CLOSED_UNKNOWN' WHERE closed_notified=1")
        for column in ("closed_at", "exit_price", "profit_loss", "r_multiple"):
            if column not in cols:
                db.execute(f"ALTER TABLE orders ADD COLUMN {column} REAL" if column != "closed_at"
                           else "ALTER TABLE orders ADD COLUMN closed_at TEXT")
        journal_cols = {row[1] for row in db.execute("PRAGMA table_info(signal_journal)").fetchall()}
        if "entry_tf" not in journal_cols:
            db.execute("ALTER TABLE signal_journal ADD COLUMN entry_tf TEXT")
        if "trend_tf" not in journal_cols:
            db.execute("ALTER TABLE signal_journal ADD COLUMN trend_tf TEXT")


def save_signal(s):
    """True if this is new for that candle (prevents duplicate alerts and orders)."""
    _, _, count = run(
        "INSERT OR IGNORE INTO signals(created_at,pair,mode,direction,candle_time,entry,stop_loss,take_profit)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (_now(), s["pair"], s["mode"], s["direction"], s["candle_time"], s["close"],
         s.get("stop_loss"), s.get("take_profit")))
    return count == 1


def record_scored_signal(signal, score, breakdown, expires_at, token, owner_id, status):
    """Persist one triggered signal and its scoring/approval journal atomically."""
    created_at = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO signals(created_at,pair,mode,direction,candle_time,entry,stop_loss,take_profit)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (created_at, signal["pair"], signal["mode"], signal["direction"],
                 signal["candle_time"], signal["close"], signal.get("stop_loss"), signal.get("take_profit")),
            )
            if cursor.rowcount != 1:
                return None
            signal_id = cursor.lastrowid
            connection.execute(
                "INSERT INTO signal_journal(signal_id,quality_score,score_breakdown,expires_at,approval_status,"
                "approval_token,entry_tf,trend_tf,owner_id,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (signal_id, int(score), json.dumps(breakdown, sort_keys=True), expires_at,
                 status, token, signal.get("entry_tf"), signal.get("trend_tf"), owner_id, created_at),
            )
            connection.execute(
                "INSERT INTO approval_events(signal_id,owner_id,action,detail,created_at) VALUES(?,?,?,?,?)",
                (signal_id, owner_id, "GENERATED", f"quality={score}", created_at),
            )
    return signal_id


def mark_signal_delivered(signal_id, chat_id, message_id):
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            connection.execute(
                "UPDATE signal_journal SET group_chat_id=?,group_message_id=?,approval_status='PENDING',updated_at=?"
                " WHERE signal_id=? AND approval_status='DELIVERING'",
                (chat_id, message_id, now, signal_id),
            )
            connection.execute(
                "INSERT INTO approval_events(signal_id,action,chat_id,message_id,created_at) VALUES(?,?,?,?,?)",
                (signal_id, "SENT", chat_id, message_id, now),
            )


def fail_signal_delivery(signal_id, detail):
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            connection.execute(
                "UPDATE signal_journal SET approval_status='DELIVERY_FAILED',updated_at=? WHERE signal_id=?",
                (now, signal_id),
            )
            connection.execute(
                "INSERT INTO approval_events(signal_id,action,detail,created_at) VALUES(?,?,?,?)",
                (signal_id, "DELIVERY_FAILED", str(detail)[:500], now),
            )


def claim_group_signal(token, owner_id, chat_id, message_id, action):
    """Atomically consume a pending group approval/rejection token exactly once."""
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH, timeout=10)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT j.*,s.pair,s.mode,s.direction,s.candle_time,s.entry,s.stop_loss,s.take_profit"
            " FROM signal_journal j JOIN signals s ON s.id=j.signal_id WHERE j.approval_token=?",
            (token,),
        ).fetchone()
        if row is None:
            connection.rollback()
            return "INVALID", None
        data = dict(row)
        if data["owner_id"] != owner_id or data["group_chat_id"] != chat_id or data["group_message_id"] != message_id:
            connection.rollback()
            return "INVALID", None
        if data["approval_status"] != "PENDING":
            connection.rollback()
            return "USED", data
        if not data["expires_at"] or data["expires_at"] <= now:
            connection.execute(
                "UPDATE signal_journal SET approval_status='EXPIRED',updated_at=? WHERE signal_id=? AND approval_status='PENDING'",
                (now, data["signal_id"]),
            )
            connection.execute(
                "INSERT INTO approval_events(signal_id,owner_id,action,chat_id,message_id,created_at) VALUES(?,?,?,?,?,?)",
                (data["signal_id"], owner_id, "EXPIRED", chat_id, message_id, now),
            )
            connection.commit()
            return "EXPIRED", data
        status = "APPROVING" if action == "open" else "REJECTED"
        cursor = connection.execute(
            "UPDATE signal_journal SET approval_status=?,updated_at=? WHERE signal_id=? AND approval_status='PENDING'",
            (status, now, data["signal_id"]),
        )
        if cursor.rowcount != 1:
            connection.rollback()
            return "USED", data
        connection.execute(
            "INSERT INTO approval_events(signal_id,owner_id,action,chat_id,message_id,created_at) VALUES(?,?,?,?,?,?)",
            (data["signal_id"], owner_id, "APPROVED" if action == "open" else "REJECTED", chat_id, message_id, now),
        )
        connection.commit()
        return "CLAIMED", data


def finish_group_signal(signal_id, status, detail="", ticket=None):
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            connection.execute(
                "UPDATE signal_journal SET approval_status=?,mt5_ticket=COALESCE(?,mt5_ticket),updated_at=?"
                " WHERE signal_id=?",
                (status, ticket, now, signal_id),
            )
            connection.execute(
                "INSERT INTO approval_events(signal_id,action,detail,created_at) VALUES(?,?,?,?)",
                (signal_id, status, str(detail)[:500], now),
            )


def get_daily_guard(day):
    rows = run("SELECT * FROM daily_guard WHERE day=?", (day,))[0]
    return dict(rows[0]) if rows else None


def latest_daily_guard(before_day=None):
    if before_day is None:
        rows = run("SELECT * FROM daily_guard ORDER BY day DESC LIMIT 1")[0]
    else:
        rows = run("SELECT * FROM daily_guard WHERE day<? ORDER BY day DESC LIMIT 1", (before_day,))[0]
    return dict(rows[0]) if rows else None


def create_daily_guard(day, start_equity, target_percent):
    now = _now()
    target_amount = start_equity * target_percent / 100
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            cursor = connection.execute(
                "INSERT OR IGNORE INTO daily_guard(day,start_equity,target_percent,target_amount,updated_at) "
                "VALUES(?,?,?,?,?)",
                (day, start_equity, target_percent, target_amount, now),
            )
            if cursor.rowcount:
                connection.execute(
                    "INSERT INTO daily_guard_events(day,action,detail,created_at) VALUES(?,?,?,?)",
                    (day, "DAY_STARTED", f"equity={start_equity}", now),
                )
    return get_daily_guard(day), bool(cursor.rowcount)


def update_daily_pnl(day, realized, floating):
    now = _now()
    net = realized + floating
    run("UPDATE daily_guard SET realized_net_pnl=?,floating_net_pnl=?,net_pnl=?,updated_at=? WHERE day=?",
        (realized, floating, net, now, day))
    return get_daily_guard(day)


def lock_daily_guard(day, reason, detail=""):
    if reason not in ("PROFIT", "LOSS"):
        raise ValueError("Daily lock reason must be PROFIT or LOSS.")
    column = "profit_locked_at" if reason == "PROFIT" else "loss_locked_at"
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            cursor = connection.execute(
                f"UPDATE daily_guard SET {column}=COALESCE({column},?),close_status="
                "CASE WHEN close_status='CLOSED' THEN close_status ELSE 'CLOSING' END,updated_at=? WHERE day=? AND "
                f"{column} IS NULL",
                (now, now, day),
            )
            if cursor.rowcount:
                connection.execute(
                    "INSERT INTO daily_guard_events(day,action,detail,created_at) VALUES(?,?,?,?)",
                    (day, f"{reason}_LOCKED", str(detail)[:500], now),
                )
    return bool(cursor.rowcount)


def set_daily_close_status(day, status, detail="", increment_attempt=False):
    if status not in ("CLOSING", "CLOSE_FAILED", "CLOSED"):
        raise ValueError("Invalid daily close state.")
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            connection.execute(
                "UPDATE daily_guard SET close_status=?,close_attempts=close_attempts+?,updated_at=? WHERE day=?",
                (status, int(increment_attempt), now, day),
            )
            connection.execute(
                "INSERT INTO daily_guard_events(day,action,detail,created_at) VALUES(?,?,?,?)",
                (day, status, str(detail)[:500], now),
            )
    return get_daily_guard(day)


def invalidate_pending_group_signals(reason):
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH)) as connection:
        with connection:
            rows = connection.execute(
                "SELECT signal_id,owner_id,group_chat_id,group_message_id FROM signal_journal "
                "WHERE approval_status='PENDING'"
            ).fetchall()
            connection.execute(
                "UPDATE signal_journal SET approval_status='INVALIDATED_LOCK',updated_at=? "
                "WHERE approval_status='PENDING'",
                (now,),
            )
            connection.executemany(
                "INSERT INTO approval_events(signal_id,owner_id,action,chat_id,message_id,detail,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                [(row[0], row[1], "INVALIDATED_LOCK", row[2], row[3], str(reason)[:500], now) for row in rows],
            )
    return len(rows)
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


def save_order(pair, direction, lots, price, sl, tp, ticket, signal_id=None, risk_amount=None):
    run("INSERT INTO orders(created_at,pair,direction,lots,price,stop_loss,take_profit,ticket,signal_id,risk_amount)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (_now(), pair, direction, lots, price, sl, tp, ticket, signal_id, risk_amount))


def trading_day_window(now=None):
    utc_now = now or datetime.now(timezone.utc)
    local_now = utc_now.astimezone(ZoneInfo(config.TRADING_TIMEZONE))
    start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return (local_now.date().isoformat(), start_local.astimezone(timezone.utc).isoformat(timespec="seconds"),
            end_local.astimezone(timezone.utc).isoformat(timespec="seconds"))


def orders_today():
    _, start_utc, end_utc = trading_day_window()
    return run("SELECT COUNT(*) n FROM orders WHERE created_at>=? AND created_at<?",
               (start_utc, end_utc))[0][0]["n"]


def trade_history(limit=20):
    """Return the newest persisted bot-managed MT5 orders, including close details."""
    limit = max(1, min(int(limit), 100))
    return run(
        "SELECT created_at,pair,direction,lots,price,stop_loss,take_profit,ticket,status,closed_at,"
        "exit_price,profit_loss,r_multiple FROM orders ORDER BY id DESC LIMIT ?",
        (limit,),
    )[0]


def start_of_day_equity(current):
    local_now = datetime.fromisoformat(_now()).astimezone(ZoneInfo(config.TRADING_TIMEZONE))
    day = local_now.date().isoformat()

    # Preserve an existing baseline, including after a restart.
    existing = run("SELECT equity FROM day_equity WHERE day=?", (day,))[0]
    if existing:
        return existing[0]["equity"]

    # Never invent a daily starting balance after the initialization window.
    seconds_since_midnight = local_now.hour * 3600 + local_now.minute * 60 + local_now.second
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


def set_day_equity_if_missing(equity):
    """Record today's starting equity if not already set (never overwrites)."""
    day = datetime.fromisoformat(_now()).astimezone(ZoneInfo(config.TRADING_TIMEZONE)).date().isoformat()
    run("INSERT OR IGNORE INTO day_equity(day,equity) VALUES(?,?)", (day, equity))
    return run("SELECT equity FROM day_equity WHERE day=?", (day,))[0][0]["equity"]


def today_baseline():
    day = datetime.fromisoformat(_now()).astimezone(ZoneInfo(config.TRADING_TIMEZONE)).date().isoformat()
    rows = run("SELECT equity FROM day_equity WHERE day=?", (day,))[0]
    return rows[0]["equity"] if rows else None


def open_order_tickets():
    return run(
        "SELECT * FROM orders WHERE COALESCE(closed_notified, 0)=0 AND ticket IS NOT NULL ORDER BY id"
    )[0]


def bot_order_tickets():
    return run("SELECT id,ticket,pair,direction,lots,price,stop_loss,created_at,status FROM orders "
               "WHERE ticket IS NOT NULL ORDER BY id")[0]


def mark_order_notified(order_id, profit_loss=None, exit_price=None):
    rows = run("SELECT signal_id,risk_amount FROM orders WHERE id=?", (order_id,))[0]
    if not rows:
        return
    order = rows[0]
    r_multiple = profit_loss / order["risk_amount"] if profit_loss is not None and order["risk_amount"] else None
    outcome = "CLOSED" if profit_loss is not None else "CLOSED_UNKNOWN"
    run("UPDATE orders SET closed_notified=1,status=?,closed_at=?,exit_price=?,profit_loss=?,r_multiple=? WHERE id=?",
        (outcome, _now(), exit_price, profit_loss, r_multiple, order_id))
    if order["signal_id"] is not None:
        now = _now()
        run("UPDATE signal_journal SET approval_status=?,final_outcome=?,profit_loss=?,r_multiple=?,updated_at=? "
            "WHERE signal_id=?",
            (outcome, f"exit={exit_price}" if exit_price is not None else "closed", profit_loss,
             r_multiple, now, order["signal_id"]))
        run("INSERT INTO approval_events(signal_id,action,detail,created_at) VALUES(?,?,?,?)",
            (order["signal_id"], "CLOSED", f"pnl={profit_loss};r={r_multiple}", now))


def save_global_news_item(item):
    """Insert a normalized headline once; unchanged items are never reprocessed."""
    now = _now()
    _, _, changed = run(
        "INSERT OR IGNORE INTO global_news(fingerprint,feed_category,publisher,publisher_url,headline,url,snippet,"
        "published_at,retrieved_at,region,currencies,instruments,category,reliability,analysis_status) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (item["fingerprint"], item["feed_category"], item.get("publisher"), item.get("publisher_url"),
         item["headline"], item["url"], item.get("snippet"), item.get("published_at"), now,
         item.get("region"), json.dumps(item.get("currencies", [])),
         json.dumps(item.get("instruments", [])), item.get("category"),
         item.get("reliability", "named-publisher"), "pending"),
    )
    rows = run("SELECT * FROM global_news WHERE fingerprint=?", (item["fingerprint"],))[0]
    return dict(rows[0]) if rows else None, changed == 1


def pending_global_news(limit=8):
    rows = run("SELECT * FROM global_news WHERE analysis_status='pending' ORDER BY retrieved_at,id LIMIT ?",
               (max(1, min(int(limit), 20)),))[0]
    return [dict(row) for row in rows]


def recent_global_news(pair=None, limit=12, hours=48, now=None):
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(hours=hours)
    args = [cutoff.isoformat(timespec="seconds")]
    sql = "SELECT * FROM global_news WHERE COALESCE(published_at,retrieved_at)>=?"
    if pair:
        sql += " AND instruments LIKE ?"
        args.append(f"%{pair.upper()}%")
    sql += " ORDER BY COALESCE(published_at,retrieved_at) DESC,id DESC LIMIT ?"
    args.append(max(1, min(int(limit), 100)))
    rows = run(sql, tuple(args))[0]
    result = []
    for row in rows:
        item = dict(row)
        item["currencies"] = json.loads(item["currencies"] or "[]")
        item["instruments"] = json.loads(item["instruments"] or "[]")
        item["analysis"] = json.loads(item["analysis_json"]) if item["analysis_json"] else None
        result.append(item)
    return result


def finish_global_news_analysis(news_id, analysis=None, status="unavailable"):
    if status not in ("complete", "unavailable", "invalid"):
        raise ValueError("Invalid global-news analysis status.")
    run("UPDATE global_news SET analysis_json=?,analysis_status=? WHERE id=? AND analysis_status='pending'",
        (json.dumps(analysis, ensure_ascii=False, sort_keys=True) if analysis is not None else None,
         status, news_id))


def link_global_news_to_signal(news_ids, signal_id, influenced=False):
    if signal_id is None:
        return 0
    now = _now()
    with closing(sqlite3.connect(config.DB_PATH, timeout=10)) as connection:
        with connection:
            ids = sorted(set(int(item_id) for item_id in news_ids))
            connection.executemany(
                "INSERT OR IGNORE INTO global_news_signal_links(news_id,signal_id,influenced_filter,created_at) "
                "VALUES(?,?,?,?)",
                [(item_id, signal_id, int(influenced), now) for item_id in ids],
            )
            if influenced and ids:
                connection.executemany("UPDATE global_news SET influenced_filter=1 WHERE id=?", [(i,) for i in ids])
    return len(ids)


def global_news_signal_outcomes(limit=500):
    """Return auditable news-to-signal links with any recorded journal outcome."""
    rows = run(
        "SELECT g.category,g.reliability,g.influenced_filter,l.influenced_filter AS link_influenced,"
        "j.approval_status,j.final_outcome,j.r_multiple,j.profit_loss "
        "FROM global_news_signal_links l JOIN global_news g ON g.id=l.news_id "
        "LEFT JOIN signal_journal j ON j.signal_id=l.signal_id "
        "ORDER BY l.created_at DESC LIMIT ?", (max(1, min(int(limit), 5000)),)
    )[0]
    return [dict(row) for row in rows]
