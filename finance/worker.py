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

from . import alerts, brain, classify, config, feeds, store

log = logging.getLogger("desk.worker")
STATE = {"started": None, "last_news": None, "last_calendar": None, "last_prices": None, "errors": 0, "warm": False,
         "prices": {}, "burst": False, "picture_dirty": True}


def should_alert(n: dict, reason: str | None) -> str | None:
    """Returns the alert reason, or None."""
    if not STATE["warm"]:
        return None
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(n["published"])).total_seconds() / 60
    if age > config.ALERT_MAX_AGE_MIN:
        return None
    if store.cluster_alerted(n["cluster"]):
        return None
    if n.get("brain") and reason != "Tier-1 release":
        if not n.get("keep") or (n.get("importance") or 0) < 4:
            return None                                  # the editor says it doesn't matter enough
        if not reason and n.get("importance") == 5:
            reason = "Editor: top importance"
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


def news_cycle(sources: list[dict] | None = None, full: bool = True) -> int:
    """One pass over the feeds. full=False is a fast-source burst pass around a release."""
    items = feeds.fetch_news(sources)
    if not items:                       # every source failed: don't finish warm-up on an empty pass
        if full:
            log.warning("news cycle got nothing from any source")
        return 0
    items.sort(key=lambda x: x["published"])
    warming = not STATE["warm"]
    new_rows = []
    for it in items:
        c = classify.classify(it["title"], it["summary"], it["weight"], it["kind"])
        if not c.get("relevant"):
            continue
        c.update(brain.fallback({**it, **c}))            # importance, keep, plain sentence from rules
        is_new, head = store.add_news(it, c, warmup=warming)
        if not is_new:
            continue
        new_rows.append({**it, **c, "cluster": head["cluster"] if head else it["id"],
                         "sources": head["sources"] if head else 1})

    # the editor reads what's new (on warm-up: only the 40 strongest of the last day, to keep it cheap)
    to_read = new_rows
    if warming:
        day = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        to_read = sorted([r for r in new_rows if r["published"] >= day], key=lambda r: -r["score"])[:40]
    verdicts = brain.triage(to_read)
    for r in new_rows:
        v = verdicts.get(r["id"])
        if v:
            r.update(v)
            store.update_news(r["id"], keep=v["keep"], importance=v["importance"], gold=v["gold"], btc=v["btc"],
                              simple=v["simple"], why=v["why"], brain=1, by="claude")
        if (r.get("importance") or 0) >= 4:
            STATE["picture_dirty"] = True

    for r in new_rows:
        reason = should_alert(r, r.get("alert"))
        if reason and alerts.news_alert(r, reason):
            store.update_news(r["id"], alerted=1)
    if full or new_rows:
        STATE["last_news"] = datetime.now(timezone.utc).isoformat()
    if warming and full:
        STATE["warm"] = True
        log.info("warm-up done: %d stories stored, alerts are live from now", len(new_rows))
    return len(new_rows)


def burst_active(now: datetime | None = None) -> bool:
    """True from BURST_BEFORE_MIN before to BURST_AFTER_MIN after a high-impact release we watch."""
    now = now or datetime.now(timezone.utc)
    for e in store.events(days_back=0.05, days_ahead=0.05):
        if e["impact"] != "High" or e["country"] not in config.EVENT_COUNTRIES:
            continue
        mins = (now - datetime.fromisoformat(e["time"])).total_seconds() / 60
        if -config.BURST_BEFORE_MIN <= mins <= config.BURST_AFTER_MIN:
            return True
    return False


def fast_sources() -> list[dict]:
    return [s for s in config.SOURCES if s.get("fast")]


def maybe_picture(force: bool = False):
    last = store.kv_get("big_picture") or {}
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(last["at"])).total_seconds() / 60 if last.get("at") else 1e9
    if not STATE["warm"] or not (force or STATE["picture_dirty"] or age >= config.BIG_PICTURE_EVERY_MIN):
        return
    if STATE["picture_dirty"] and age < 5 and not force:
        return                                           # at most one rewrite every 5 minutes
    pic = brain.big_picture(store.recent_news(hours=24), store.events(days_back=0, days_ahead=2), STATE["prices"])
    store.kv_set("big_picture", pic)
    STATE["picture_dirty"] = False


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
    next_cal = last_full = 0.0
    while True:
        t0 = time.time()
        steps = []
        if t0 >= next_cal:
            steps.append(("calendar", calendar_cycle))
            next_cal = t0 + config.CALENDAR_EVERY_MIN * 60
        if t0 - last_full >= config.FETCH_EVERY_MIN * 60:
            steps += [("prices", price_cycle), ("news", news_cycle)]
            last_full = t0
            STATE["burst"] = False
        elif STATE["warm"] and burst_active():
            STATE["burst"] = True
            steps.append(("burst", lambda: news_cycle(fast_sources(), full=False)))
        else:
            STATE["burst"] = False
        steps += [("events", event_warnings), ("digest", maybe_digest), ("picture", maybe_picture)]
        for name, fn in steps:
            try:
                fn()
            except Exception:
                STATE["errors"] += 1
                log.exception("%s step failed", name)
        # in a burst window wake every BURST_EVERY_SEC; otherwise check at least every 30 s
        # (so a burst window that opens is noticed quickly) until the next full pass is due
        if STATE["warm"] and burst_active():
            wait = config.BURST_EVERY_SEC
        else:
            wait = min(30.0, config.FETCH_EVERY_MIN * 60 - (time.time() - last_full))
        time.sleep(max(5.0, wait - (time.time() - t0) if STATE["burst"] else wait))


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
