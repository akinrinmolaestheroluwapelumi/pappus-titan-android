from __future__ import annotations

import asyncio
import base64
import json
import secrets
import math
import os
import re
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DB_PATH = Path(os.getenv("PAPPUS_DB_PATH", str(ROOT / "pappus.db")))
API_BASE = os.getenv("OTCHARTS_BASE_URL", "https://otcharts.com").rstrip("/")
API_KEY = os.getenv("OTCHARTS_API_KEY", "").strip()
ACCESS_PASSWORD = os.getenv("PAPPUS_ACCESS_PASSWORD", "").strip()
SCAN_INTERVAL = max(300, int(os.getenv("PAPPUS_SCAN_INTERVAL_SECONDS", "300")))
TIMEFRAME_SECONDS = 300
CANDLE_LIMIT = 260

# Keep the starter scan intentionally compact. Pair matching is done against the
# provider's live catalogue, never by assuming a symbol spelling.
DEFAULT_FOREX = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "NZDUSD"]
DEFAULT_IQ_OTC = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "EURJPY"]
FOREX_WATCHLIST = [x.strip().upper() for x in os.getenv("PAPPUS_FOREX_WATCHLIST", ",".join(DEFAULT_FOREX)).split(",") if x.strip()]
IQ_WATCHLIST = [x.strip().upper() for x in os.getenv("PAPPUS_IQ_OTC_WATCHLIST", ",".join(DEFAULT_IQ_OTC)).split(",") if x.strip()]

cache: dict[str, Any] = {
    "last_scan": 0.0,
    "symbols_loaded": 0.0,
    "results": [],
    "source_status": {"iq": "not checked", "forex": "not checked"},
    "errors": [],
    "catalogues": {"iq": [], "forex": []},
    "usage": None,
}
scan_lock = asyncio.Lock()
http_client: httpx.AsyncClient | None = None


class TradeRecord(BaseModel):
    market: str = Field(pattern="^(FOREX|IQ OTC)$")
    symbol: str = Field(min_length=1, max_length=40)
    direction: str = Field(pattern="^(CALL|PUT)$")
    score: int = Field(ge=0, le=100)
    entry_price: float | None = None
    expiry_bars: int | None = Field(default=None, ge=1, le=12)
    notes: str = Field(default="", max_length=500)


class OutcomeUpdate(BaseModel):
    outcome: str = Field(pattern="^(WIN|LOSS|TIE|VOID)$")
    settled_price: float | None = None
    notes: str = Field(default="", max_length=500)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS trades (
            id TEXT PRIMARY KEY,
            created_at TEXT NOT NULL,
            market TEXT NOT NULL,
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            score INTEGER NOT NULL,
            entry_price REAL,
            expiry_bars INTEGER,
            outcome TEXT,
            settled_price REAL,
            notes TEXT DEFAULT ''
        )""")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_client
    init_db()
    http_client = httpx.AsyncClient(timeout=httpx.Timeout(18.0, connect=8.0), headers={"User-Agent": "PAPPUS-TITAN-Android/0.1"})
    yield
    await http_client.aclose()


app = FastAPI(title="PAPPUS TITAN Android Command Center", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


async def provider_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    if not API_KEY:
        raise RuntimeError("OTCHARTS_API_KEY is not configured on the server.")
    assert http_client is not None
    try:
        response = await http_client.get(
            f"{API_BASE}{path}",
            params=params or {},
            headers={"Authorization": f"Bearer {API_KEY}"},
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Data provider connection failed: {exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        detail = ""
        try:
            payload = response.json()
            detail = str(payload.get("error") or payload.get("message") or payload)
        except Exception:
            detail = response.text[:300]
        raise RuntimeError(f"Data provider returned HTTP {response.status_code}: {detail}")
    try:
        return response.json()
    except ValueError as exc:
        raise RuntimeError("Data provider returned invalid JSON.") from exc


def norm_symbol(value: str) -> str:
    value = re.sub(r"[^A-Z0-9]", "", value.upper())
    value = value.replace("OTC", "")
    return value


async def load_catalogues(force: bool = False) -> None:
    if not API_KEY:
        cache["source_status"] = {"iq": "API key required", "forex": "API key required"}
        return
    if not force and time.time() - cache["symbols_loaded"] < 3600 and cache["catalogues"]["iq"] and cache["catalogues"]["forex"]:
        return
    statuses: dict[str, str] = {}
    catalogues: dict[str, list[dict[str, Any]]] = {"iq": [], "forex": []}
    errors: list[str] = []
    for venue in ("iq", "forex"):
        try:
            payload = await provider_get("/v1/symbols", {"venue": venue})
            catalogues[venue] = payload.get("symbols", []) if isinstance(payload, dict) else []
            statuses[venue] = f"connected · {len(catalogues[venue])} instruments listed"
        except Exception as exc:
            statuses[venue] = "not available"
            errors.append(f"{venue.upper()}: {exc}")
    cache["catalogues"] = catalogues
    cache["source_status"] = statuses
    cache["symbols_loaded"] = time.time()
    cache["errors"] = errors


def find_instrument(catalogue: list[dict[str, Any]], pair: str, venue: str) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    for item in catalogue:
        symbol = str(item.get("symbol", ""))
        name = str(item.get("name", ""))
        if norm_symbol(symbol) == pair or norm_symbol(name) == pair:
            candidates.append(item)
    if venue == "iq":
        otc = [x for x in candidates if x.get("isOtc") is True or "OTC" in str(x.get("symbol", "")).upper() or "OTC" in str(x.get("name", "")).upper()]
        if otc:
            candidates = otc
    else:
        real = [x for x in candidates if x.get("isOtc") is not True and "OTC" not in str(x.get("symbol", "")).upper()]
        if real:
            candidates = real
    if not candidates:
        return None
    # Prefer broker-open instruments when the catalogue supplies that field.
    candidates.sort(key=lambda x: (x.get("open") is False, str(x.get("symbol", ""))))
    return candidates[0]


def ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (period + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1.0 - alpha) * out[-1])
    return out


def rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, len(values))]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, len(values))]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_gain = ((period - 1) * avg_gain + gains[i]) / period
        avg_loss = ((period - 1) * avg_loss + losses[i]) / period
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def true_ranges(candles: list[dict[str, Any]]) -> list[float]:
    trs: list[float] = []
    for i, c in enumerate(candles):
        high, low = float(c["high"]), float(c["low"])
        prev_close = float(candles[i - 1]["close"]) if i else float(c["close"])
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    return trs


def safe_round(value: float | None, digits: int = 6) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def analyse(candles_raw: list[dict[str, Any]], instrument: dict[str, Any], market: str, pair: str, gaps: dict[str, Any] | None) -> dict[str, Any]:
    # Use completed 5-minute bars only. A forming candle must never trigger a signal.
    now = int(time.time())
    candles = []
    for c in candles_raw:
        try:
            candle = {k: float(c[k]) for k in ("open", "high", "low", "close")}
            candle["time"] = int(c["time"])
            if candle["time"] + TIMEFRAME_SECONDS <= now:
                candles.append(candle)
        except (KeyError, TypeError, ValueError):
            continue
    candles.sort(key=lambda x: x["time"])
    if len(candles) < 210:
        raise ValueError(f"Only {len(candles)} completed candles received; at least 210 are required for the EMA-200 calculation.")
    if gaps and int(gaps.get("missingBars", 0) or 0) > 0:
        raise ValueError(f"Data gap detected ({gaps.get('missingBars')} missing bars). Signal withheld.")

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    opens = [c["open"] for c in candles]
    e5, e21, e50, e200 = (ema(closes, p) for p in (5, 21, 50, 200))
    rsi_v = rsi(closes, 14)
    trs = true_ranges(candles)
    atr_series = ema(trs, 14)
    atr = atr_series[-1]
    macd_line = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    macd_signal = ema(macd_line, 9)
    macd_hist = macd_line[-1] - macd_signal[-1]

    close, open_, high, low = closes[-1], opens[-1], highs[-1], lows[-1]
    candle_body = abs(close - open_)
    candle_range = max(high - low, 1e-12)
    candle_close_location = (close - low) / candle_range
    prior_high = max(highs[-21:-1])
    prior_low = min(lows[-21:-1])
    trend_up = close > e200[-1] and e21[-1] > e50[-1] and e50[-1] > e200[-1]
    trend_down = close < e200[-1] and e21[-1] < e50[-1] and e50[-1] < e200[-1]
    partial_up = close > e200[-1] and e21[-1] > e50[-1]
    partial_down = close < e200[-1] and e21[-1] < e50[-1]
    breakout_up = close > prior_high
    breakout_down = close < prior_low
    pullback_up = close > e21[-1] and (close - e21[-1]) <= 1.25 * atr and e21[-1] > e50[-1]
    pullback_down = close < e21[-1] and (e21[-1] - close) <= 1.25 * atr and e21[-1] < e50[-1]
    # Price-action proxies: these are candle/swing heuristics, not true order-book liquidity data.
    sweep_low = low < prior_low and close > prior_low
    sweep_high = high > prior_high and close < prior_high
    recent_swing_high = max(highs[-5:])
    prior_swing_high = max(highs[-10:-5])
    recent_swing_low = min(lows[-5:])
    prior_swing_low = min(lows[-10:-5])
    structure_up = recent_swing_high > prior_swing_high and closes[-1] > closes[-5]
    structure_down = recent_swing_low < prior_swing_low and closes[-1] < closes[-5]
    # Aggregate the 5m bars into completed 15m bars for a lightweight higher-timeframe check.
    grouped_15m: dict[int, dict[str, float]] = {}
    for c in candles:
        bucket = (c["time"] // 900) * 900
        if bucket not in grouped_15m:
            grouped_15m[bucket] = {"open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]}
        else:
            grouped_15m[bucket]["high"] = max(grouped_15m[bucket]["high"], c["high"])
            grouped_15m[bucket]["low"] = min(grouped_15m[bucket]["low"], c["low"])
            grouped_15m[bucket]["close"] = c["close"]
    bars_15m = [grouped_15m[k] for k in sorted(grouped_15m)]
    closes_15m = [c["close"] for c in bars_15m]
    if len(closes_15m) >= 51:
        ema20_15 = ema(closes_15m, 20)[-1]
        ema50_15 = ema(closes_15m, 50)[-1]
        mtf_up = closes_15m[-1] > ema20_15 > ema50_15
        mtf_down = closes_15m[-1] < ema20_15 < ema50_15
    else:
        mtf_up = mtf_down = False
    vol_pct = (atr / close) * 100.0 if close else 0.0
    volatility_ok = 0.004 <= vol_pct <= 0.35

    def score_side(direction: str) -> tuple[int, list[str], str]:
        score = 0
        reasons: list[str] = []
        if direction == "CALL":
            if trend_up:
                score += 25; reasons.append("EMA 21/50/200 bullish alignment")
            elif partial_up:
                score += 15; reasons.append("Price and fast trend bullish; macro alignment incomplete")
            if rsi_v is not None and 52 <= rsi_v <= 68:
                score += 18; reasons.append("RSI momentum supportive")
            elif rsi_v is not None and rsi_v > 50:
                score += 10; reasons.append("RSI above midpoint")
            if macd_hist > 0:
                score += 12; reasons.append("MACD histogram positive")
            if breakout_up:
                score += 20; reasons.append("Closed above prior 20-bar high")
                setup = "Confirmed breakout"
            elif sweep_low and rsi_v is not None and rsi_v < 50:
                score += 15; reasons.append("Downside sweep/reclaim candle (OHLC price-action proxy)")
                setup = "Liquidity-sweep reversal"
            elif pullback_up:
                score += 15; reasons.append("Bullish EMA pullback structure")
                setup = "Trend pullback"
            else:
                setup = "Trend continuation"
            if structure_up:
                score += 6; reasons.append("Recent swing structure improving")
            if mtf_up:
                score += 8; reasons.append("15-minute trend confirmation")
            if close > open_ and candle_close_location >= 0.68 and candle_body >= 0.25 * atr:
                score += 10; reasons.append("Bullish candle closed near its high")
            if volatility_ok:
                score += 10; reasons.append("Volatility within guardrails")
        else:
            if trend_down:
                score += 25; reasons.append("EMA 21/50/200 bearish alignment")
            elif partial_down:
                score += 15; reasons.append("Price and fast trend bearish; macro alignment incomplete")
            if rsi_v is not None and 32 <= rsi_v <= 48:
                score += 18; reasons.append("RSI momentum supportive")
            elif rsi_v is not None and rsi_v < 50:
                score += 10; reasons.append("RSI below midpoint")
            if macd_hist < 0:
                score += 12; reasons.append("MACD histogram negative")
            if breakout_down:
                score += 20; reasons.append("Closed below prior 20-bar low")
                setup = "Confirmed breakdown"
            elif sweep_high and rsi_v is not None and rsi_v > 50:
                score += 15; reasons.append("Upside sweep/rejection candle (OHLC price-action proxy)")
                setup = "Liquidity-sweep reversal"
            elif pullback_down:
                score += 15; reasons.append("Bearish EMA pullback structure")
                setup = "Trend pullback"
            else:
                setup = "Trend continuation"
            if structure_down:
                score += 6; reasons.append("Recent swing structure weakening")
            if mtf_down:
                score += 8; reasons.append("15-minute trend confirmation")
            if close < open_ and candle_close_location <= 0.32 and candle_body >= 0.25 * atr:
                score += 10; reasons.append("Bearish candle closed near its low")
            if volatility_ok:
                score += 10; reasons.append("Volatility within guardrails")
        return min(score, 100), reasons, setup

    bull_score, bull_reasons, bull_setup = score_side("CALL")
    bear_score, bear_reasons, bear_setup = score_side("PUT")
    best_score = max(bull_score, bear_score)
    direction = "CALL" if bull_score > bear_score else "PUT" if bear_score > bull_score else "NONE"
    chosen_reasons = bull_reasons if direction == "CALL" else bear_reasons if direction == "PUT" else []
    setup = bull_setup if direction == "CALL" else bear_setup if direction == "PUT" else "Mixed conditions"
    regime = "UPTREND" if trend_up else "DOWNTREND" if trend_down else "TRANSITION / RANGE"
    data_age = max(0, now - candles[-1]["time"] - TIMEFRAME_SECONDS)
    instrument_open = instrument.get("open") is not False

    if not instrument_open:
        signal, status = "NO TRADE", "INSTRUMENT CLOSED"
    elif not volatility_ok:
        signal, status = "NO TRADE", "VOLATILITY FILTER"
    elif data_age > 2 * TIMEFRAME_SECONDS:
        signal, status = "NO TRADE", "STALE DATA"
    elif best_score >= 72 and direction != "NONE":
        signal, status = direction, "CONFIRMED · CLOSED CANDLE"
    elif best_score >= 58 and direction != "NONE":
        signal, status = "WAIT", "SETUP DEVELOPING"
    else:
        signal, status = "NO TRADE", "INSUFFICIENT CONFLUENCE"

    expiry_bars = 2 if setup in ("Trend pullback", "Liquidity-sweep reversal") else 1 if "breakout" in setup.lower() or "breakdown" in setup.lower() else 2
    binary_expiry = f"{expiry_bars} × 5m ({expiry_bars * 5} minutes)" if signal in ("CALL", "PUT") else "Not recommended"
    payout = instrument.get("payout")
    be_rate = (100.0 / (100.0 + float(payout))) * 100.0 if payout is not None and float(payout) > 0 else None
    # Illustrative structural CFD levels, not broker execution instructions.
    entry = close
    if signal == "CALL":
        stop = min(lows[-8:]) - 0.25 * atr
        risk = max(entry - stop, 0.25 * atr)
        target = entry + 2.0 * risk
    elif signal == "PUT":
        stop = max(highs[-8:]) + 0.25 * atr
        risk = max(stop - entry, 0.25 * atr)
        target = entry - 2.0 * risk
    else:
        stop = target = None

    return {
        "market": market,
        "pair": pair,
        "symbol": instrument.get("symbol", pair),
        "name": instrument.get("name", pair),
        "direction": direction if signal in ("CALL", "PUT") else signal,
        "signal": signal,
        "status": status,
        "score": int(best_score),
        "bull_score": int(bull_score),
        "bear_score": int(bear_score),
        "strategy": setup,
        "regime": regime,
        "higher_timeframe": "UPTREND" if mtf_up else "DOWNTREND" if mtf_down else "NEUTRAL / INSUFFICIENT",
        "rsi": safe_round(rsi_v, 1),
        "atr_pct": safe_round(vol_pct, 4),
        "close": safe_round(close, 6),
        "ema21": safe_round(e21[-1], 6),
        "ema50": safe_round(e50[-1], 6),
        "ema200": safe_round(e200[-1], 6),
        "macd_hist": safe_round(macd_hist, 8),
        "entry_reference": safe_round(entry, 6),
        "binary_expiry": binary_expiry,
        "expiry_bars": expiry_bars if signal in ("CALL", "PUT") else None,
        "payout": payout,
        "break_even_win_rate": safe_round(be_rate, 1),
        "cfd_stop": safe_round(stop, 6),
        "cfd_target_2r": safe_round(target, 6),
        "reasons": chosen_reasons,
        "candle_time": candles[-1]["time"],
        "data_age_seconds": data_age,
        "bars_used": len(candles),
        "source": "OTCharts read-only market data",
    }


async def scan_live() -> list[dict[str, Any]]:
    await load_catalogues()
    results: list[dict[str, Any]] = []
    errors: list[str] = list(cache.get("errors", []))
    jobs: list[tuple[str, str, str, dict[str, Any]]] = []
    for venue, pairs, market in (("iq", IQ_WATCHLIST, "IQ OTC"), ("forex", FOREX_WATCHLIST, "FOREX")):
        for pair in pairs:
            instrument = find_instrument(cache["catalogues"].get(venue, []), pair, venue)
            if instrument is None:
                errors.append(f"{market} {pair}: not found in provider's current instrument catalogue")
                continue
            if instrument.get("open") is False:
                errors.append(f"{market} {pair}: broker reports instrument closed")
                continue
            jobs.append((venue, pair, market, instrument))

    # A small concurrency cap avoids opening a burst of requests against a data plan.
    semaphore = asyncio.Semaphore(3)
    async def one(job: tuple[str, str, str, dict[str, Any]]) -> dict[str, Any] | None:
        venue, pair, market, instrument = job
        async with semaphore:
            try:
                payload = await provider_get("/v1/candles", {
                    "venue": venue,
                    "symbol": instrument["symbol"],
                    "tf": TIMEFRAME_SECONDS,
                    "limit": CANDLE_LIMIT,
                })
                return analyse(payload.get("candles", []), instrument, market, pair, payload.get("gaps"))
            except Exception as exc:
                errors.append(f"{market} {pair}: {exc}")
                return None

    scanned = await asyncio.gather(*(one(job) for job in jobs))
    results = [r for r in scanned if r is not None]
    results.sort(key=lambda x: (0 if x["signal"] in ("CALL", "PUT") else 1, -x["score"], x["market"], x["pair"]))
    cache["results"] = results
    cache["last_scan"] = time.time()
    cache["errors"] = errors[:30]
    return results


def demo_results() -> list[dict[str, Any]]:
    # Explicitly simulated cards for UI preview only. These are not market observations.
    samples = [
        ("FOREX", "EURUSD", "CALL", 78, "Trend pullback", "UPTREND"),
        ("FOREX", "GBPUSD", "WAIT", 64, "Trend continuation", "TRANSITION / RANGE"),
        ("FOREX", "USDJPY", "NO TRADE", 46, "Mixed conditions", "TRANSITION / RANGE"),
        ("IQ OTC", "EURUSD", "PUT", 74, "Confirmed breakdown", "DOWNTREND"),
        ("IQ OTC", "GBPUSD", "NO TRADE", 51, "Mixed conditions", "TRANSITION / RANGE"),
        ("IQ OTC", "USDJPY", "WAIT", 61, "Trend pullback", "UPTREND"),
    ]
    out = []
    for market, pair, signal, score, strategy, regime in samples:
        out.append({
            "market": market, "pair": pair, "symbol": pair + ("-OTC" if market == "IQ OTC" else ""),
            "name": pair.replace("USD", "/USD"), "direction": signal, "signal": signal,
            "status": "SIMULATED PREVIEW — NOT LIVE", "score": score,
            "bull_score": score if signal == "CALL" else 48,
            "bear_score": score if signal == "PUT" else 45,
            "strategy": strategy, "regime": regime, "rsi": 56.2,
            "atr_pct": 0.046, "close": 1.08241 if pair == "EURUSD" else 150.125,
            "ema21": None, "ema50": None, "ema200": None, "macd_hist": None,
            "entry_reference": None, "binary_expiry": "Not available in demo mode",
            "expiry_bars": None, "payout": None, "break_even_win_rate": None,
            "cfd_stop": None, "cfd_target_2r": None,
            "reasons": ["Preview card only", "Connect a market-data provider to calculate live values"],
            "candle_time": None, "data_age_seconds": None, "bars_used": 0,
            "source": "SIMULATED — no live prices used",
        })
    return out



@app.middleware("http")
async def optional_basic_auth(request, call_next):
    if ACCESS_PASSWORD and request.url.path != "/healthz":
        auth = request.headers.get("authorization", "")
        ok = False
        if auth.lower().startswith("basic "):
            try:
                decoded = base64.b64decode(auth.split(" ", 1)[1]).decode("utf-8")
                _, password = decoded.split(":", 1)
                ok = secrets.compare_digest(password, ACCESS_PASSWORD)
            except Exception:
                ok = False
        if not ok:
            return JSONResponse(
                status_code=401,
                content={"detail": "Authentication required"},
                headers={"WWW-Authenticate": 'Basic realm="PAPPUS TITAN", charset="UTF-8"'},
            )
    return await call_next(request)

@app.get("/healthz", include_in_schema=False)
async def healthz():
    return {"ok": True}


@app.get("/", include_in_schema=False)
async def root():
    return FileResponse(STATIC / "index.html")


@app.get("/manifest.webmanifest", include_in_schema=False)
async def manifest():
    return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/sw.js", include_in_schema=False)
async def service_worker():
    return FileResponse(STATIC / "sw.js", media_type="application/javascript")


@app.get("/api/health")
async def health():
    live_enabled = bool(API_KEY)
    return {
        "app": "PAPPUS TITAN Android Command Center",
        "version": app.version,
        "mode": "LIVE DATA CONFIGURED" if live_enabled else "DEMO PREVIEW",
        "provider": "OTCharts read-only market data" if live_enabled else "Not connected",
        "api_key_configured": live_enabled,
        "source_status": cache["source_status"],
        "scan_interval_seconds": SCAN_INTERVAL,
        "timeframe": "5 minutes",
        "last_scan_utc": datetime.fromtimestamp(cache["last_scan"], timezone.utc).isoformat(timespec="seconds") if cache["last_scan"] else None,
        "last_scan_age_seconds": int(time.time() - cache["last_scan"]) if cache["last_scan"] else None,
        "watchlist": {"forex": FOREX_WATCHLIST, "iq_otc": IQ_WATCHLIST},
        "errors": cache["errors"][:8],
        "security_note": "Provider key is read only and stays on the server. Never enter your IQ Option password or session token.",
    }


@app.get("/api/scan")
async def scan(force: bool = False):
    if not API_KEY:
        return {"mode": "DEMO PREVIEW", "demo": True, "results": demo_results(), "errors": [], "last_scan_utc": None}
    async with scan_lock:
        if cache["last_scan"] and time.time() - cache["last_scan"] < SCAN_INTERVAL:
            return {"mode": "LIVE DATA", "demo": False, "results": cache["results"], "errors": cache["errors"], "last_scan_utc": datetime.fromtimestamp(cache["last_scan"], timezone.utc).isoformat(timespec="seconds")}
        results = await scan_live()
        return {"mode": "LIVE DATA", "demo": False, "results": results, "errors": cache["errors"], "last_scan_utc": datetime.fromtimestamp(cache["last_scan"], timezone.utc).isoformat(timespec="seconds")}


@app.get("/api/history")
async def history(limit: int = 100):
    limit = max(1, min(limit, 300))
    with db() as con:
        rows = con.execute("SELECT * FROM trades ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return {"trades": [dict(r) for r in rows]}


@app.post("/api/history")
async def add_trade(record: TradeRecord):
    trade_id = str(uuid.uuid4())
    with db() as con:
        con.execute(
            "INSERT INTO trades (id, created_at, market, symbol, direction, score, entry_price, expiry_bars, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (trade_id, now_iso(), record.market, record.symbol, record.direction, record.score, record.entry_price, record.expiry_bars, record.notes),
        )
    return {"ok": True, "id": trade_id}


@app.patch("/api/history/{trade_id}")
async def update_trade(trade_id: str, update: OutcomeUpdate):
    with db() as con:
        cur = con.execute(
            "UPDATE trades SET outcome=?, settled_price=?, notes=CASE WHEN notes='' THEN ? ELSE notes || ' | ' || ? END WHERE id=?",
            (update.outcome, update.settled_price, update.notes, update.notes, trade_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Trade record not found")
    return {"ok": True}


@app.get("/api/stats")
async def stats():
    with db() as con:
        rows = con.execute("SELECT outcome, COUNT(*) AS n FROM trades WHERE outcome IS NOT NULL GROUP BY outcome").fetchall()
        total_rows = con.execute("SELECT COUNT(*) AS n FROM trades").fetchone()
    counts = {r["outcome"]: r["n"] for r in rows}
    wins, losses = counts.get("WIN", 0), counts.get("LOSS", 0)
    decided = wins + losses
    return {
        "logged_trades": total_rows["n"], "wins": wins, "losses": losses,
        "ties": counts.get("TIE", 0), "void": counts.get("VOID", 0),
        "win_rate": round(100 * wins / decided, 1) if decided else None,
        "notice": "Statistics use only outcomes you manually record. Unsettled trades are excluded.",
    }


@app.exception_handler(Exception)
async def generic_exception_handler(request, exc):
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "type": exc.__class__.__name__})

