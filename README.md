Its a news portal made with AI for the AI. 
That means to filter out the noise of news in this globe, homepage with latest technology and AI news hosted live in Render.

---

## newsBreak finance (new section)

Click **Finance** in the masthead, or the link at the bottom of the homepage, to go to `/finance`: a separate desk for **gold, Bitcoin and market-moving macro news**, in the same newsBreak style with a gold accent.

- **Board:** gold and BTC prices with the 24h change, a news tilt meter for each, a countdown to the next high-impact release, and a **Trade check** tile. The tile says *Stand aside* within 30 min of a high-impact release, *Caution* for 30 min after an alert, and *Clear* otherwise.
- **The wire:** every headline gets an impact score (0–100) and a verdict for gold and for BTC (↑ bullish, ↓ bearish, ↔ mixed), with the reason. Data releases are read as actual against forecast: "CPI 3.4% vs 3.2% expected" is hotter, so it's marked bearish for gold and BTC. Filter by asset, by level (alerts, watch+, everything) or by search. Click a story for the reader drawer.
- **Calendar:** high-impact USD, CNY and EUR releases for the next 7 days, with forecast, previous, and how gold and BTC usually react.
- **Discord alerts:**
  - 🔴 HIGH ALERT with @here: Fed, CPI, payrolls or PCE results, and war or geopolitical shocks.
  - 🟠 ALERT: score ≥ 75, big price moves (gold ≥ 2%, BTC ≥ 5%), crypto hacks ≥ $100m, record highs, or a story covered by 3+ outlets.
  - ⏰ A warning 30 min before each high-impact release.
  - 🚀📉 Gold ±1% or BTC ±3% within an hour.
  - ☀️ A weekday morning brief at 07:00.
  - Anti-spam: nothing on restart, nothing older than 45 min, one alert per story, at most 6 an hour (tier-1 releases always go through).

The finance desk lives in `finance/` and doesn't touch the technology fetcher. It refreshes every 3 minutes in a background thread started from `api.py`. Sources (free, no keys): InvestingLive (formerly ForexLive), the Fed and ECB, FXStreet, CNBC Markets, Cointelegraph, CoinDesk, Google News, the ForexFactory calendar, Yahoo gold futures, and CoinGecko/Binance for BTC.

### Free mode (default)
With no `ANTHROPIC_API_KEY`, everything runs for free. Built-in rules decide what matters and how much (1–5), and plain-language templates write the simple sentences and The big picture. All news, calendar and price sources are free and need no keys. Add the key later only if you want Claude as the editor.

### The brain (Claude as the editor, optional, paid)
Set `ANTHROPIC_API_KEY` (from console.anthropic.com) and Claude reads every batch of new finance headlines. For each story it decides:
- **Does it matter** to a gold or Bitcoin trader today? Noise is hidden under "What matters", the default view.
- **How much** it matters, from 1 to 5 (the dots). Discord alerts go out only for stories at 4/5 or above. Fed, CPI and jobs releases always alert.
- **A simple sentence** a 10-year-old understands, and **a trader line** with the cause and effect.

Claude also writes **The big picture** at the top of the page: today in 2–3 plain sentences, with a weather mood for gold and Bitcoin (☀️ news helps the price, 🌧️ pushes it down, ⛅ mixed). It refreshes every 30 minutes, or sooner when big news lands.

Cost: about one call per batch of new headlines, using `claude-haiku-5-5` by default (set `CLAUDE_MODEL` to change it). That's typically **$2–10 a month**. Desk status shows the calls made today. **Without a key**, everything still works: built-in rules choose the importance, and plain-language templates write the simple sentences.

**Simple / Pro switch:** Simple shows the easy sentence, importance dots and "may go up / may go down". Pro shows the 0–100 impact score and trader detail. Words like *Fed*, *CPI*, *yields* or *ETF* are underlined: tap one for a kid-level explanation.

### How fast is the news?
- Finance feeds are checked **every 3 minutes**, all at the same time. Around each high-impact release (from 2 minutes before to 10 minutes after), the fastest sources (InvestingLive, the Fed, the ECB, FXStreet) are checked **every 20 seconds**.
- Discord alerts go out the moment a story is scored. An open page refreshes every 60 seconds.
- **Desk status → "How fast the news arrives"** shows the measured delay per source over the last 24 hours: the time from the story being published to this server seeing it. Google News is usually the slowest.
- The technology homepage now refreshes **every hour** (at :05) instead of only at 07:00 and 18:00.

### Render settings for this version
1. **Start command** (Settings → Build & Deploy):
   `gunicorn api:app --workers 1 --threads 4 --timeout 120`
   Keep **one** worker. Each worker runs its own scheduler and alert thread, so 2 workers means every alert is sent twice.
2. **Environment** → add:
   - `DISCORD_WEBHOOK_URL`: Discord channel → Integrations → Webhooks → New Webhook → Copy URL
   - `DISCORD_MENTION`: `@here` (or empty for no ping)
   - `TIMEZONE`: `Europe/Oslo`
   - Optional: `FINANCE_PASSWORD` locks only `/finance`; the tech homepage stays public.
   - Optional: `ANTHROPIC_API_KEY` switches on the Claude editor (see "The brain" above).
   - Optional tuning: `ALERT_SCORE` (75), `MAX_ALERTS_PER_HOUR` (6), `EVENT_WARN_MIN` (30), `EVENT_COUNTRIES` (USD,CNY,EUR), `GOLD_MOVE_PCT` (1.0), `BTC_MOVE_PCT` (3.0), `DIGEST_HOUR` (7, -1 = off).
3. **Instance type:** alerts need a server that's always awake. On the free plan, Render puts the service to sleep after 15 minutes without visitors. That stops the Discord alerts, and the 07:00 and 18:00 tech refresh as well. The Starter plan keeps it awake.
4. Deploy, open `/finance`, and click **Send test alert to Discord** under Desk status.

### Run locally
```bash
pip install -r requirements.txt pytest
python api.py              # http://localhost:5000  and  /finance
python -m pytest -q        # 35 finance tests
```
