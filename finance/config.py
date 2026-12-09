"""newsBreak finance: all settings. Secrets and switches come from environment variables (Render > Environment)."""
from __future__ import annotations

import os
from pathlib import Path

_dotenv = Path(__file__).resolve().parent.parent / ".env"     # local runs only; Render uses its Environment tab
if _dotenv.exists():
    for _line in _dotenv.read_text().splitlines():
        if "=" in _line and not _line.lstrip().startswith("#"):
            _k, _v = _line.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip().strip('"').strip("'"))

env = os.environ.get


def _f(name, default):
    try:
        return float(env(name, default))
    except ValueError:
        return float(default)


DISCORD_WEBHOOK_URL = env("DISCORD_WEBHOOK_URL", "")          # Discord channel -> Integrations -> Webhooks
DISCORD_MENTION = env("DISCORD_MENTION", "")                    # e.g. "@here" or "<@YOUR_USER_ID>" for high alerts
# The brain (an AI editor). Set ONE key; the first one found is used.
#   GROQ_API_KEY      free tier, no card: console.groq.com            (recommended for $0)
#   GEMINI_API_KEY    free tier, no card: aistudio.google.com/apikey  ($0; free-tier prompts may be used by Google)
#   ANTHROPIC_API_KEY paid, about $2-10/month: console.anthropic.com
GROQ_API_KEY = env("GROQ_API_KEY", "")
GROQ_MODEL = env("GROQ_MODEL", "openai/gpt-oss-120b")
GEMINI_API_KEY = env("GEMINI_API_KEY", "")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-flash-latest")      # copy the exact id from AI Studio if this one is retired
ANTHROPIC_API_KEY = env("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = env("CLAUDE_MODEL", "claude-haiku-5-5")
BRAIN_MAX_CALLS_PER_DAY = int(_f("BRAIN_MAX_CALLS_PER_DAY", 90))  # stays inside free quotas; then the rules take over
BRAIN_MIN_SCORE = _f("BRAIN_MIN_SCORE", 40)                     # the AI only reads headlines the rules score at least this high
SITE_PASSWORD = env("SITE_PASSWORD", "")                        # optional: password-protect the website
DB_PATH = env("FINANCE_DB_PATH", str(Path(__file__).resolve().parent.parent / "data" / "finance.sqlite"))
TIMEZONE = env("TIMEZONE", "Europe/Oslo")                       # for the daily digest and display

FETCH_EVERY_MIN = _f("FETCH_EVERY_MIN", 3)                      # news + prices
BURST_EVERY_SEC = _f("BURST_EVERY_SEC", 20)                     # fast sources, around high-impact releases
BURST_BEFORE_MIN = _f("BURST_BEFORE_MIN", 2)                    # burst window: from 2 min before ...
BURST_AFTER_MIN = _f("BURST_AFTER_MIN", 10)                     # ... to 10 min after each release
BRAIN = env("BRAIN", "1") == "1"                                # use Claude as the editor when ANTHROPIC_API_KEY is set
BRAIN_BATCH = int(_f("BRAIN_BATCH", 20))                        # headlines per Claude call
BIG_PICTURE_EVERY_MIN = _f("BIG_PICTURE_EVERY_MIN", 60)
CALENDAR_EVERY_MIN = _f("CALENDAR_EVERY_MIN", 60)

# Alert thresholds
ALERT_SCORE = _f("ALERT_SCORE", 75)                             # news score 0-100 that triggers a HIGH alert
WATCH_SCORE = _f("WATCH_SCORE", 60)                             # shown as "watch" on the site, no alert
MAX_ALERTS_PER_HOUR = int(_f("MAX_ALERTS_PER_HOUR", 6))
ALERT_MAX_AGE_MIN = _f("ALERT_MAX_AGE_MIN", 45)                 # never alert on news older than this
EVENT_WARN_MIN = _f("EVENT_WARN_MIN", 30)                       # warn this many minutes before a high-impact event
EVENT_COUNTRIES = [c.strip() for c in env("EVENT_COUNTRIES", "USD,CNY,EUR").split(",") if c.strip()]
GOLD_MOVE_PCT = _f("GOLD_MOVE_PCT", 1.0)                        # alert if gold moves this much within 60 min
BTC_MOVE_PCT = _f("BTC_MOVE_PCT", 3.0)
DIGEST_HOUR = int(_f("DIGEST_HOUR", 7))                         # morning digest, local time (-1 = off)

# News sources. weight = how much a headline from this source counts (0-1).
# Add or remove freely; a dead feed is skipped and logged, never crashes the app.
SOURCES = [
    {"name": "InvestingLive", "fast": True, "url": "https://investinglive.com/feed/", "weight": 1.0, "kind": "macro"},
    {"name": "Federal Reserve", "fast": True, "url": "https://www.federalreserve.gov/feeds/press_all.xml", "weight": 1.0, "kind": "official"},
    {"name": "FXStreet", "fast": True, "url": "https://www.fxstreet.com/rss/news", "weight": 0.8, "kind": "macro"},
    {"name": "Cointelegraph", "url": "https://cointelegraph.com/rss", "weight": 0.7, "kind": "crypto"},
    {"name": "CoinDesk", "url": "https://www.coindesk.com/arc/outboundfeeds/rss/", "weight": 0.8, "kind": "crypto"},
    {"name": "CNBC Markets", "url": "https://www.cnbc.com/id/10000664/device/rss/rss.html", "weight": 0.8, "kind": "macro"},
    {"name": "ECB", "fast": True, "url": "https://www.ecb.europa.eu/rss/press.html", "weight": 0.9, "kind": "official"},
    {"name": "Google News: gold", "url": "https://news.google.com/rss/search?q=gold+price+when:1d&hl=en-US&gl=US&ceid=US:en", "weight": 0.7, "kind": "aggregator"},
    {"name": "Google News: bitcoin", "url": "https://news.google.com/rss/search?q=bitcoin+when:1d&hl=en-US&gl=US&ceid=US:en", "weight": 0.6, "kind": "aggregator"},
    {"name": "Google News: Fed", "url": "https://news.google.com/rss/search?q=Federal+Reserve+when:1d&hl=en-US&gl=US&ceid=US:en", "weight": 0.7, "kind": "aggregator"},
]

CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
