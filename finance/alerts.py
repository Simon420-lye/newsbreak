"""Discord notifications for newsBreak finance, through a channel webhook (no bot needed)."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import requests

from . import config, store

log = logging.getLogger("desk.alerts")
RED, ORANGE, GREEN, BLUE, GOLD, GREY = 0xE53935, 0xFB8C00, 0x2E7D32, 0x1E88E5, 0xD4A72C, 0x78909C
ARROW = {"bullish": "🟢 ↑ bullish", "bearish": "🔴 ↓ bearish", "mixed": "⚪ ↔ mixed"}


def send(kind: str, title: str, embed: dict, mention: bool = False) -> bool:
    if not config.DISCORD_WEBHOOK_URL:
        log.info("[no webhook] %s: %s", kind, title)
        store.log_alert(kind, title, False)
        return False
    payload = {"username": "newsBreak finance", "embeds": [embed], "allowed_mentions": {"parse": []}}
    if mention and config.DISCORD_MENTION:
        payload["content"] = config.DISCORD_MENTION
        payload["allowed_mentions"] = {"parse": ["everyone"] if "@" in config.DISCORD_MENTION and "<" not in config.DISCORD_MENTION else ["users", "roles"]}
    ok = False
    for _ in range(3):
        try:
            r = requests.post(config.DISCORD_WEBHOOK_URL, json=payload, timeout=10)
            if r.status_code == 429:
                time.sleep(float(r.json().get("retry_after", 2)))
                continue
            ok = r.status_code < 300
            if not ok:
                log.warning("discord %s: %s", r.status_code, r.text[:200])
            break
        except Exception as e:
            log.warning("discord error: %s", e)
            time.sleep(2)
    store.log_alert(kind, title, ok)
    return ok


def news_alert(n: dict, reason: str) -> bool:
    level = "HIGH ALERT" if (n["score"] >= 85 or reason in ("Tier-1 release", "Geopolitical shock")) else "ALERT"
    color = RED if level == "HIGH ALERT" else ORANGE
    fields = [{"name": "Gold", "value": ARROW.get(n["gold"], n["gold"]), "inline": True},
              {"name": "Bitcoin", "value": ARROW.get(n["btc"], n["btc"]), "inline": True},
              {"name": "Impact", "value": f"{n['score']}/100", "inline": True},
              {"name": "Why", "value": (n.get("why") or "-")[:1000], "inline": False}]
    if n.get("sources", 1) > 1:
        fields.append({"name": "Confirmed by", "value": f"{n['sources']} sources", "inline": True})
    embed = {"title": f"{level} · {n['title']}"[:256], "url": n["url"] or None, "color": color, "fields": fields,
             "footer": {"text": f"{reason} · {n['source']} · scored by {n.get('by', 'rules')}"},
             "timestamp": n["published"]}
    return send("news", n["title"], embed, mention=(level == "HIGH ALERT"))


def event_alert(e: dict, minutes: int) -> bool:
    hot, cold = event_playbook(e["title"])
    embed = {"title": f"⏰ In {minutes} min: {e['country']} {e['title']}", "color": GOLD,
             "description": "High-impact release. Playbook rule: no new entries 30 min either side; "
                            "open trades at break-even or reduced.",
             "fields": [{"name": "Forecast", "value": e.get("forecast") or "-", "inline": True},
                        {"name": "Previous", "value": e.get("previous") or "-", "inline": True},
                        {"name": "If hotter / hawkish", "value": hot, "inline": False},
                        {"name": "If cooler / dovish", "value": cold, "inline": False}],
             "timestamp": e["time"]}
    return send("event", e["title"], embed, mention=True)


def move_alert(asset: str, pct: float, price: float, minutes: int) -> bool:
    name = "Gold" if asset == "gold" else "Bitcoin"
    up = pct > 0
    embed = {"title": f"{'🚀' if up else '📉'} {name} {pct:+.2f}% in {minutes} min, now ${price:,.0f}",
             "color": GREEN if up else RED,
             "description": "Unusual move. Check the site for the headline behind it before acting.",
             "timestamp": datetime.now(timezone.utc).isoformat()}
    return send("move", embed["title"], embed, mention=True)


def digest(top: list[dict], evs: list[dict], prices: dict) -> bool:
    px = " · ".join(f"{'Gold' if a == 'gold' else 'BTC'} ${p['price']:,.0f} ({p.get('change_24h', 0):+.1f}%)"
                    for a, p in prices.items())
    lines = [f"**{n['score']}** {n['title']} ({'gold ' + n['gold'] if 'gold' in n['assets'] or 'macro' in n['assets'] else ''}"
             f"{', btc ' + n['btc'] if 'btc' in n['assets'] or 'macro' in n['assets'] else ''})" for n in top[:6]]
    ev = [f"`{datetime.fromisoformat(e['time']).strftime('%a %H:%M UTC')}` {e['country']} {e['title']}" for e in evs[:8]]
    embed = {"title": "☀️ Morning desk brief", "color": BLUE,
             "description": (px + "\n\n**Top stories, last 24h**\n" + ("\n".join(lines) or "Quiet.") +
                             "\n\n**High-impact events, next 48h**\n" + ("\n".join(ev) or "None scheduled."))[:4000],
             "timestamp": datetime.now(timezone.utc).isoformat()}
    return send("digest", "Morning desk brief", embed)


def event_playbook(title: str) -> tuple[str, str]:
    t = title.lower()
    if any(k in t for k in ("cpi", "pce", "ppi", "inflation", "price index")):
        return ("Above forecast → rate-hike odds up, dollar up → usually bearish gold and BTC.",
                "Below forecast → rate odds down, dollar down → usually bullish gold and BTC.")
    if any(k in t for k in ("unemployment", "jobless", "claims")):
        return ("Lower than forecast (strong labour) → usually bearish gold and BTC.",
                "Higher than forecast (weak labour) → usually bullish gold and BTC.")
    if any(k in t for k in ("payroll", "employment change", "gdp", "retail sales", "ism", "pmi", "jolts")):
        return ("Above forecast (strong economy) → usually bearish gold and BTC.",
                "Below forecast (weak economy) → usually bullish gold and BTC.")
    if any(k in t for k in ("federal funds", "fomc", "rate decision", "cash rate", "main refinancing", "policy rate", "bank rate", "press conference", "statement")):
        return ("Hike or hawkish tone → yields and dollar up → usually bearish gold and BTC.",
                "Cut, pause or dovish tone → usually bullish gold and BTC.")
    return ("Stronger than expected → usually dollar up, gold down.", "Weaker than expected → usually dollar down, gold up.")
