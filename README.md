# PAPPUS TITAN — Android Command Center (MVP 0.1)

An Android-first Progressive Web App (PWA) with a Python backend. This starter includes:

- A mobile-first Forex + IQ Option OTC dashboard.
- A read-only OTCharts data-provider adapter. Your IQ Option login, password, SSID/session token and account balance are never requested.
- Dynamic instrument discovery from the provider catalogue.
- A 5-minute closed-candle analysis prototype using EMA 5/21/50/200, 15-minute trend aggregation, RSI, MACD, ATR, 20-bar breakout levels, recent swing structure and simple liquidity-sweep/reclaim candle proxies.
- Separate Forex and IQ OTC watchlists.
- CALL / PUT / WAIT / NO TRADE status, confluence score, suggested binary expiry heuristic and illustrative CFD risk levels.
- A local trade journal with manually entered WIN / LOSS / TIE results and performance calculations.
- PWA install manifest, basic offline shell caching and in-app notification plumbing.

## Important status and limitations

This is a **first runnable software foundation**, not a validated profitable strategy or a finished cloud product. It has not been forward-tested on your IQ Option OTC feed. The 0–100 score is a heuristic confluence score, **not a probability of winning**. Expiry and CFD levels are provisional examples requiring validation.

The dashboard starts in **DEMO PREVIEW** mode. Demo cards are simulated solely to demonstrate the interface. They are not live market prices and must not be traded.

To activate live scanning, you need an OTCharts API key whose data plan grants access to both the `iq` (IQ Option book) and `forex` books. IQ Option itself does not publish an official retail developer API; OTCharts is an independent, third-party, read-only data service and is not affiliated with IQ Option. Confirm its terms, availability, pricing and service quality yourself before purchasing anything.

The starter requests candles for five Forex symbols and five IQ OTC symbols every five minutes. That is about 2,880 candle requests per 24 hours if all ten symbols are available and the scanner runs continuously, plus catalogue requests. The provider's free tier is limited and is not suitable for continuous two-book scanning. Do not reduce the 300-second scan interval. Provider quotas and plan capabilities can change; check your account's `/v1/usage` and current plan before enabling live mode.

**Not included yet:** automated execution, payout-based expected-value calculation, calibrated win probabilities, unattended push delivery while the app is closed, multi-user authentication, or a broker order router. The current browser notifications can alert only while the app is open/active and permission is granted. Background push requires VAPID/push-service configuration and is a later integration.

## Quick local run

Requires Python 3.11 or newer.

```bash
python -m venv .venv
# Windows:
.venv\\Scripts\\activate
# macOS/Linux/Termux:
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app:app --host 0.0.0.0 --port 8000
```

Open `http://127.0.0.1:8000` in your browser. For an Android phone on the same Wi-Fi, open `http://<computer-LAN-IP>:8000`. PWA installation and service workers require HTTPS (or localhost), so use a secure HTTPS deployment for the installable phone experience.

## Enable live data securely

1. Create your own account and API key directly with OTCharts. Never send the key to ChatGPT or put it in `static/app.js`.
2. Confirm your plan opens **both** data books: `iq` and `forex`. The provider's free offering may open only one book and does not provide continuous live streams.
3. Set `OTCHARTS_API_KEY` in the backend host's environment-variable settings. Do not put it in the frontend or commit it to Git.
4. Set `PAPPUS_ACCESS_PASSWORD` to a long, unique password before exposing the service publicly. Basic authentication middleware is enabled when this variable is set.
5. Restart the backend. The dashboard will attempt to load the two catalogues and the selected 5-minute candle histories. If one book is not included in the plan, its status will show an error and its instruments will not scan.

Optional environment variables are listed in `.env.example`.

## Deploy to a hosted HTTPS service

The included `Dockerfile` and `render.yaml` are deployment starting points. Create a private Git repository for this folder, connect it to a supported container host, and configure these environment variables in the host dashboard:

- `OTCHARTS_API_KEY` — secret key from the data provider.
- `PAPPUS_ACCESS_PASSWORD` — your own long private password.
- `PAPPUS_SCAN_INTERVAL_SECONDS=300`

Do not store secrets in the repository. After deployment, open the HTTPS service URL on Android Chrome, use the browser's **Install app** / **Add to Home screen** action, and launch PAPPUS from the home screen.

## Security notes

- The data-provider key is sent only by the server to OTCharts over HTTPS.
- The app does not ask for an IQ Option account password or session token.
- Set `PAPPUS_ACCESS_PASSWORD` on any public deployment. Without it, anyone who discovers the service URL could read its dashboard and journal.
- Use a reputable host, enable HTTPS, keep dependencies updated, and rotate the API key if it is exposed.

## Analysis design notes

- Timeframe: 300-second candles.
- Incomplete/current candles are excluded by candle timestamp before analysis.
- At least 210 completed bars are required for EMA-200 calculations.
- Any provider-reported missing bars in the returned window cause the affected symbol to be withheld from the signal list.
- A symbol must be open according to the provider catalogue; stale data, high/low volatility guardrails or insufficient confluence result in NO TRADE.
- The app currently uses a simple trend/momentum/structure scoring heuristic. The “liquidity sweep” label is only an OHLC candle/swing proxy; there is no order-book, tick-level liquidity or institutional order-flow feed. This is not a trained model or an institutional order-flow engine.
- Binary expiry is a provisional rule-of-thumb based on the detected setup family; it is not learned from expiry-specific historical outcomes.
- CFD stop/target values are structural reference calculations only, not personalized trade sizes or broker instructions.

## Folder map

```text
app.py                       FastAPI backend, provider adapter, analysis engine, SQLite journal
requirements.txt             Python dependencies
.env.example                 Environment-variable template
Dockerfile                   Container deployment
render.yaml                  Render-style deployment blueprint
static/index.html            Mobile dashboard
static/styles.css            Mobile-first dark interface
static/app.js                Frontend logic
static/manifest.webmanifest  PWA metadata
static/sw.js                 Offline application-shell cache
static/icon.svg              PWA icon
```
