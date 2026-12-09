"""SQLite storage. One connection per call keeps it safe across the web threads and the worker thread.

Render's disk is wiped on every deploy or restart. That's fine for news, and the scheduler's
warm-up rule (no alerts on the first pass after start) stops old stories being re-sent.
"""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS news (
  id TEXT PRIMARY KEY, title TEXT, url TEXT, source TEXT, feed TEXT, summary TEXT,
  published TEXT, first_seen TEXT, assets TEXT, category TEXT, score INTEGER,
  gold TEXT, btc TEXT, why TEXT, by TEXT, alert_reason TEXT, cluster TEXT, sources INTEGER DEFAULT 1,
  alerted INTEGER DEFAULT 0, warmup INTEGER DEFAULT 0,
  importance INTEGER, keep INTEGER, simple TEXT, brain INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS news_pub ON news(published);
CREATE TABLE IF NOT EXISTS events (
  id TEXT PRIMARY KEY, title TEXT, country TEXT, time TEXT, impact TEXT, forecast TEXT, previous TEXT,
  warned INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS prices (asset TEXT, t TEXT, price REAL);
CREATE TABLE IF NOT EXISTS alerts (t TEXT, kind TEXT, title TEXT, ok INTEGER);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


def now() -> datetime:
    return datetime.now(timezone.utc)


@contextmanager
def db():
    Path(config.DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DB_PATH, timeout=15)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


NEW_COLUMNS = {"warmup": "INTEGER DEFAULT 0", "importance": "INTEGER", "keep": "INTEGER",
               "simple": "TEXT", "brain": "INTEGER DEFAULT 0"}


def init():
    with db() as c:
        c.executescript(SCHEMA)
        have = {r[1] for r in c.execute("PRAGMA table_info(news)")}
        for col, typ in NEW_COLUMNS.items():          # upgrade a database made by an older version
            if col not in have:
                c.execute(f"ALTER TABLE news ADD COLUMN {col} {typ}")


def words(title: str) -> set[str]:
    stop = {"the", "a", "an", "to", "of", "in", "on", "for", "as", "and", "at", "by", "is", "with", "after", "vs", "from"}
    return {w for w in re.findall(r"[a-z0-9]+", title.lower()) if w not in stop and len(w) > 2}


def find_cluster(con, title: str, published: str, hours: int = 8) -> sqlite3.Row | None:
    """An earlier story about the same thing (>= 50% word overlap within a few hours)."""
    w = words(title)
    if len(w) < 3:
        return None
    since = (datetime.fromisoformat(published) - timedelta(hours=hours)).isoformat()
    for r in con.execute("SELECT * FROM news WHERE published >= ? ORDER BY published DESC LIMIT 400", (since,)):
        o = words(r["title"])
        if o and len(w & o) / min(len(w), len(o)) >= 0.5:
            return r
    return None


def add_news(item: dict, c: dict, warmup: bool = False) -> tuple[bool, sqlite3.Row | None]:
    """Insert a classified story. Returns (is_new, cluster_head). Duplicates and re-posts are merged."""
    with db() as con:
        if con.execute("SELECT 1 FROM news WHERE id=?", (item["id"],)).fetchone():
            return False, None
        head = find_cluster(con, item["title"], item["published"])
        cluster = head["cluster"] if head else item["id"]
        con.execute("INSERT INTO news (id,title,url,source,feed,summary,published,first_seen,assets,category,score,gold,btc,why,by,"
                    "alert_reason,cluster,warmup,importance,keep,simple) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (item["id"], item["title"], item["url"], item["source"], item["feed"], item["summary"], item["published"],
                     now().isoformat(), json.dumps(c["assets"]), c["category"], c["score"], c["gold"], c["btc"], c["why"],
                     c["by"], c.get("alert"), cluster, int(warmup), c.get("importance"), c.get("keep"), c.get("simple")))
        if head:
            n = con.execute("SELECT COUNT(DISTINCT source) FROM news WHERE cluster=?", (cluster,)).fetchone()[0]
            con.execute("UPDATE news SET sources=? WHERE cluster=?", (n, cluster))
            head = con.execute("SELECT * FROM news WHERE id=?", (head["id"],)).fetchone()
        return True, head


def update_news(id_: str, **f):
    with db() as con:
        con.execute(f"UPDATE news SET {', '.join(k + '=?' for k in f)} WHERE id=?", (*f.values(), id_))


def cluster_alerted(cluster: str) -> bool:
    with db() as con:
        return con.execute("SELECT 1 FROM news WHERE cluster=? AND alerted=1", (cluster,)).fetchone() is not None


def recent_news(hours: int = 72, limit: int = 300) -> list[dict]:
    since = (now() - timedelta(hours=hours)).isoformat()
    with db() as con:
        rows = con.execute("""SELECT * FROM news n WHERE published >= ? AND id = (
                                SELECT id FROM news m WHERE m.cluster = n.cluster ORDER BY score DESC, published ASC LIMIT 1)
                              ORDER BY published DESC LIMIT ?""", (since, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["assets"] = json.loads(d["assets"] or "[]")
        out.append(d)
    return out


def latency(hours: int = 24) -> list[dict]:
    """Measured delay per feed: how long after a story's publish time this server first saw it.
    Stories stored during warm-up (right after a restart) are left out: their delay says nothing about the feed."""
    since = (now() - timedelta(hours=hours)).isoformat()
    with db() as con:
        rows = con.execute("SELECT feed, published, first_seen FROM news WHERE warmup=0 AND first_seen >= ?", (since,)).fetchall()
    def ts(v):
        t = datetime.fromisoformat(str(v).replace(" ", "T"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    per = {}
    for r in rows:
        try:
            d = (ts(r["first_seen"]) - ts(r["published"])).total_seconds() / 60
        except (ValueError, TypeError):
            continue
        if -5 <= d <= 24 * 60:                          # skip broken timestamps
            per.setdefault(r["feed"], []).append(max(0.0, d))
    out = []
    for feed, ds in per.items():
        ds.sort()
        out.append({"feed": feed, "n": len(ds), "median_min": round(ds[len(ds) // 2], 1),
                    "p90_min": round(ds[min(len(ds) - 1, int(len(ds) * 0.9))], 1)})
    return sorted(out, key=lambda x: x["median_min"])


def upsert_events(evs: list[dict]):
    with db() as con:
        for e in evs:
            con.execute("""INSERT INTO events (id,title,country,time,impact,forecast,previous) VALUES (?,?,?,?,?,?,?)
                           ON CONFLICT(id) DO UPDATE SET forecast=excluded.forecast, previous=excluded.previous, impact=excluded.impact""",
                        (e["id"], e["title"], e["country"], e["time"], e["impact"], e["forecast"], e["previous"]))


def events(days_back: float = 1, days_ahead: float = 8) -> list[dict]:
    a, b = (now() - timedelta(days=days_back)).isoformat(), (now() + timedelta(days=days_ahead)).isoformat()
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM events WHERE time BETWEEN ? AND ? ORDER BY time", (a, b))]


def mark_event(id_: str, warned: int):
    with db() as con:
        con.execute("UPDATE events SET warned=? WHERE id=?", (warned, id_))


def add_price(asset: str, price: float):
    with db() as con:
        con.execute("INSERT INTO prices VALUES (?,?,?)", (asset, now().isoformat(), price))
        con.execute("DELETE FROM prices WHERE t < ?", ((now() - timedelta(days=2)).isoformat(),))


def price_ago(asset: str, minutes: int) -> float | None:
    t = (now() - timedelta(minutes=minutes)).isoformat()
    with db() as con:
        r = con.execute("SELECT price FROM prices WHERE asset=? AND t <= ? ORDER BY t DESC LIMIT 1", (asset, t)).fetchone()
    return r["price"] if r else None


def log_alert(kind: str, title: str, ok: bool):
    with db() as con:
        con.execute("INSERT INTO alerts VALUES (?,?,?,?)", (now().isoformat(), kind, title, int(ok)))


def alerts_last_hour() -> int:
    with db() as con:
        return con.execute("SELECT COUNT(*) FROM alerts WHERE kind='news' AND ok=1 AND t >= ?",
                           ((now() - timedelta(hours=1)).isoformat(),)).fetchone()[0]


def recent_alerts(limit: int = 20) -> list[dict]:
    with db() as con:
        return [dict(r) for r in con.execute("SELECT * FROM alerts ORDER BY t DESC LIMIT ?", (limit,))]


def kv_get(k: str, default=None):
    with db() as con:
        r = con.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
    return json.loads(r["v"]) if r else default


def kv_set(k: str, v):
    with db() as con:
        con.execute("INSERT INTO kv VALUES (?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))
