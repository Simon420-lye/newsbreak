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

### Render settings for this version
1. **Start command** (Settings → Build & Deploy):
   `gunicorn api:app --workers 1 --threads 4 --timeout 120`
   Keep **one** worker. Each worker runs its own scheduler and alert thread, so 2 workers means every alert is sent twice.
2. **Environment** → add:
   - `DISCORD_WEBHOOK_URL`: Discord channel → Integrations → Webhooks → New Webhook → Copy URL
   - `DISCORD_MENTION`: `@here` (or empty for no ping)
   - `TIMEZONE`: `Europe/Oslo`
   - Optional: `FINANCE_PASSWORD` locks only `/finance`; the tech homepage stays public.
   - Optional: `ANTHROPIC_API_KEY` lets Claude re-check important headlines.
   - Optional tuning: `ALERT_SCORE` (75), `MAX_ALERTS_PER_HOUR` (6), `EVENT_WARN_MIN` (30), `EVENT_COUNTRIES` (USD,CNY,EUR), `GOLD_MOVE_PCT` (1.0), `BTC_MOVE_PCT` (3.0), `DIGEST_HOUR` (7, -1 = off).
3. **Instance type:** alerts need a server that's always awake. On the free plan, Render puts the service to sleep after 15 minutes without visitors. That stops the Discord alerts, and the 07:00 and 18:00 tech refresh as well. The Starter plan keeps it awake.
4. Deploy, open `/finance`, and click **Send test alert to Discord** under Desk status.

### Run locally
```bash
pip install -r requirements.txt pytest
python api.py              # http://localhost:5000  and  /finance
python -m pytest -q        # 19 finance tests
```
