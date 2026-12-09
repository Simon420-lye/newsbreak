"""The background loop: news + prices every few minutes, the calendar hourly, alerts as they happen.

Safety rules against spam:
  - warm-up: the first news pass after a start stores everything and alerts nothing
  - never alert on a story older than ALERT_MAX_AGE_MIN
  - one alert per story cluster (the same news from 5 outlets = 1 alert, with "confirmed by 5")
  - at most MAX_ALERTS_PER_HOUR news alerts (tier-1 releases always go through)
  - price-move alerts at most once per 2 hours per asset
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import alerts, classify, config, feeds, store

log = logging.getLogger("desk.worker")
STATE = {"started": None, "last_news": None, "last_calendar": None, "last_prices": None, "errors": 0, "warm": False,
         "prices": {}}


def should_alert(n: dict, reason: str | None) -> str | None:
    """Returns the alert reason, or None."""
    if not STATE["warm"]:
        return None
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(n["published"])).total_seconds() / 60
    if age > config.ALERT_MAX_AGE_MIN:
        return None
    if store.cluster_alerted(n["cluster"]):
        return None
    if not reason and n["score"] >= config.ALERT_SCORE:
        reason = "High impact score"
    if not reason and n.get("sources", 1) >= 3 and n["score"] >= config.WATCH_SCORE:
        reason = f"Confirmed by {n['sources']} sources"
    if not reason:
        return None
    if reason != "Tier-1 release" and store.alerts_last_hour() >= config.MAX_ALERTS_PER_HOUR:
        log.info("rate limit: skipped alert %s", n["title"])
        return None
    return reason


def news_cycle():
    items = feeds.fetch_news()
    if not items:                       # every source failed: don't finish warm-up on an empty pass
        log.warning("news cycle got nothing from any source")
        return 0
    items.sort(key=lambda x: x["published"])
    new = 0
    for it in items:
        c = classify.classify(it["title"], it["summary"], it["weight"], it["kind"])
        if not c.get("relevant"):
            continue
        is_new, head = store.add_news(it, c)
        if not is_new:
            continue
        new += 1
        row = {**it, **c, "cluster": head["cluster"] if head else it["id"], "sources": head["sources"] if head else 1}
        if STATE["warm"] and (c["score"] >= config.WATCH_SCORE or c.get("alert")):
            better = classify.refine_with_claude(it)
            if better:
                row.update(score=max(better["score"], c["score"] if c.get("tier1") else 0) or better["score"],
                           gold=better["gold"], btc=better["btc"], why=better["why"], by="claude")
                store.update_news(it["id"], score=row["score"], gold=row["gold"], btc=row["btc"], why=row["why"], by="claude")
        reason = should_alert(row, c.get("alert"))
        if reason and alerts.news_alert(row, reason):
            store.update_news(it["id"], alerted=1)
    STATE["last_news"] = datetime.now(timezone.utc).isoformat()
    if not STATE["warm"]:
        STATE["warm"] = True
        log.info("warm-up done: %d stories stored, alerts are live from now", new)
    return new


def calendar_cycle():
    evs = feeds.fetch_calendar()
    if evs:
        store.upsert_events(evs)
    STATE["last_calendar"] = datetime.now(timezone.utc).isoformat()


def event_warnings():
    now = datetime.now(timezone.utc)
    for e in store.events(days_back=0.05, days_ahead=1):
        if e["impact"] != "High" or e["country"] not in config.EVENT_COUNTRIES or e["warned"]:
            continue
        mins = (datetime.fromisoformat(e["time"]) - now).total_seconds() / 60
        if 0 < mins <= config.EVENT_WARN_MIN:
            alerts.event_alert(e, round(mins))
            store.mark_event(e["id"], 1)


def price_cycle():
    p = feeds.fetch_prices()
    if not p:
        return
    STATE["prices"] = p
    STATE["last_prices"] = datetime.now(timezone.utc).isoformat()
    for asset, limit in (("gold", config.GOLD_MOVE_PCT), ("btc", config.BTC_MOVE_PCT)):
        if asset not in p:
            continue
        store.add_price(asset, p[asset]["price"])
        before = store.price_ago(asset, 60)
        if not before or not STATE["warm"]:
            continue
        pct = (p[asset]["price"] / before - 1) * 100
        last = store.kv_get(f"move_{asset}")
        recent = last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(hours=2)
        if abs(pct) >= limit and not recent:
            alerts.move_alert(asset, pct, p[asset]["price"], 60)
            store.kv_set(f"move_{asset}", datetime.now(timezone.utc).isoformat())


def maybe_digest():
    if config.DIGEST_HOUR < 0:
        return
    local = datetime.now(ZoneInfo(config.TIMEZONE))
    if local.hour != config.DIGEST_HOUR or local.weekday() >= 5:
        return
    if store.kv_get("digest_day") == local.date().isoformat():
        return
    top = sorted(store.recent_news(hours=24), key=lambda n: -n["score"])[:6]
    evs = [e for e in store.events(days_back=0, days_ahead=2) if e["impact"] == "High" and e["country"] in config.EVENT_COUNTRIES]
    alerts.digest(top, evs, STATE["prices"])
    store.kv_set("digest_day", local.date().isoformat())


def loop():
    STATE["started"] = datetime.now(timezone.utc).isoformat()
    next_cal = 0.0
    while True:
        t0 = time.time()
        for name, fn in (("calendar", calendar_cycle) if t0 >= next_cal else (None, None),
                         ("prices", price_cycle), ("news", news_cycle), ("events", event_warnings), ("digest", maybe_digest)):
            if fn is None:
                continue
            try:
                fn()
            except Exception:
                STATE["errors"] += 1
                log.exception("%s cycle failed", name)
        if t0 >= next_cal:
            next_cal = t0 + config.CALENDAR_EVERY_MIN * 60
        time.sleep(max(10.0, config.FETCH_EVERY_MIN * 60 - (time.time() - t0)))


_started = False
_lock = threading.Lock()


def start():
    global _started
    with _lock:
        if _started:
            return
        _started = True
    store.init()
    threading.Thread(target=loop, name="desk-worker", daemon=True).start()
    log.info("worker started")
