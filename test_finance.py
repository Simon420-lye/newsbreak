"""newsBreak finance, offline tests: sample feeds, a fake Discord, a temporary database. Run: python -m pytest -q"""
import importlib
import json
from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime.now(timezone.utc)
fmt = lambda d: d.strftime("%a, %d %b %Y %H:%M:%S GMT")


def rss(items):
    body = "".join(f"<item><title>{t}</title><link>https://example.com/{i}</link><pubDate>{fmt(d)}</pubDate>"
                   f"<description><![CDATA[<p>{t}</p>]]></description></item>" for i, (t, d) in enumerate(items))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCE_DB_PATH", str(tmp_path / "t.sqlite"))
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.test/webhook")
    monkeypatch.setenv("FINANCE_WORKER", "0")
    import finance.config, finance.store, finance.alerts, finance.worker, finance.feeds, finance.classify
    for m in (finance.config, finance.store, finance.classify, finance.feeds, finance.alerts, finance.worker):
        importlib.reload(m)
    import finance as desk
    sent = []

    class R:
        status_code = 204
        text = ""
        def json(self): return {}
    monkeypatch.setattr(finance.alerts.requests, "post", lambda url, json=None, timeout=None: sent.append(json) or R())
    finance.store.init()
    finance.worker.STATE.update(warm=False, prices={})
    return finance, sent


# ── parsing ──────────────────────────────────────────────────────────
def test_parse_rss_atom_and_google_news(desk):
    d, _ = desk
    items = d.feeds.parse_feed(rss([("US CPI 3.4% vs 3.2% expected", NOW)]), {"name": "InvestingLive", "weight": 1})
    assert items[0]["title"] == "US CPI 3.4% vs 3.2% expected" and items[0]["summary"] == "US CPI 3.4% vs 3.2% expected"
    atom = f'''<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>Gold hits record high</title>
      <link href="https://ex.com/a"/><updated>{NOW.isoformat()}</updated><summary>s</summary></entry></feed>'''.encode()
    a = d.feeds.parse_feed(atom, {"name": "Atom", "weight": 1})
    assert a[0]["url"] == "https://ex.com/a"
    g = f'''<rss><channel><item><title>Gold jumps 2% after Fed - Reuters</title><link>https://news.google.com/x</link>
      <pubDate>{fmt(NOW)}</pubDate><source url="https://reuters.com">Reuters</source></item></channel></rss>'''.encode()
    gi = d.feeds.parse_feed(g, {"name": "Google News: gold", "weight": .7})
    assert gi[0]["title"] == "Gold jumps 2% after Fed" and gi[0]["source"] == "Reuters"
    assert d.feeds.parse_feed(b"not xml at all", {"name": "bad"}) == []


def test_parse_calendar(desk):
    d, _ = desk
    rows = [{"title": "CPI m/m", "country": "USD", "date": "2026-12-10T08:30:00-05:00", "impact": "High",
             "forecast": "0.3%", "previous": "0.2%"}, {"title": "broken", "country": "USD", "date": "nope"}]
    ev = d.feeds.parse_calendar(rows)
    assert len(ev) == 1 and ev[0]["time"] == "2026-12-10T13:30:00+00:00" and ev[0]["impact"] == "High"


# ── classification ───────────────────────────────────────────────────
@pytest.mark.parametrize("title,gold,alert", [
    ("Fed raises rates by 25 bps to 4.00%-4.25%", "bearish", "Tier-1 release"),
    ("US November CPI 3.4% y/y vs 3.2% expected", "bearish", "Tier-1 release"),
    ("US November CPI 2.9% y/y vs 3.2% expected", "bullish", "Tier-1 release"),
    ("US November non-farm payrolls -6K vs +90K expected", "bullish", "Tier-1 release"),
    ("Missile attack on Gulf oil facility sends gold to record high", "bullish", "Geopolitical shock"),
    ("Gold slips as dollar firms ahead of Fed decision", "bearish", None),
])
def test_classify(desk, title, gold, alert):
    d, _ = desk
    c = d.classify.classify(title, "", 1.0, "macro")
    assert c["gold"] == gold and c["alert"] == alert


def test_irrelevant_and_routine(desk):
    d, _ = desk
    assert not d.classify.classify("New restaurant opens downtown")["relevant"]
    c = d.classify.classify("Federal Reserve Board announces approval of application by First Bancorp", "", 1, "official")
    assert c["score"] <= 25 and c["alert"] is None


# ── the alert pipeline ───────────────────────────────────────────────
WARM = {"A": rss([("Gold steady in quiet trade", NOW - timedelta(days=1))])}


def run(d, monkeypatch, feeds):
    monkeypatch.setattr(d.config, "SOURCES", [{"name": n, "url": n, "weight": 1.0, "kind": "macro"} for n in feeds])
    monkeypatch.setattr(d.feeds, "_get", lambda url, timeout=15: type("R", (), {"content": feeds[url]})())
    return d.worker.news_cycle()


def test_warmup_sends_nothing_then_alerts_new_tier1(desk, monkeypatch):
    d, sent = desk
    first = {"A": rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW - timedelta(minutes=5))])}
    assert run(d, monkeypatch, first) == 1 and sent == [] and d.worker.STATE["warm"]
    second = {"A": rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW - timedelta(minutes=5)),
                        ("Fed raises rates by 25 bps to 4.00%-4.25%", NOW - timedelta(minutes=1))])}
    run(d, monkeypatch, second)
    assert len(sent) == 1 and "Fed raises rates" in sent[0]["embeds"][0]["title"]
    assert sent[0]["embeds"][0]["title"].startswith("HIGH ALERT")


def test_same_story_from_many_outlets_alerts_once(desk, monkeypatch):
    d, sent = desk
    run(d, monkeypatch, WARM)
    feeds = {"A": rss([("Missile attack on Gulf oil facility sends gold to record high", NOW)]),
             "B": rss([("Gold hits record high after missile attack on Gulf oil facility", NOW)]),
             "C": rss([("Missile attack on Gulf oil facility lifts gold to a record high", NOW)])}
    run(d, monkeypatch, feeds)
    assert len(sent) == 1
    top = [n for n in d.store.recent_news() if "missile" in n["title"].lower()]
    assert len(top) == 1 and top[0]["sources"] == 3


def test_empty_first_pass_does_not_finish_warmup(desk, monkeypatch):
    d, sent = desk
    run(d, monkeypatch, {"A": b"<rss><channel></channel></rss>"})
    assert d.worker.STATE["warm"] is False
    run(d, monkeypatch, {"A": rss([("Fed raises rates by 25 bps to 4.00%-4.25%", NOW)])})
    assert sent == [] and d.worker.STATE["warm"] is True        # this pass is the warm-up: stored, not sent


def test_old_news_never_alerts(desk, monkeypatch):
    d, sent = desk
    run(d, monkeypatch, WARM)
    run(d, monkeypatch, {"A": rss([("Fed raises rates by 25 bps to 4.00%-4.25%", NOW - timedelta(hours=3))])})
    assert sent == []


def test_rate_limit_but_tier1_always_goes(desk, monkeypatch):
    d, sent = desk
    monkeypatch.setattr(d.config, "MAX_ALERTS_PER_HOUR", 2)
    run(d, monkeypatch, WARM)
    shocks = [(t, NOW) for t in ("Missile attack on Basra oil port lifts bullion",
                                  "Russia launches invasion of Baltic border towns",
                                  "Nuclear plant airstrike reported in Zaporizhzhia region",
                                  "Bitcoin plunges 9% as Binance halts withdrawals")]
    run(d, monkeypatch, {"A": rss(shocks)})
    assert len(sent) == 2
    run(d, monkeypatch, {"A": rss(shocks + [("US November CPI 3.4% y/y vs 3.2% expected", NOW)])})
    assert len(sent) == 3 and "CPI" in sent[-1]["embeds"][0]["title"]


def test_event_warning_once(desk):
    d, sent = desk
    t = (NOW + timedelta(minutes=20)).isoformat()
    d.store.upsert_events([{"id": "e1", "title": "CPI m/m", "country": "USD", "time": t, "impact": "High", "forecast": "0.3%", "previous": "0.2%"},
                           {"id": "e2", "title": "Minor thing", "country": "USD", "time": t, "impact": "Low", "forecast": "", "previous": ""},
                           {"id": "e3", "title": "Later CPI", "country": "USD", "time": (NOW + timedelta(hours=5)).isoformat(), "impact": "High", "forecast": "", "previous": ""}])
    d.worker.event_warnings(); d.worker.event_warnings()
    assert len(sent) == 1 and "CPI m/m" in sent[0]["embeds"][0]["title"]
    assert "bearish gold" in json.dumps(sent[0])


def test_price_move_alert_with_cooldown(desk, monkeypatch):
    d, sent = desk
    d.worker.STATE["warm"] = True
    with d.store.db() as con:
        con.execute("INSERT INTO prices VALUES ('gold', ?, 3800)", ((NOW - timedelta(minutes=70)).isoformat(),))
    monkeypatch.setattr(d.feeds, "fetch_prices", lambda: {"gold": {"price": 3850.0, "change_24h": 1.3}})
    d.worker.price_cycle(); d.worker.price_cycle()
    assert len(sent) == 1 and "+1.32%" in sent[0]["embeds"][0]["title"]


def test_no_webhook_logs_but_does_not_crash(desk, monkeypatch):
    d, sent = desk
    monkeypatch.setattr(d.config, "DISCORD_WEBHOOK_URL", "")
    assert d.alerts.send("news", "x", {"title": "x"}) is False and sent == []


# ── web ──────────────────────────────────────────────────────────────
def make_app():
    from pathlib import Path
    from flask import Flask
    import finance
    importlib.reload(finance)
    app = Flask(__name__, static_folder=str(Path(__file__).resolve().parent.parent / "static"), static_url_path="")
    app.register_blueprint(finance.bp)
    return app


def test_finance_routes_and_password(desk, monkeypatch):
    d, sent = desk
    c = make_app().test_client()
    assert c.get("/api/finance/health").status_code == 200
    page = c.get("/finance")
    assert page.status_code == 200 and b"newsBreak" in page.data and b"/api/finance/news" in page.data
    assert c.get("/api/finance/news").get_json() == []
    assert isinstance(c.get("/api/finance/events").get_json(), list)
    assert c.post("/api/finance/test-discord").get_json()["ok"] is True and len(sent) == 1
    monkeypatch.setenv("FINANCE_PASSWORD", "s3cret")
    assert c.get("/finance").status_code == 401 and c.get("/api/finance/news").status_code == 401
    import base64
    h = {"Authorization": "Basic " + base64.b64encode(b"me:s3cret").decode()}
    assert c.get("/finance", headers=h).status_code == 200
    assert c.get("/api/finance/health").status_code == 200


def test_homepage_links_to_finance():
    from pathlib import Path
    html = (Path(__file__).resolve().parent.parent / "static" / "index.html").read_text()
    assert html.count('href="/finance"') == 2 and 'aria-current="page">Technology' in html
