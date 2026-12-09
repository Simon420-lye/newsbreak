"""The brain: an editor that decides which headlines matter, and explains them simply.

With ANTHROPIC_API_KEY set, Claude reads each batch of new headlines and returns, per story:
  matters     does a gold or Bitcoin trader need this in the next 24 hours?
  importance  1 (noise) .. 5 (moves markets today)
  gold / btc  bullish | bearish | mixed
  simple      one or two sentences a 10-year-old understands
  pro         one line for traders: the cause-and-effect chain
It also writes "the big picture": today's news in 2-3 plain sentences, with a weather mood per asset.

Without a key (or if a call fails) the same fields come from rules and plain-language templates,
so the page never goes blank. Every Claude call is counted so you can watch usage.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests

from . import config, store

log = logging.getLogger("finance.brain")
OK = {"bullish", "bearish", "mixed"}
MOODS = {"sunny", "cloudy", "rainy"}


def enabled() -> bool:
    return bool(config.ANTHROPIC_API_KEY) and config.BRAIN


def _count_call():
    day = datetime.now(timezone.utc).date().isoformat()
    u = store.kv_get("brain_usage", {}) or {}
    if u.get("day") != day:
        u = {"day": day, "calls": 0, "fails": 0}
    u["calls"] += 1
    store.kv_set("brain_usage", u)


def _count_fail():
    u = store.kv_get("brain_usage", {}) or {}
    u["fails"] = u.get("fails", 0) + 1
    store.kv_set("brain_usage", u)


def ask_claude(prompt: str, max_tokens: int = 2500) -> str | None:
    if not enabled():
        return None
    _count_call()
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=60, headers={
            "x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": config.CLAUDE_MODEL, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        return "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
    except Exception as e:
        log.warning("claude call failed: %s", str(e)[:200])
        _count_fail()
        return None


def _json(text: str | None, opener: str):
    if not text:
        return None
    closer = "]" if opener == "[" else "}"
    try:
        return json.loads(text[text.index(opener): text.rindex(closer) + 1])
    except (ValueError, json.JSONDecodeError):
        return None


# ── per-story triage ─────────────────────────────────────────────────
TRIAGE_PROMPT = """You are the news editor of a small trading desk that trades GOLD (main focus) and BITCOIN.
Your reader is busy and may be a beginner. Be strict: most headlines do NOT matter.

For each headline below, return ONLY a JSON array with one object per headline, in the same order:
{{"i": <number>, "matters": true|false, "importance": 1-5, "gold": "bullish|bearish|mixed", "btc": "bullish|bearish|mixed",
  "simple": "...", "pro": "..."}}

- matters: would a gold or Bitcoin trader need to know this in the next 24 hours?
- importance: 5 = moves markets today (Fed decision, CPI or jobs surprise, war, major exchange collapse);
  4 = likely to move gold or BTC; 3 = useful context; 2 = minor; 1 = noise.
- gold / btc: the usual first reaction of the price to this news. "mixed" if unclear or unrelated.
- simple: 1-2 short sentences a 10-year-old understands. Say what happened and what it may do to the gold
  (or Bitcoin) price, and why, in everyday words. No jargon. If you must use a term, explain it in the
  sentence. Under 35 words. No advice to buy or sell.
- pro: one sentence for traders, the cause-and-effect chain (e.g. "Hot CPI -> hike odds up -> real yields
  and USD up -> gold down"). Under 25 words.

Headlines (rule-based hints in brackets):
{lines}"""


def triage(rows: list[dict]) -> dict[str, dict]:
    """Returns {story_id: verdict}. Stories Claude couldn't judge are left out (callers use fallback())."""
    if not enabled() or not rows:
        return {}
    out = {}
    for start in range(0, len(rows), config.BRAIN_BATCH):
        batch = rows[start:start + config.BRAIN_BATCH]
        lines = "\n".join(
            f"{i}. [{r['source']}] {r['title']}" + (f" | {r['summary'][:160]}" if r.get("summary") else "")
            + f"  [rule: {r['category']}, score {r['score']}]" for i, r in enumerate(batch))
        data = _json(ask_claude(TRIAGE_PROMPT.format(lines=lines)), "[")
        if not isinstance(data, list):
            continue
        for d in data:
            try:
                r = batch[int(d["i"])]
            except (KeyError, ValueError, IndexError, TypeError):
                continue
            imp = max(1, min(5, int(d.get("importance", 1) or 1)))
            out[r["id"]] = {"keep": int(bool(d.get("matters"))), "importance": imp,
                            "gold": d.get("gold") if d.get("gold") in OK else r["gold"],
                            "btc": d.get("btc") if d.get("btc") in OK else r["btc"],
                            "simple": str(d.get("simple", ""))[:400] or fallback(r)["simple"],
                            "why": str(d.get("pro", ""))[:300] or r["why"], "brain": 1, "by": "claude"}
    return out


def importance_from_score(score: int, alert: str | None) -> int:
    if alert in ("Tier-1 release", "Geopolitical shock"):
        return 5
    return 5 if score >= 85 else 4 if score >= 75 else 3 if score >= 60 else 2 if score >= 45 else 1


def fallback(c: dict) -> dict:
    """Rule-based verdict + plain-language sentence, used when Claude isn't available."""
    imp = importance_from_score(c.get("score", 0), c.get("alert") or c.get("alert_reason"))
    return {"keep": int(imp >= 3), "importance": imp, "simple": simple_sentence(c)}


# Plain-language templates: (category, gold direction) -> sentence. {asset} = gold or Bitcoin.
SIMPLE = {
    ("fed", "bearish"): "America's central bank is making borrowing money more expensive. Savings then pay more, so gold, which pays nothing, often becomes less popular and can fall.",
    ("fed", "bullish"): "America's central bank is making borrowing money cheaper. That usually helps gold and Bitcoin go up.",
    ("fed", "mixed"): "News about America's central bank, which decides how expensive it is to borrow money. Its choices move gold and Bitcoin a lot.",
    ("inflation", "bearish"): "Prices in shops rose faster than experts expected. That can push the central bank to make borrowing more expensive, and gold often drops when that happens.",
    ("inflation", "bullish"): "Prices in shops rose more slowly than experts expected. That makes cheaper borrowing more likely, which often helps gold go up.",
    ("inflation", "mixed"): "News about how fast prices in shops are rising. This number decides a lot about where gold goes next.",
    ("jobs", "bearish"): "America's economy looks strong, with lots of jobs. That can keep borrowing expensive, which often pushes gold down.",
    ("jobs", "bullish"): "America's economy looks weaker than expected. That makes cheaper borrowing more likely, and gold often goes up.",
    ("jobs", "mixed"): "News about jobs and how well America's economy is doing. Big surprises here move gold.",
    ("usd", "bearish"): "The US dollar got stronger. Gold is priced in dollars, so it often gets cheaper when the dollar is strong.",
    ("usd", "bullish"): "The US dollar got weaker. Gold is priced in dollars, so it often gets more expensive when the dollar is weak.",
    ("usd", "mixed"): "News about the US dollar and interest rates on government loans. When these rise, gold usually falls, and the other way round.",
    ("geo", "bullish"): "Something scary is happening in the world. When people get worried, many buy gold because it feels safe.",
    ("geo", "bearish"): "A scary situation in the world is calming down. People feel safer, so they may sell some gold.",
    ("geo", "mixed"): "News about conflict or politics between countries. Big shocks make people buy gold to feel safe.",
    ("cb", "bullish"): "Countries' central banks are buying gold to keep in their vaults. Big buyers like this help hold the gold price up.",
    ("cb", "bearish"): "A central bank is selling gold or making money more expensive. That can push the gold price down.",
    ("cb", "mixed"): "News from a country's central bank, the bank that runs its money. Its decisions can move gold and currencies.",
    ("flows", "bullish"): "More money is flowing into gold funds. More buyers usually helps the price go up.",
    ("flows", "bearish"): "Money is flowing out of gold funds. Fewer buyers can push the price down.",
    ("flows", "mixed"): "News about how much money is going into or out of gold and crypto funds.",
    ("crypto", "bearish"): "Something bad happened in the crypto world, like a hack or a crackdown. That can scare people and push Bitcoin down.",
    ("crypto", "bullish"): "Good news for crypto, like new big buyers or approvals. That can help Bitcoin go up.",
    ("crypto", "mixed"): "News from the crypto world. It may move Bitcoin, but probably not gold.",
    ("market", "bullish"): "The price has been going up quickly. Fast moves often attract more buyers, but they can also reverse.",
    ("market", "bearish"): "The price has been falling quickly. Fast drops can scare more sellers in, but they can also bounce back.",
    ("market", "mixed"): "A report on how prices are moving today.",
}


def simple_sentence(c: dict) -> str:
    cat = c.get("category", "market")
    gold_side = ("gold" in c.get("assets", []) or "macro" in c.get("assets", []))
    direction = c.get("gold") if gold_side else c.get("btc", "mixed")
    if cat == "crypto" or (not gold_side and "btc" in c.get("assets", [])):
        direction = c.get("btc", "mixed")
        if cat == "market":
            return SIMPLE[("market", direction)].replace("The price", "Bitcoin's price")
        cat = "crypto" if cat not in ("fed", "inflation", "jobs", "usd", "geo") else cat
    text = SIMPLE.get((cat, direction)) or SIMPLE.get((cat, "mixed")) or SIMPLE[("market", "mixed")]
    if cat == "market" and gold_side:
        text = text.replace("The price", "Gold's price")
    return text


# ── the big picture ──────────────────────────────────────────────────
PICTURE_PROMPT = """You write the top box of a gold and Bitcoin news page. Your reader may be a beginner or a child.
Today's most important stories (importance 1-5, verdict for gold / bitcoin):
{stories}
Coming up (high-impact events, local time {tz}):
{events}
Prices: {prices}

Return ONLY JSON: {{"text": "2-3 short sentences in everyday words: what is happening today and what it means for gold (and Bitcoin). No jargon, no advice to buy or sell.",
"gold_mood": "sunny|cloudy|rainy", "btc_mood": "sunny|cloudy|rainy",
"watch": "one short sentence: the next thing to watch and why"}}
sunny = news mostly helps the price up, rainy = mostly pushes it down, cloudy = mixed or quiet."""


def _mood(items: list[dict], key: str) -> str:
    w = {"bullish": 0.0, "bearish": 0.0, "mixed": 0.0}
    for n in items:
        w[n.get(key, "mixed")] = w.get(n.get(key, "mixed"), 0) + (n.get("importance") or 1)
    t = sum(w.values())
    if not t:
        return "cloudy"
    d = (w["bullish"] - w["bearish"]) / t
    return "sunny" if d > 0.2 else "rainy" if d < -0.2 else "cloudy"


def big_picture(news: list[dict], events: list[dict], prices: dict) -> dict:
    tz = ZoneInfo(config.TIMEZONE)
    top = sorted([n for n in news if (n.get("importance") or 0) >= 3 and n.get("keep", 1)],
                 key=lambda n: (-(n.get("importance") or 0), n["published"]))[:10]
    gold_items = [n for n in top if "gold" in n["assets"] or "macro" in n["assets"]]
    btc_items = [n for n in top if "btc" in n["assets"] or "macro" in n["assets"]]
    soon = [e for e in events if e.get("impact") == "High" and e.get("country") in config.EVENT_COUNTRIES
            and datetime.fromisoformat(e["time"]) > datetime.now(timezone.utc)][:4]
    ev_txt = "\n".join(f"- {datetime.fromisoformat(e['time']).astimezone(tz):%a %H:%M} {e['country']} {e['title']}" for e in soon) or "- none in the next days"
    px = ", ".join(f"{'gold' if k == 'gold' else 'bitcoin'} ${v['price']:,.0f} ({v.get('change_24h', 0):+.1f}% 24h)" for k, v in prices.items()) or "unknown"
    if enabled() and top:
        st = "\n".join(f"- ({n.get('importance')}, gold {n['gold']}, btc {n['btc']}) {n['title']}" for n in top)
        d = _json(ask_claude(PICTURE_PROMPT.format(stories=st, events=ev_txt, tz=config.TIMEZONE, prices=px), 600), "{")
        if isinstance(d, dict) and d.get("text"):
            return {"text": str(d["text"])[:600], "gold_mood": d.get("gold_mood") if d.get("gold_mood") in MOODS else _mood(gold_items, "gold"),
                    "btc_mood": d.get("btc_mood") if d.get("btc_mood") in MOODS else _mood(btc_items, "btc"),
                    "watch": str(d.get("watch", ""))[:300], "by": "claude", "at": datetime.now(timezone.utc).isoformat()}
    # fallback: built from the same stories without Claude
    gm, bm = _mood(gold_items, "gold"), _mood(btc_items, "btc")
    word = {"sunny": "mostly good", "rainy": "mostly bad", "cloudy": "mixed"}
    if top:
        lead = top[0]
        text = (f"Today's news is {word[gm]} for gold and {word[bm]} for Bitcoin. "
                f"Biggest story: \u201c{lead['title']}\u201d. {lead.get('simple') or ''}").strip()
    else:
        text = "It's a quiet day: no big news for gold or Bitcoin so far."
    watch = ""
    if soon:
        e = soon[0]
        watch = (f"Next big moment: {e['country']} {e['title']} at "
                 f"{datetime.fromisoformat(e['time']).astimezone(tz):%a %H:%M}. Prices can jump around then, so be careful.")
    return {"text": text, "gold_mood": gm, "btc_mood": bm, "watch": watch, "by": "rules",
            "at": datetime.now(timezone.utc).isoformat()}


def usage() -> dict:
    u = store.kv_get("brain_usage", {}) or {}
    today = datetime.now(timezone.utc).date().isoformat()
    return {"enabled": enabled(), "model": config.CLAUDE_MODEL if enabled() else None,
            "calls_today": u.get("calls", 0) if u.get("day") == today else 0,
            "fails_today": u.get("fails", 0) if u.get("day") == today else 0}
