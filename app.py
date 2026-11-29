from __future__ import annotations

import asyncio
import base64
import math
import os
import re
import secrets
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
TWELVE_DATA_API_KEY = os.getenv("TWELVE_DATA_API_KEY", "").strip()
ACCESS_PASSWORD = os.getenv("PAPPUS_ACCESS_PASSWORD", "").strip()
SCAN_INTERVAL = max(900, int(os.getenv("PAPPUS_SCAN_INTERVAL_SECONDS", "900")))
TIMEFRAME_SECONDS = 300
CANDLE_LIMIT = 260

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
    "last_scan_success_count": 0,
    "last_scan_attempted": False,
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
            id TEXT PRIMARY KEY, created_at TEXT NOT NULL, market TEXT NOT NULL,
            symbol TEXT NOT NULL, direction TEXT NOT NULL, score INTEGER NOT NULL,
            entry_price REAL, expiry_bars INTEGER, outcome TEXT, settled_price REAL,
            notes TEXT DEFAULT ''
        )""")


@asynccontextmanager
async def lifespan(app: FastAPI):
    global http_client
    init_db()
    http_client = httpx.AsyncClient(
        timeout=httpx.Timeout(18.0, connect=8.0),
        headers={"User-Agent": "PAPPUS-TITAN-Android/0.2"},
    )
    try:
        yield
    finally:
        await http_client.aclose()


app = FastAPI(title="PAPPUS TITAN Android Command Center", version="0.2.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


async def provider_get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    if not API_KEY:
        raise RuntimeError("OTCHARTS_API_KEY is not configured on the server.")
    if http_client is None:
        raise RuntimeError("Provider HTTP client is not ready.")
    try:
        response = await http_client.get(
            f"{API_BASE}{path}", params=params or {},
            headers={"Authorization": f"Bearer {API_KEY}"},
        )
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Data provider connection failed: {exc.__class__.__name__}") from exc
    if response.status_code >= 400:
        try:
            payload = response.json()
            detail = str(payload.get("error") or payload.get("message") or payload)
        except Exception:
            detail = response.text[:300]
        raise RuntimeError(f"Data provider returned HTTP {response.status_code}: {detail}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise RuntimeError("Data provider returned invalid JSON.") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Data provider returned an unexpected response format.")
    return payload


def norm_symbol(value: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", value.upper()).replace("OTC", "")


async def load_catalogues(force: bool = False) -> None:
    if not API_KEY:
        cache["source_status"] = {"iq": "API key required", "forex": "API key required"}
        return
    # A successful catalogue is cached for one hour. Failed catalogues retry after one minute.
    age = time.time() - cache["symbols_loaded"]
    has_catalogue = bool(cache["catalogues"]["iq"] or cache["catalogues"]["forex"])
    if not force and has_catalogue and age < 3600:
        return
    if not force and not has_catalogue and age < 60:
        return

    statuses: dict[str, str] = {}
    catalogues: dict[str, list[dict[str, Any]]] = {"iq": [], "forex": []}
    errors: list[str] = []
    for venue in ("iq", "forex"):
        try:
            payload = await provider_get("/v1/symbols", {"venue": venue})
            symbols = payload.get("symbols", [])
            if not isinstance(symbols, list):
                raise RuntimeError("Catalogue response did not contain a symbols list.")
            catalogues[venue] = [x for x in symbols if isinstance(x, dict)]
            statuses[venue] = f"connected · {len(catalogues[venue])} instruments listed"
        except Exception as exc:
            statuses[venue] = f"unavailable · {exc}"
            errors.append(f"{venue.upper()}: {exc}")

    cache["catalogues"] = catalogues
    cache["source_status"] = statuses
    cache["symbols_loaded"] = time.time()
    cache["errors"] = errors[:30]


def find_instrument(catalogue: list[dict[str, Any]], pair: str, venue: str) -> dict[str, Any] | None:
    candidates = []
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
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def safe_round(value: float | None, digits: int = 6) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def analyse(raw: list[dict[str, Any]], instrument: dict[str, Any], market: str, pair: str, gaps: dict[str, Any] | None) -> dict[str, Any]:
    now = int(time.time())
    candles = []
    for item in raw:
        try:
            c = {k: float(item[k]) for k in ("open", "high", "low", "close")}
            c["time"] = int(item["time"])
            # Ignore the currently-forming 5-minute candle.
            if c["time"] + TIMEFRAME_SECONDS <= now:
                candles.append(c)
        except (KeyError, TypeError, ValueError):
            continue
    candles.sort(key=lambda x: x["time"])
    if len(candles) < 210:
        raise ValueError(f"Only {len(candles)} completed candles received; 210 required.")
    if gaps and int(gaps.get("missingBars", 0) or 0) > 0:
        raise ValueError(f"Data gap detected ({gaps.get('missingBars')} missing bars); signal withheld.")

    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    opens = [c["open"] for c in candles]
    e5, e21, e50, e200 = (ema(closes, p) for p in (5, 21, 50, 200))
    rsi_v = rsi(closes, 14)
    tr = []
    for i, c in enumerate(candles):
        prev = closes[i - 1] if i else c["close"]
        tr.append(max(c["high"] - c["low"], abs(c["high"] - prev), abs(c["low"] - prev)))
    atr = ema(tr, 14)[-1]
    macd_line = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    macd_hist = macd_line[-1] - ema(macd_line, 9)[-1]

    close, op, high, low = closes[-1], opens[-1], highs[-1], lows[-1]
    candle_range = max(high - low, 1e-12)
    close_location = (close - low) / candle_range
    prior_high, prior_low = max(highs[-21:-1]), min(lows[-21:-1])
    trend_up = close > e200[-1] and e21[-1] > e50[-1] > e200[-1]
    trend_down = close < e200[-1] and e21[-1] < e50[-1] < e200[-1]
    partial_up = close > e200[-1] and e21[-1] > e50[-1]
    partial_down = close < e200[-1] and e21[-1] < e50[-1]
    breakout_up, breakout_down = close > prior_high, close < prior_low
    pullback_up = close > e21[-1] and close - e21[-1] <= 1.25 * atr and e21[-1] > e50[-1]
    pullback_down = close < e21[-1] and e21[-1] - close <= 1.25 * atr and e21[-1] < e50[-1]
    sweep_low, sweep_high = low < prior_low and close > prior_low, high > prior_high and close < prior_high
    structure_up = max(highs[-5:]) > max(highs[-10:-5]) and closes[-1] > closes[-5]
    structure_down = min(lows[-5:]) < min(lows[-10:-5]) and closes[-1] < closes[-5]

    grouped: dict[int, dict[str, float]] = {}
    for c in candles:
        bucket = (c["time"] // 900) * 900
        if bucket not in grouped:
            grouped[bucket] = {"open": c["open"], "high": c["high"], "low": c["low"], "close": c["close"]}
        else:
            grouped[bucket]["high"] = max(grouped[bucket]["high"], c["high"])
            grouped[bucket]["low"] = min(grouped[bucket]["low"], c["low"])
            grouped[bucket]["close"] = c["close"]
    bars15 = [grouped[k] for k in sorted(grouped)]
    c15 = [x["close"] for x in bars15]
    if len(c15) >= 51:
        m20, m50 = ema(c15, 20)[-1], ema(c15, 50)[-1]
        mtf_up, mtf_down = c15[-1] > m20 > m50, c15[-1] < m20 < m50
    else:
        mtf_up = mtf_down = False

    vol_pct = atr / close * 100 if close else 0.0
    volatility_ok = 0.004 <= vol_pct <= 0.35

    def side_score(call: bool):
        score, reasons = 0, []
        if call:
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
                score += 20; reasons.append("Closed above prior 20-bar high"); setup = "Confirmed breakout"
            elif sweep_low and rsi_v is not None and rsi_v < 50:
                score += 15; reasons.append("Downside sweep/reclaim proxy"); setup = "Liquidity-sweep reversal"
            elif pullback_up:
                score += 15; reasons.append("Bullish EMA pullback structure"); setup = "Trend pullback"
            else:
                setup = "Trend continuation"
            if structure_up:
                score += 6; reasons.append("Recent swing structure improving")
            if mtf_up:
                score += 8; reasons.append("15-minute trend confirmation")
            if close > op and close_location >= .68 and abs(close-op) >= .25*atr:
                score += 10; reasons.append("Bullish candle closed near its high")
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
                score += 20; reasons.append("Closed below prior 20-bar low"); setup = "Confirmed breakdown"
            elif sweep_high and rsi_v is not None and rsi_v > 50:
                score += 15; reasons.append("Upside sweep/rejection proxy"); setup = "Liquidity-sweep reversal"
            elif pullback_down:
                score += 15; reasons.append("Bearish EMA pullback structure"); setup = "Trend pullback"
            else:
                setup = "Trend continuation"
            if structure_down:
                score += 6; reasons.append("Recent swing structure weakening")
            if mtf_down:
                score += 8; reasons.append("15-minute trend confirmation")
            if close < op and close_location <= .32 and abs(close-op) >= .25*atr:
                score += 10; reasons.append("Bearish candle closed near its low")
        if volatility_ok:
            score += 10; reasons.append("Volatility within guardrails")
        return min(score, 100), reasons, setup

    bull, bull_reasons, bull_setup = side_score(True)
    bear, bear_reasons, bear_setup = side_score(False)
    best = max(bull, bear)
    direction = "CALL" if bull > bear else "PUT" if bear > bull else "NONE"
    reasons = bull_reasons if direction == "CALL" else bear_reasons if direction == "PUT" else []
    setup = bull_setup if direction == "CALL" else bear_setup if direction == "PUT" else "Mixed conditions"
    regime = "UPTREND" if trend_up else "DOWNTREND" if trend_down else "TRANSITION / RANGE"
    data_age = max(0, now - candles[-1]["time"] - TIMEFRAME_SECONDS)
    is_open = instrument.get("open") is not False

    if not is_open:
        signal, status = "NO TRADE", "INSTRUMENT CLOSED"
    elif not volatility_ok:
        signal, status = "NO TRADE", "VOLATILITY FILTER"
    elif data_age > 2 * TIMEFRAME_SECONDS:
        signal, status = "NO TRADE", "STALE DATA"
    elif best >= 72 and direction != "NONE":
        signal, status = direction, "CONFIRMED · CLOSED CANDLE"
    elif best >= 58 and direction != "NONE":
        signal, status = "WAIT", "SETUP DEVELOPING"
    else:
        signal, status = "NO TRADE", "INSUFFICIENT CONFLUENCE"

    expiry = 2 if setup in ("Trend pullback", "Liquidity-sweep reversal") else 1 if "breakout" in setup.lower() or "breakdown" in setup.lower() else 2
    payout = instrument.get("payout")
    try:
        be_rate = 100 / (100 + float(payout)) * 100 if payout is not None and float(payout) > 0 else None
    except (TypeError, ValueError):
        be_rate = None
    entry = close
    if signal == "CALL":
        stop = min(lows[-8:]) - .25*atr
        target = entry + 2*max(entry-stop, .25*atr)
    elif signal == "PUT":
        stop = max(highs[-8:]) + .25*atr
        target = entry - 2*max(stop-entry, .25*atr)
    else:
        stop = target = None

    return {
        "market": market, "pair": pair, "symbol": instrument.get("symbol", pair),
        "name": instrument.get("name", pair), "direction": direction if signal in ("CALL", "PUT") else signal,
        "signal": signal, "status": status, "score": int(best), "bull_score": int(bull),
        "bear_score": int(bear), "strategy": setup, "regime": regime,
        "higher_timeframe": "UPTREND" if mtf_up else "DOWNTREND" if mtf_down else "NEUTRAL / INSUFFICIENT",
        "rsi": safe_round(rsi_v, 1), "atr_pct": safe_round(vol_pct, 4),
        "close": safe_round(close), "ema21": safe_round(e21[-1]),
        "ema50": safe_round(e50[-1]), "ema200": safe_round(e200[-1]),
        "macd_hist": safe_round(macd_hist, 8), "entry_reference": safe_round(entry),
        "binary_expiry": f"{expiry} × 5m ({expiry*5} minutes)" if signal in ("CALL", "PUT") else "Not recommended",
        "expiry_bars": expiry if signal in ("CALL", "PUT") else None,
        "payout": payout, "break_even_win_rate": safe_round(be_rate, 1),
        "cfd_stop": safe_round(stop), "cfd_target_2r": safe_round(target),
        "reasons": reasons, "candle_time": candles[-1]["time"],
        "data_age_seconds": data_age, "bars_used": len(candles),
        "source": "OTCharts read-only market data",
    }


async def scan_live() -> list[dict[str, Any]]:
    cache["last_scan_attempted"] = True
    results: list[dict[str, Any]] = []
    errors: list[str] = []

    cache["source_status"] = {
        "iq": "unavailable · Verified IQ Option OTC feed not connected; OTC disabled",
        "forex": "checking Twelve Data Forex feed"
    }

    if not TWELVE_DATA_API_KEY:
        cache["source_status"]["forex"] = "unavailable · TWELVE_DATA_API_KEY is missing"
        cache["results"] = []
        cache["last_scan_success_count"] = 0
        cache["last_scan"] = time.time()
        cache["errors"] = ["Add TWELVE_DATA_API_KEY in Render environment variables."]
        return []

    semaphore = asyncio.Semaphore(2)

    async def scan_one(pair: str):
        async with semaphore:
            try:
                if http_client is None:
                    raise RuntimeError("HTTP client is not ready.")

                symbol = pair[:3] + "/" + pair[3:]

                response = await http_client.get(
                    "https://api.twelvedata.com/time_series",
                    params={
                        "symbol": symbol,
                        "interval": "5min",
                        "outputsize": CANDLE_LIMIT,
                        "timezone": "UTC",
                        "apikey": TWELVE_DATA_API_KEY,
                    },
                )

                if response.status_code >= 400:
                    raise RuntimeError(
                        f"Twelve Data HTTP {response.status_code}"
                    )

                payload = response.json()

                if payload.get("status") == "error" or "code" in payload:
                    raise RuntimeError(
                        str(payload.get("message", "Provider returned an error"))
                    )

                values = payload.get("values")

                if not isinstance(values, list):
                    raise RuntimeError("No candle values returned.")

                candles = []

                for item in values:
                    try:
                        candle_time = datetime.strptime(
                            item["datetime"],
                            "%Y-%m-%d %H:%M:%S"
                        ).replace(tzinfo=timezone.utc).timestamp()

                        candles.append({
                            "time": int(candle_time),
                            "open": float(item["open"]),
                            "high": float(item["high"]),
                            "low": float(item["low"]),
                            "close": float(item["close"]),
                        })
                    except (KeyError, TypeError, ValueError):
                        continue

                candles.sort(key=lambda x: x["time"])

                instrument = {
                    "symbol": symbol,
                    "name": pair,
                    "open": True,
                    "payout": None,
                }

                result = analyse(
                    candles,
                    instrument,
                    "FOREX",
                    pair,
                    None
                )

                result["source"] = "Twelve Data FX candles"
                return result

            except Exception as exc:
                errors.append(f"FOREX {pair}: {exc}")
                return None

    scanned = await asyncio.gather(
        *(scan_one(pair) for pair in FOREX_WATCHLIST)
    )

    results = [item for item in scanned if item is not None]

    results.sort(
        key=lambda x: (
            0 if x["signal"] in ("CALL", "PUT") else 1,
            -x["score"],
            x["pair"]
        )
    )

    cache["results"] = results
    cache["last_scan_success_count"] = len(results)
    cache["last_scan"] = time.time()
    cache["errors"] = errors[:30]

    if results:
        cache["source_status"]["forex"] = (
            f"connected · {len(results)} Forex pairs analysed using Twelve Data"
        )
    else:
        cache["source_status"]["forex"] = (
            "unavailable · No valid Forex analysis produced"
        )

    return results


def demo_results() -> list[dict[str, Any]]:
    # Simulated cards exist only to preview the interface; never presented as live observations.
    samples = [
        ("FOREX", "EURUSD", "CALL", 78, "Trend pullback", "UPTREND"),
        ("FOREX", "GBPUSD", "WAIT", 64, "Trend continuation", "TRANSITION / RANGE"),
        ("FOREX", "USDJPY", "NO TRADE", 46, "Mixed conditions", "TRANSITION / RANGE"),
        ("IQ OTC", "EURUSD", "PUT", 74, "Confirmed breakdown", "DOWNTREND"),
        ("IQ OTC", "GBPUSD", "NO TRADE", 51, "Mixed conditions", "TRANSITION / RANGE"),
        ("IQ OTC", "USDJPY", "WAIT", 61, "Trend pullback", "UPTREND"),
    ]
    output = []
    for market, pair, signal, score, strategy, regime in samples:
        output.append({
            "market": market, "pair": pair, "symbol": pair + ("-OTC" if market == "IQ OTC" else ""),
            "name": pair, "direction": signal, "signal": signal,
            "status": "SIMULATED PREVIEW — NOT LIVE", "score": score,
            "bull_score": score if signal == "CALL" else 48,
            "bear_score": score if signal == "PUT" else 45,
            "strategy": strategy, "regime": regime, "rsi": 56.2,
            "atr_pct": 0.046, "close": None, "ema21": None, "ema50": None,
            "ema200": None, "macd_hist": None, "entry_reference": None,
            "binary_expiry": "Not available in demo mode", "expiry_bars": None,
            "payout": None, "break_even_win_rate": None, "cfd_stop": None,
            "cfd_target_2r": None, "reasons": ["Preview card only", "No live prices used"],
            "candle_time": None, "data_age_seconds": None, "bars_used": 0,
            "source": "SIMULATED — no live prices used",
        })
    return output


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
                status_code=401, content={"detail": "Authentication required"},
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


def current_mode() -> str:
    if not TWELVE_DATA_API_KEY:
        return "FREE FOREX KEY REQUIRED"

    if cache.get("last_scan_success_count", 0) > 0:
        return "LIVE FOREX DATA VERIFIED"

    if cache.get("last_scan_attempted"):
        return "DATA UNAVAILABLE"

    return "FOREX KEY CONFIGURED · NOT VERIFIED"

@app.get("/api/health")
async def health():
    return {
        "app": "PAPPUS TITAN Android Command Center",
        "version": app.version,
        "mode": current_mode(),
        "provider": "Twelve Data Forex",
        "api_key_configured": bool(TWELVE_DATA_API_KEY),
        "otcharts_key_configured": bool(API_KEY),
        "successful_instruments_last_scan": int(
            cache.get("last_scan_success_count", 0)
        ),
        "source_status": cache["source_status"],
        "scan_interval_seconds": SCAN_INTERVAL,
        "timeframe": "5 minutes",
        "last_scan_utc": (
            datetime.fromtimestamp(
                cache["last_scan"], timezone.utc
            ).isoformat(timespec="seconds")
            if cache["last_scan"] else None
        ),
        "last_scan_age_seconds": (
            int(time.time() - cache["last_scan"])
            if cache["last_scan"] else None
        ),
        "watchlist": {
            "forex": FOREX_WATCHLIST,
            "iq_otc": []
        },
        "errors": cache["errors"][:8],
        "security_note": "API keys remain on the server. Never enter broker passwords or session tokens."
    }


@app.get("/api/scan")
async def scan(force: bool = False):
    if not TWELVE_DATA_API_KEY:
        return {
            "mode": current_mode(),
            "demo": False,
            "results": [],
            "errors": ["Twelve Data API key is not configured."],
            "last_scan_utc": None
        }

    async with scan_lock:
        if (
            not force
            and cache["last_scan"]
            and time.time() - cache["last_scan"] < SCAN_INTERVAL
        ):
            return {
                "mode": current_mode(),
                "demo": False,
                "results": cache["results"],
                "errors": cache["errors"],
                "last_scan_utc": datetime.fromtimestamp(
                    cache["last_scan"], timezone.utc
                ).isoformat(timespec="seconds")
            }

        results = await scan_live()

        return {
            "mode": current_mode(),
            "demo": False,
            "results": results,
            "errors": cache["errors"],
            "last_scan_utc": datetime.fromtimestamp(
                cache["last_scan"], timezone.utc
            ).isoformat(timespec="seconds")
        }

@app.get("/api/history")
async def history(limit: int = 100):
    limit = max(1, min(limit, 300))
    with db() as con:
        rows = con.execute("SELECT * FROM trades ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
    return {"trades": [dict(row) for row in rows]}


@app.post("/api/history")
async def add_trade(record: TradeRecord):
    trade_id = str(uuid.uuid4())
    with db() as con:
        con.execute(
            """INSERT INTO trades
            (id, created_at, market, symbol, direction, score, entry_price, expiry_bars, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (trade_id, now_iso(), record.market, record.symbol, record.direction,
             record.score, record.entry_price, record.expiry_bars, record.notes),
        )
    return {"ok": True, "id": trade_id}


@app.patch("/api/history/{trade_id}")
async def update_trade(trade_id: str, update: OutcomeUpdate):
    with db() as con:
        cur = con.execute(
            """UPDATE trades SET outcome=?, settled_price=?,
            notes=CASE WHEN ?='' THEN notes WHEN notes='' THEN ? ELSE notes || ' | ' || ? END
            WHERE id=?""",
            (update.outcome, update.settled_price, update.notes,
             update.notes, update.notes, trade_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Trade record not found")
    return {"ok": True}


@app.get("/api/stats")
async def stats():
    with db() as con:
        rows = con.execute(
            "SELECT outcome, COUNT(*) AS n FROM trades WHERE outcome IS NOT NULL GROUP BY outcome"
        ).fetchall()
        total = con.execute("SELECT COUNT(*) AS n FROM trades").fetchone()
    counts = {row["outcome"]: row["n"] for row in rows}
    wins, losses = counts.get("WIN", 0), counts.get("LOSS", 0)
    decided = wins + losses
    return {
        "logged_trades": total["n"], "wins": wins, "losses": losses,
        "ties": counts.get("TIE", 0), "void": counts.get("VOID", 0),
        "win_rate": round(100 * wins / decided, 1) if decided else None,
        "notice": "Statistics use only outcomes manually recorded. Unsettled trades are excluded.",
    }


@app.exception_handler(Exception)
async def generic_exception_handler(request, exc):
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error", "type": exc.__class__.__name__},
    )
