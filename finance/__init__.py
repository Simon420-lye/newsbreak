"""newsBreak finance: gold, Bitcoin and market-moving macro news, with Discord alerts.

A Flask blueprint plus a background worker. api.py registers both:

    from finance import bp as finance_bp, start as start_finance
    app.register_blueprint(finance_bp)
    start_finance()

Routes:  /finance (the page)  ·  /api/finance/news  ·  /api/finance/events  ·  /api/finance/status
         /api/finance/test-discord (POST)  ·  /api/finance/health
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, Response, current_app, jsonify, request

from . import alerts, brain, config, store, worker

bp = Blueprint("finance", __name__)


def protected(fn):
    """Optional: set FINANCE_PASSWORD to lock the finance section (the tech homepage stays public)."""
    @wraps(fn)
    def wrap(*a, **k):
        pw = os.environ.get("FINANCE_PASSWORD", "") or config.SITE_PASSWORD
        if pw:
            auth = request.authorization
            if not auth or auth.password != pw:
                return Response("Password required", 401, {"WWW-Authenticate": 'Basic realm="newsBreak finance"'})
        return fn(*a, **k)
    return wrap


@bp.get("/finance")
@protected
def page():
    return current_app.send_static_file("finance.html")


@bp.get("/api/finance/health")
def health():
    return {"ok": True, "warm": worker.STATE["warm"], "last_news": worker.STATE["last_news"]}


@bp.get("/api/finance/news")
@protected
def news():
    hours = min(request.args.get("hours", 72, type=int), 168)
    return jsonify(store.recent_news(hours=hours))


@bp.get("/api/finance/events")
@protected
def events():
    evs = [e for e in store.events(days_back=0.5, days_ahead=7) if e["impact"] in ("High", "Medium")]
    for e in evs:
        e["if_hot"], e["if_cold"] = alerts.event_playbook(e["title"])
        e["watched"] = e["country"] in config.EVENT_COUNTRIES
    return jsonify(evs)


@bp.get("/api/finance/status")
@protected
def status():
    s = worker.STATE
    return jsonify({"prices": s["prices"], "last_news": s["last_news"], "last_calendar": s["last_calendar"],
                    "started": s["started"], "warm": s["warm"], "errors": s["errors"],
                    "discord": bool(config.DISCORD_WEBHOOK_URL), "claude": bool(config.ANTHROPIC_API_KEY),
                    "alert_score": config.ALERT_SCORE, "watch_score": config.WATCH_SCORE,
                    "alerts": store.recent_alerts(15), "now": datetime.now(timezone.utc).isoformat(),
                    "burst": s["burst"], "speed": store.latency(24), "brain": brain.usage(),
                    "big_picture": store.kv_get("big_picture")})


@bp.post("/api/finance/test-discord")
@protected
def test_discord():
    ok = alerts.send("test", "Test", {"title": "✅ newsBreak finance is connected",
                                      "description": "High-impact news, event warnings and big price moves will arrive here.",
                                      "color": alerts.GOLD, "timestamp": datetime.now(timezone.utc).isoformat()})
    return jsonify({"ok": ok, "configured": bool(config.DISCORD_WEBHOOK_URL)})


def start():
    """Start the background worker (news, prices, calendar, alerts). Safe to call more than once."""
    if os.environ.get("FINANCE_WORKER", "1") == "1":
        worker.start()
    else:
        store.init()
