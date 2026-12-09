"""Impact scoring: which asset a headline concerns, how important it is (0-100), and
which way it usually pushes gold and Bitcoin.

Rule-based, so it works for free and every score can be explained. brain.py (Claude) then acts as
the editor on top of these scores when ANTHROPIC_API_KEY is set.

Direction logic (the usual first reaction, not a forecast):
  hawkish surprise (rate hike, hot inflation, strong jobs, yields/dollar up) -> gold down, BTC down
  dovish surprise  (rate cut, cool inflation, weak jobs, yields/dollar down) -> gold up,   BTC up
  war / attack / crisis escalation                                         -> gold up,   BTC mixed
  central-bank gold buying, gold ETF inflows                               -> gold up
  crypto hack / exchange failure / crackdown                               -> BTC down
  crypto ETF inflows / approvals / adoption                                -> BTC up
"""
from __future__ import annotations

import re

ASSETS = {
    "gold": r"\bgold\b|\bbullion\b|\bxau\b|precious metal|\bsilver\b|\bgld\b",
    "btc": r"\bbitcoin\b|\bbtc\b|\bcrypto|\bether(eum)?\b|\bstablecoin|\bcoinbase\b|\bbinance\b|\bmicrostrategy\b|\bstrategy inc",
}

# category: (pattern, base points)
CATEGORIES = [
    ("fed", r"\bfed\b|federal reserve|\bfomc\b|powell|warsh|rate (hike|cut|decision)|interest rate|dot plot|basis point|\bbps?\b", 45),
    ("inflation", r"\bcpi\b|\bppi\b|\bpce\b|inflation|consumer prices|producer prices", 45),
    ("jobs", r"payroll|\bnfp\b|jobless|unemployment|jobs report|employment|jolts|\bgdp\b|recession|retail sales|\bism\b|\bpmi\b", 35),
    ("geo", r"\bwar\b|attack|missile|invasion|sanction|ceasefire|strike[sd]? on|nuclear|military|conflict|escalat|tariff|trade war|shutdown|default|downgrade", 35),
    ("cb", r"central bank|\bpboc\b|\becb\b|bank of japan|\bboj\b|bank of england|\bboe\b|\bsnb\b|reserves|lagarde|ueda", 30),
    ("crypto", r"\bsec\b|regulat|hack|exploit|breach|stolen|liquidat|halving|stablecoin|exchange|custody", 32),
    ("usd", r"\bdollar\b|\bdxy\b|treasury yield|\byields?\b|10-year|bond market|\btreasur", 25),
    ("flows", r"\betf\b|inflows?|outflows?|holdings|demand trends|world gold council|\bwgc\b", 22),
    ("market", r"record high|all-time high|plunge|crash|soar|surge|tumble|slump|rall(y|ies)|sell-?off|lowest|highest", 18),
]

# The scheduled releases that move every market: a headline that IS one of them gets a big bonus.
TIER1 = (r"(fomc|\bfed\b|federal reserve).{0,40}(decision|statement|raises|lifts|hikes|cuts|lowers|holds|keeps rates|leaves rates)"
         r"|rate decision|\bcpi\b.{0,60}(vs|%)|non-?farm|payrolls.{0,60}(vs|%|fell|rose|jobs)|\bpce\b.{0,60}(vs|%)"
         r"|emergency (rate|meeting)|intermeeting")

PREVIEW = r"ahead of|awaits?|before the|eyes|in focus|preview|what to (expect|watch)|expected to|could|may |week ahead|looms?"
POLICY = r"fomc|monetary policy|interest rate|policy rate|rate decision|statement|minutes|discount rate|balance sheet|press conference|chair|governing council|projections"

SEVERITY = [  # extra points for words that signal a big, surprising move
    (r"surprise|unexpected|shock|emergency|unscheduled|intermeeting", 18),
    (r"record|all-time|biggest|largest|historic|first time since", 10),
    (r"crash|plunge|collapse|soar|spike|tumble|panic|turmoil|halt", 12),
    (r"\b(50|75|100) ?(bp|bps|basis)", 12),
    (r"\bwar\b|invasion|nuclear|missile|attack on|strikes? on|airstrike", 20),
    (r"\b([3-9]|\d{2})(\.\d+)?\s?%", 8),                                # a large percentage in the headline
    (r"hack|exploit|insolven|bankrupt|depeg", 12),
    (r"\bvs\b.*(expected|estimate|exp\.?|forecast)", 10),      # a data release with a surprise vs forecast
]

HAWKISH = r"rate hike|hikes rates|raises rates|raise rates|hawkish|hotter|higher than expected|above (expectations|estimate|forecast)|beats? (expectations|estimates)|strong(er)? (jobs|payrolls|data)|yields? (rise|climb|jump|surge|spike)|dollar (rise|gain|climb|strengthen|firm|jump|rall|advance)|tightening|higher for longer"
DOVISH = r"rate cut|cuts rates|lowers rates|dovish|cooler|softer|lower than expected|below (expectations|estimate|forecast)|miss(es|ed)? (expectations|estimates)|weak(er)? (jobs|payrolls|data)|payrolls fall|jobs fall|lost .* jobs|yields? (fall|drop|slide|tumble|ease)|dollar (fall|drop|slide|weaken|slump|slip|ease|soften)|easing|pause"
ESCALATION = r"\bwar\b|attack|missile|invasion|sanction|escalat|nuclear|military strike|conflict widens|shutdown|default|downgrade|tariff"
DEESCALATION = r"ceasefire|peace (deal|talks)|truce|de-?escalat|tariff (cut|pause|delay)|trade deal"
GOLD_UP = r"central bank.*(buy|bought|add|purchas)|(buy|bought|add|purchas).*gold reserves|gold etf inflow|inflows? into gold|gold (rises|gains|jumps|climbs|rallies|surges|soars|hits record|record high)"
GOLD_DOWN = r"gold (falls|drops|slides|slips|dips|sinks|eases|tumbles|plunges|declines|retreats)|gold etf outflow|central bank.*sell.*gold"
BTC_UP = r"(bitcoin|btc|crypto).*(etf inflow|inflows|approv|adopt|record|rall|surge|jump|climb|soar)|strategic (bitcoin )?reserve"
BTC_DOWN = r"hack|exploit|stolen|breach|insolven|bankrupt|crackdown|ban on crypto|(bitcoin|btc|crypto).*(outflow|falls|drops|slides|slips|dips|sinks|plunge|tumble|crash|liquidat)"


def _hits(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def classify(title: str, summary: str = "", source_weight: float = 0.8, kind: str = "macro") -> dict:
    text = f"{title} {summary[:300]}"
    t = title
    assets = [a for a, p in ASSETS.items() if _hits(p, text)]
    cats = [(c, pts) for c, p, pts in CATEGORIES if _hits(p, t) or _hits(p, text)]
    macro = any(c in ("fed", "inflation", "jobs", "usd", "geo", "cb") for c, _ in cats)
    if macro:
        assets.append("macro")
    if not assets:
        return {"relevant": False}

    base = max((pts for _, pts in cats), default=15)
    extra = sum(pts for p, pts in SEVERITY if _hits(p, t))
    tier1 = 25 if (_hits(TIER1, t) and not _hits(PREVIEW, t)) else 0
    if kind == "official" and not _hits(POLICY, text):
        return {"relevant": True, "assets": ["macro"], "category": "cb", "score": 20, "gold": "mixed", "btc": "mixed",
                "why": "Routine central-bank announcement, not monetary policy.", "by": "rules", "tier1": False, "alert": None}
    official = 10 if kind == "official" else 0
    both = 5 if ("gold" in assets and "btc" in assets) else 0
    raw = base + min(extra, 35) + tier1 + official + both + 10
    score = round(min(100, raw * (0.55 + 0.45 * source_weight)))

    gold = btc = 0
    sur = surprise(t)
    if sur:
        gold -= sur; btc -= sur                                            # +1 hawkish surprise -> gold/BTC down
    elif _hits(HAWKISH, text):
        gold -= 1; btc -= 1
    if not sur and _hits(DOVISH, text):
        gold += 1; btc += 1
    if _hits(ESCALATION, text) and not _hits(DEESCALATION, text):
        gold += 1
    if _hits(DEESCALATION, text):
        gold -= 1
    if _hits(GOLD_UP, text):
        gold += 1
        score = max(score, 55)
    if _hits(GOLD_DOWN, text):
        gold -= 1
    if _hits(BTC_UP, text):
        btc += 1
    if _hits(BTC_DOWN, text) and ("btc" in assets):
        btc -= 1
    word = lambda v: "bullish" if v > 0 else "bearish" if v < 0 else "mixed"
    category = cats[0][0] if cats else "market"
    # prefer the most market-moving category when several match
    order = ["fed", "inflation", "geo", "jobs", "cb", "usd", "flows", "crypto", "market"]
    if cats:
        category = sorted((c for c, _ in cats), key=order.index)[0]
    out = {"relevant": True, "assets": sorted(set(assets)), "category": category, "score": score,
           "gold": word(gold), "btc": word(btc), "why": RULE_WHY.get(category, ""), "by": "rules", "tier1": bool(tier1)}
    if sur:
        out["why"] = ("Hotter/stronger than forecast: supports higher rates, usually bearish for gold and BTC on the day."
                      if sur > 0 else "Cooler/weaker than forecast: supports lower rates, usually bullish for gold and BTC on the day.")
    out["alert"] = alert_reason(t, out)
    return out


HOT_IND = r"\bcpi\b|\bppi\b|\bpce\b|inflation|prices|payroll|\bnfp\b|employment change|\bgdp\b|retail sales|\bism\b|\bpmi\b|jolts|job openings|earnings"
INV_IND = r"unemployment|jobless|claims"
NUM = r"([-+]?\d+(?:\.\d+)?)\s*(k|m|bn|%)?"
VS = re.compile(NUM + r"[^\d+-]{0,12}?\bvs\.?\s*" + NUM + r"\s*(?:expected|estimate|est\.?|exp\.?|forecast|consensus|e\b)", re.I)


def surprise(title: str) -> int:
    """+1 = hawkish surprise (hotter/stronger than forecast), -1 = dovish, 0 = none or unknown."""
    m = VS.search(title)
    if not m:
        return 0
    try:
        actual, expected = float(m.group(1)), float(m.group(3))
    except ValueError:
        return 0
    if abs(actual - expected) < 1e-9:
        return 0
    up = actual > expected
    if _hits(INV_IND, title):
        return -1 if up else 1
    if _hits(HOT_IND, title):
        return 1 if up else -1
    return 0


def alert_reason(title: str, c: dict) -> str | None:
    """Why this headline deserves a Discord alert on its own (the score threshold is checked separately)."""
    if c.get("tier1"):
        return "Tier-1 release"
    if _hits(r"\bwar\b|invasion|nuclear|missile|attack on|strikes? on|airstrike", title) and not _hits(PREVIEW, title):
        return "Geopolitical shock"
    m = re.search(r"(\d+(?:\.\d+)?)\s?%", title)
    if m and _hits(r"jump|surge|soar|plunge|crash|tumble|spike|slump|sink|rocket|rall", title):
        pct = float(m.group(1))
        if ("gold" in c["assets"] and pct >= 2) or ("btc" in c["assets"] and pct >= 5):
            return "Big price move"
    if _hits(r"hack|exploit|stolen|drain", title) and _hits(r"\$\s?\d{3,}\s?m|\$\s?\d+(\.\d+)?\s?(bn|billion)|\d{3,} million", title):
        return "Major crypto hack"
    if _hits(r"record high|all-time high", title) and ("gold" in c["assets"] or "btc" in c["assets"]):
        return "New record high"
    return None


RULE_WHY = {
    "fed": "Fed policy sets the price of money: higher rates and a hawkish tone usually weigh on gold and Bitcoin; cuts help both.",
    "inflation": "Inflation data moves rate expectations: hotter than forecast is usually bearish for gold and BTC on the day, cooler is bullish.",
    "jobs": "Strong growth or jobs data supports higher rates (bearish gold/BTC); weak data supports cuts (bullish).",
    "usd": "Gold is priced in dollars: a stronger dollar or higher real yields usually pushes gold down.",
    "cb": "Central banks are steady gold buyers; their policy also moves currencies and yields.",
    "flows": "ETF and investor flows show real money entering or leaving the market.",
    "geo": "Conflict and political shocks drive safe-haven buying of gold; Bitcoin's reaction is mixed.",
    "crypto": "Crypto-specific risk: hacks, regulation and exchange problems hit Bitcoin first.",
    "market": "Price action headline: confirms what the market is already doing.",
}
