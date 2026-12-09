"""Brain (Claude editor), plain-language fallback, burst mode and speed measurement. Offline: Claude and Discord are faked."""
import importlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

NOW = datetime.now(timezone.utc)
fmt = lambda d: d.strftime("%a, %d %b %Y %H:%M:%S GMT")


def rss(items):
    body = "".join(f"<item><title>{t}</title><link>https://example.com/{i}</link><pubDate>{fmt(d)}</pubDate></item>"
                   for i, (t, d) in enumerate(items))
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'.encode()


class Fake:
    """Stands in for requests.post: Claude calls get scripted answers, everything else is Discord."""
    def __init__(self):
        self.discord, self.claude_prompts, self.claude_answer = [], [], None

    def __call__(self, url, json=None, timeout=None, headers=None):
        fake = self

        class R:
            status_code = 200 if "anthropic" in url else 204
            text = ""
            def raise_for_status(self): pass
            def json(self):
                return {"content": [{"type": "text", "text": fake.claude_answer(fake.claude_prompts[-1])}]}
        if "anthropic" in url:
            self.claude_prompts.append(json["messages"][0]["content"])
        else:
            self.discord.append(json)
        return R()


@pytest.fixture
def fin(tmp_path, monkeypatch):
    monkeypatch.setenv("FINANCE_DB_PATH", str(tmp_path / "t.sqlite"))
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.test/webhook")
    monkeypatch.setenv("FINANCE_WORKER", "0")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    import finance.config, finance.store, finance.classify, finance.feeds, finance.alerts, finance.brain, finance.worker
    for m in (finance.config, finance.store, finance.classify, finance.feeds, finance.alerts, finance.brain, finance.worker):
        importlib.reload(m)
    import finance
    fake = Fake()
    monkeypatch.setattr(finance.alerts.requests, "post", fake)
    finance.store.init()
    finance.worker.STATE.update(warm=False, prices={}, burst=False, picture_dirty=True)
    return finance, fake


def with_key(fin, monkeypatch, answer):
    f, fake = fin
    monkeypatch.setattr(f.config, "ANTHROPIC_API_KEY", "sk-test")
    fake.claude_answer = answer
    return f, fake


def run(f, monkeypatch, feeds, sources=None, full=True):
    monkeypatch.setattr(f.config, "SOURCES", [{"name": n, "url": n, "weight": 1.0, "kind": "macro", "fast": n.startswith("fast")} for n in feeds])
    monkeypatch.setattr(f.feeds, "_get", lambda url, timeout=15: type("R", (), {"content": feeds[url]})())
    return f.worker.news_cycle(sources, full=full)


WARM = {"A": rss([("Gold steady in quiet trade", NOW - timedelta(days=1))])}


# ── fallback: plain words without Claude ─────────────────────────────
def test_fallback_gives_plain_sentence_and_importance(fin, monkeypatch):
    f, fake = fin
    run(f, monkeypatch, WARM)
    run(f, monkeypatch, {"A": rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW)])})
    n = [x for x in f.store.recent_news() if "CPI" in x["title"]][0]
    assert n["importance"] == 5 and n["keep"] == 1 and n["brain"] == 0
    assert "faster than experts expected" in n["simple"] and "gold often drops" in n["simple"]
    assert fake.claude_prompts == []                       # no key -> no Claude calls


@pytest.mark.parametrize("title,needle", [
    ("Missile attack on Gulf oil facility sends gold to record high", "worried"),
    ("Bitcoin plunges 9% after exchange hack drains $400 million", "Bitcoin"),
    ("US dollar strengthens as yields rise", "dollar got stronger"),
    ("Central banks bought 40 tonnes of gold in October", "vaults"),
])
def test_simple_sentences_fit_the_story(fin, title, needle):
    f, _ = fin
    c = f.classify.classify(title, "", 1.0, "macro")
    assert needle in f.brain.simple_sentence(c)


# ── the brain ────────────────────────────────────────────────────────
def answer_by_title(rules):
    """Fake Claude: reads the numbered headlines out of the prompt and answers per headline."""
    def ans(prompt):
        out = []
        for line in prompt.splitlines():
            if line[:1].isdigit() and ". [" in line:
                i = int(line.split(".")[0])
                verdict = next((v for k, v in rules.items() if k in line), {"matters": False, "importance": 1})
                out.append({"i": i, "gold": "mixed", "btc": "mixed", "simple": "Plain words.", "pro": "Pro line.", **verdict})
        return json.dumps(out)
    return ans


def test_brain_filters_noise_and_keeps_what_matters(fin, monkeypatch):
    f, fake = with_key(fin, monkeypatch, answer_by_title({
        "Fed raises": {"matters": True, "importance": 5, "gold": "bearish", "simple": "Borrowing got pricier, gold may dip."},
        "dollar firms": {"matters": True, "importance": 3},
    }))
    run(f, monkeypatch, WARM)
    run(f, monkeypatch, {"A": rss([("Fed raises rates by 25 bps to 4.00%-4.25%", NOW),
                                   ("Gold edges lower as dollar firms", NOW),
                                   ("Analyst says gold could do anything next year", NOW)])})
    got = {n["title"]: n for n in f.store.recent_news()}
    fed = got["Fed raises rates by 25 bps to 4.00%-4.25%"]
    assert fed["brain"] == 1 and fed["importance"] == 5 and fed["simple"] == "Borrowing got pricier, gold may dip."
    assert got["Analyst says gold could do anything next year"]["keep"] == 0       # noise, filtered
    assert len(fake.claude_prompts) == 1                                         # one batched call, not one per story
    assert len(fake.discord) == 1 and "Fed raises" in fake.discord[0]["embeds"][0]["title"]


def test_brain_veto_blocks_a_rule_alert_but_never_a_tier1(fin, monkeypatch):
    f, fake = with_key(fin, monkeypatch, answer_by_title({}))     # the editor calls everything noise
    run(f, monkeypatch, WARM)
    run(f, monkeypatch, {"A": rss([("Missile attack on a fishing boat reported, officials say", NOW),
                                   ("US November CPI 3.4% y/y vs 3.2% expected", NOW)])})
    titles = [d["embeds"][0]["title"] for d in fake.discord]
    assert len(titles) == 1 and "CPI" in titles[0]


def test_brain_failure_falls_back_to_rules(fin, monkeypatch):
    f, fake = with_key(fin, monkeypatch, lambda p: "sorry, not JSON")
    run(f, monkeypatch, WARM)
    run(f, monkeypatch, {"A": rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW)])})
    n = [x for x in f.store.recent_news() if "CPI" in x["title"]][0]
    assert n["brain"] == 0 and n["simple"] and len(fake.discord) == 1
    assert f.brain.usage()["calls_today"] >= 1


def test_big_picture_claude_and_fallback(fin, monkeypatch):
    f, fake = fin
    run(f, monkeypatch, WARM)
    run(f, monkeypatch, {"A": rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW)])})
    f.worker.maybe_picture(force=True)
    pic = f.store.kv_get("big_picture")
    assert pic["by"] == "rules" and pic["gold_mood"] == "rainy" and "bad for gold" in pic["text"] and "CPI" in pic["text"]
    with_key(fin, monkeypatch, lambda p: json.dumps({"text": "Prices rose fast, so gold had a rough day.", "gold_mood": "rainy",
                                                     "btc_mood": "cloudy", "watch": "The Fed next week."}))
    f.worker.maybe_picture(force=True)
    pic = f.store.kv_get("big_picture")
    assert pic["by"] == "claude" and pic["text"].startswith("Prices rose fast")


# ── speed ────────────────────────────────────────────────────────────
def test_burst_window(fin):
    f, _ = fin
    t = NOW + timedelta(minutes=1)
    f.store.upsert_events([{"id": "e1", "title": "CPI m/m", "country": "USD", "time": t.isoformat(), "impact": "High", "forecast": "", "previous": ""}])
    assert f.worker.burst_active(NOW)                                  # 1 min before: on
    assert f.worker.burst_active(NOW + timedelta(minutes=9))           # 8 min after: on
    assert not f.worker.burst_active(NOW + timedelta(minutes=13))      # 12 min after: off
    assert not f.worker.burst_active(NOW - timedelta(minutes=5))       # 6 min before: off


def test_burst_pass_uses_fast_sources_and_keeps_warmup_rule(fin, monkeypatch):
    f, fake = fin
    feeds = {"fastA": rss([("Gold steady in quiet trade", NOW - timedelta(days=1))]), "slowB": rss([])}
    run(f, monkeypatch, feeds)                                         # warm-up (full pass)
    feeds["fastA"] = rss([("US November CPI 3.4% y/y vs 3.2% expected", NOW)])
    feeds["slowB"] = rss([("Fed raises rates by 25 bps to 4.00%-4.25%", NOW)])
    n = run(f, monkeypatch, feeds, sources=f.worker.fast_sources(), full=False)
    assert n == 1 and len(fake.discord) == 1 and "CPI" in fake.discord[0]["embeds"][0]["title"]


def test_latency_measures_and_ignores_warmup(fin):
    f, _ = fin
    for i, (delay, warm) in enumerate([(2, False), (4, False), (6, False), (600, True)]):
        it = {"id": f"x{i}", "title": f"Gold story number {i} about yields", "url": "", "source": "S", "feed": "Fast feed",
              "summary": "", "published": (NOW - timedelta(minutes=delay)).isoformat(), "weight": 1, "kind": "macro"}
        c = f.classify.classify(it["title"])
        f.store.add_news(it, c, warmup=warm)
    lat = f.store.latency()
    assert lat == [{"feed": "Fast feed", "n": 3, "median_min": 4.0, "p90_min": 6.0}]


def test_feeds_fetched_in_parallel(fin, monkeypatch):
    import time
    f, _ = fin
    srcs = [{"name": f"s{i}", "url": f"s{i}", "weight": 1, "kind": "macro"} for i in range(6)]
    def slow(url, timeout=15):
        time.sleep(0.3)
        return type("R", (), {"content": rss([(f"Gold news from {url}", NOW)])})()
    monkeypatch.setattr(f.feeds, "_get", slow)
    t0 = time.time()
    items = f.feeds.fetch_news(srcs)
    assert len(items) == 6 and time.time() - t0 < 1.0              # sequential would take 1.8 s


def test_old_database_is_upgraded(fin, tmp_path, monkeypatch):
    f, _ = fin
    path = tmp_path / "old.sqlite"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE news (id TEXT PRIMARY KEY, title TEXT, url TEXT, source TEXT, feed TEXT, summary TEXT, published TEXT, "
                "first_seen TEXT, assets TEXT, category TEXT, score INTEGER, gold TEXT, btc TEXT, why TEXT, by TEXT, alert_reason TEXT, "
                "cluster TEXT, sources INTEGER DEFAULT 1, alerted INTEGER DEFAULT 0)")
    con.commit(); con.close()
    monkeypatch.setattr(f.config, "DB_PATH", str(path))
    f.store.init()
    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(news)")}
    assert {"warmup", "importance", "keep", "simple", "brain"} <= cols


def test_status_api_has_new_fields(fin):
    from pathlib import Path
    from flask import Flask
    f, _ = fin
    importlib.reload(f)
    app = Flask(__name__, static_folder=str(Path(__file__).resolve().parent.parent / "static"), static_url_path="")
    app.register_blueprint(f.bp)
    st = app.test_client().get("/api/finance/status").get_json()
    assert {"speed", "brain", "burst", "big_picture"} <= set(st)
    assert st["brain"]["enabled"] is False


def test_latency_survives_odd_timestamps(fin):
    f, _ = fin
    with f.store.db() as con:
        con.execute("INSERT INTO news (id,title,feed,published,first_seen,warmup) VALUES ('a','t','F','2026-12-09 10:00:00','2026-12-09T10:03:00+00:00',0)")
        con.execute("INSERT INTO news (id,title,feed,published,first_seen,warmup) VALUES ('b','t','F','garbage','2026-12-09T10:03:00+00:00',0)")
    assert isinstance(f.store.latency(hours=10**5), list)
