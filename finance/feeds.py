"""Getting data: RSS/Atom news, the ForexFactory weekly calendar, and gold/BTC prices.

Every fetcher returns plain dicts and never raises: a dead source is logged and skipped.
"""
from __future__ import annotations

import hashlib
import html
import logging
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests

from . import config

log = logging.getLogger("desk.fetch")
S = requests.Session()
S.headers["User-Agent"] = config.USER_AGENT


def _get(url: str, timeout: int = 15) -> requests.Response | None:
    try:
        r = S.get(url, timeout=timeout)
        r.raise_for_status()
        return r
    except Exception as e:
        log.warning("fetch failed %s: %s", url, str(e)[:120])
        return None


def clean(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)                         # RSS: "Wed, 09 Dec 2026 15:00:20 GMT"
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))   # Atom / ISO
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone(timezone.utc)


def _tag(el: ET.Element) -> str:
    return el.tag.rsplit("}", 1)[-1].lower()


def _child(el: ET.Element, *names: str) -> ET.Element | None:
    for c in el:
        if _tag(c) in names:
            return c
    return None


def parse_feed(xml_bytes: bytes, source: dict) -> list[dict]:
    """RSS 2.0 and Atom. Returns [{id, title, url, source, summary, published}]."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        # some feeds ship stray characters; a second try after dropping control characters
        try:
            root = ET.fromstring(re.sub(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]", b"", xml_bytes))
        except ET.ParseError as e:
            log.warning("bad xml from %s: %s", source["name"], e)
            return []
    items = [e for e in root.iter() if _tag(e) in ("item", "entry")]
    out = []
    for it in items:
        t = _child(it, "title")
        title = clean(t.text if t is not None else "")
        if not title:
            continue
        link_el = _child(it, "link")
        url = ""
        if link_el is not None:
            url = (link_el.text or link_el.get("href") or "").strip()
        desc = _child(it, "description", "summary", "content", "encoded")
        summary = clean(desc.text if desc is not None else "")[:600]
        d = _child(it, "pubdate", "published", "updated", "date")
        published = parse_date(d.text if d is not None else None) or datetime.now(timezone.utc)
        src_el = _child(it, "source")                       # Google News names the real publisher here
        src_name = clean(src_el.text) if src_el is not None and src_el.text else source["name"]
        if source["name"].startswith("Google News") and title.endswith(" - " + src_name):
            title = title[: -len(" - " + src_name)]
        out.append({"id": story_id(title), "title": title, "url": url if url.startswith("https://") else "",
                    "source": src_name, "feed": source["name"], "summary": summary,
                    "published": published.isoformat(), "weight": source.get("weight", 0.8),
                    "kind": source.get("kind", "macro")})
    return out


def story_id(title: str) -> str:
    norm = re.sub(r"[^a-z0-9 ]", "", title.lower())
    return hashlib.sha1(norm.encode()).hexdigest()[:16]


def _one(src: dict) -> list[dict]:
    r = _get(src["url"])
    if r is None:
        return []
    got = parse_feed(r.content, src)
    log.info("%s: %d items", src["name"], len(got))
    return got


def fetch_news(sources: list[dict] | None = None) -> list[dict]:
    """All feeds at once, so one slow or dead feed can't hold up the others."""
    from concurrent.futures import ThreadPoolExecutor
    sources = sources if sources is not None else config.SOURCES
    if not sources:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(sources))) as pool:
        return [it for batch in pool.map(_one, sources) for it in batch]


def fetch_calendar() -> list[dict]:
    """ForexFactory's weekly calendar (free JSON). Fields: title, country, date, impact, forecast, previous."""
    r = _get(config.CALENDAR_URL)
    if r is None:
        return []
    try:
        rows = r.json()
    except ValueError:
        return []
    return parse_calendar(rows)


def parse_calendar(rows: list) -> list[dict]:
    out = []
    for e in rows:
        d = parse_date(e.get("date"))
        if d is None:
            continue
        impact = (e.get("impact") or "").capitalize()
        out.append({"id": story_id(f"{e.get('country')}{e.get('title')}{d.isoformat()}"),
                    "title": e.get("title", ""), "country": e.get("country", ""), "time": d.isoformat(),
                    "impact": impact, "forecast": e.get("forecast", ""), "previous": e.get("previous", "")})
    return out


def fetch_prices() -> dict:
    """Gold (COMEX futures via Yahoo, fallback PAX Gold via CoinGecko) and BTC (CoinGecko, fallback Binance)."""
    out = {}
    r = _get("https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=5m&range=1d")
    try:
        meta = r.json()["chart"]["result"][0]["meta"] if r is not None else None
        if meta and meta.get("regularMarketPrice"):
            out["gold"] = {"price": float(meta["regularMarketPrice"]),
                           "prev_close": float(meta.get("chartPreviousClose") or meta.get("previousClose") or 0),
                           "src": "COMEX gold futures (Yahoo)"}
    except Exception:
        pass
    r = _get("https://api.coingecko.com/api/v3/simple/price?ids=bitcoin,pax-gold&vs_currencies=usd&include_24hr_change=true")
    try:
        j = r.json() if r is not None else {}
        if "bitcoin" in j:
            out["btc"] = {"price": float(j["bitcoin"]["usd"]), "change_24h": float(j["bitcoin"].get("usd_24h_change") or 0),
                          "src": "CoinGecko"}
        if "gold" not in out and "pax-gold" in j:
            out["gold"] = {"price": float(j["pax-gold"]["usd"]), "change_24h": float(j["pax-gold"].get("usd_24h_change") or 0),
                           "src": "PAX Gold (CoinGecko, tracks gold)"}
    except Exception:
        pass
    if "btc" not in out:
        r = _get("https://api.binance.com/api/v3/ticker/24hr?symbol=BTCUSDT")
        try:
            j = r.json() if r is not None else {}
            out["btc"] = {"price": float(j["lastPrice"]), "change_24h": float(j["priceChangePercent"]), "src": "Binance"}
        except Exception:
            pass
    if "gold" in out and "change_24h" not in out["gold"] and out["gold"].get("prev_close"):
        out["gold"]["change_24h"] = (out["gold"]["price"] / out["gold"]["prev_close"] - 1) * 100
    return out
