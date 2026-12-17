"""Upstox prices for the Smart Money feed, in the same shape as feed.spark() (1-minute closes since the open, the last
price, the previous close), so the rest of the feed does not change. Used only when UPSTOX_ANALYTICS_TOKEN is set
(the hosted live-alert job); anything Upstox cannot answer falls back to Yahoo.
Upstox allows 2,000 calls per 30 minutes: each symbol's minutes so far are fetched once (one call each), then one
OHLC call (up to 500 symbols) per cycle adds the latest minutes.
    UPSTOX_ANALYTICS_TOKEN=... python -m sm.upstox      # prints NIFTY and two stocks, never the token"""
import gzip
import json
import os
import threading
import time
from datetime import timedelta
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

API = "https://api.upstox.com"
INSTRUMENTS = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
INDEX_KEYS = {"^NSEI": "NSE_INDEX|Nifty 50", "^NSEBANK": "NSE_INDEX|Nifty Bank", "^BSESN": "BSE_INDEX|SENSEX",
              "^INDIAVIX": "NSE_INDEX|India VIX"}
KEYS, SERIES, PREV = {}, {}, {}       # yahoo symbol -> instrument key, 1-minute closes, previous close


def token():
    return os.environ.get("UPSTOX_ANALYTICS_TOKEN")


def call(path, **params):
    url = f"{API}{path}" + ("?" + urllib.parse.urlencode(params, safe=",") if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token()}", "Accept": "application/json",
                                              "User-Agent": "Mozilla/5.0"})      # Upstox's firewall refuses Python's default
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:      # Upstox says why (bad token, limit); never the token itself
        raise RuntimeError(f"upstox {path}: HTTP {e.code} {e.read()[:300].decode(errors='replace')}") from None
    if d.get("status") != "success":
        raise RuntimeError(f"upstox {path}: {str(d)[:200]}")
    return d["data"]


def keys():
    """NSE equity symbol -> Upstox instrument key, from Upstox's public instrument file (once a run)."""
    if not KEYS:
        req = urllib.request.Request(INSTRUMENTS, headers={"User-Agent": "Mozilla/5.0"})
        rows = json.loads(gzip.decompress(urllib.request.urlopen(req, timeout=60).read()))
        KEYS.update({r["trading_symbol"] + ".NS": r["instrument_key"] for r in rows
                     if r.get("segment") == "NSE_EQ" and r.get("instrument_type") == "EQ"})
        KEYS.update(INDEX_KEYS)
    return KEYS


def minutes(key):
    """Today's 1-minute closes so far (UTC index), oldest first."""
    c = call(f"/v3/historical-candle/intraday/{urllib.parse.quote(key, safe='')}/minutes/1")["candles"]
    s = pd.Series([x[4] for x in c], index=pd.to_datetime([x[0] for x in c]).tz_convert("UTC"), dtype=float)
    return s.sort_index()


def ts(ms):
    return pd.Timestamp(int(ms), unit="ms", tz="UTC").floor("min")


def fetch(ysyms):
    """{yahoo symbol: {"closes", "ltp", "prev", "time"}} for the symbols Upstox knows."""
    k = keys()
    want = [y for y in ysyms if y in k]
    fresh = [y for y in want if y not in SERIES]
    if fresh:                                   # previous close once a day, in 500-symbol calls
        for i in range(0, len(fresh), 500):
            d = call("/v3/market-quote/ltp", instrument_key=",".join(k[y] for y in fresh[i:i + 500]))
            by = {v["instrument_token"]: v for v in d.values()}
            for y in fresh[i:i + 500]:
                if k[y] in by:
                    PREV[y] = by[k[y]].get("cp")
        for y in fresh:                          # the minutes so far, one call each (the first run of the day only)
            try:
                SERIES[y] = minutes(k[y])
            except Exception:
                SERIES[y] = pd.Series(dtype=float, index=pd.DatetimeIndex([], tz="UTC"))
            time.sleep(0.15)                     # under 500 calls a minute
    out = {}
    for i in range(0, len(want), 500):
        d = call("/v3/market-quote/ohlc", instrument_key=",".join(k[y] for y in want[i:i + 500]), interval="I1")
        by = {v["instrument_token"]: v for v in d.values()}
        for y in want[i:i + 500]:
            v = by.get(k[y])
            if not v or not v.get("last_price"):
                continue
            s = SERIES[y]
            for o in (v.get("prev_ohlc"), v.get("live_ohlc")):     # the minute just closed, then the one forming now
                if o and o.get("ts") and o.get("close"):
                    s.loc[ts(o["ts"])] = float(o["close"])
            if (v.get("live_ohlc") or {}).get("ts"):
                s.loc[ts(v["live_ohlc"]["ts"])] = float(v["last_price"])
            SERIES[y] = s = s.sort_index()
            out[y] = {"closes": s, "ltp": float(v["last_price"]), "prev": PREV.get(y), "time": int(time.time())}
    return out


def quotes(ysyms):
    """{yahoo symbol: {"vwap", "volume", "ltp"}} from Upstox full quotes (500 a call): the day's VWAP (Upstox's
    average_price) and volume so far, which the 1-minute closes do not carry. Indices give only ltp."""
    k = keys()
    want = [y for y in ysyms if y in k]
    out = {}
    for i in range(0, len(want), 500):
        d = call("/v2/market-quote/quotes", instrument_key=",".join(k[y] for y in want[i:i + 500]))
        by = {v.get("instrument_token"): v for v in d.values()}
        for y in want[i:i + 500]:
            v = by.get(k[y])
            if v and v.get("last_price"):
                out[y] = {"ltp": v["last_price"], "vwap": v.get("average_price") or None, "volume": v.get("volume") or 0}
    return out


_GATE = {"lock": threading.Lock(), "next": 0.0}


def _paced(path):
    """call() spaced 1 s apart across threads (1,800 per 30 minutes, under Upstox's 2,000); waits out a 429."""
    for attempt in range(5):
        with _GATE["lock"]:
            wait = _GATE["next"] - time.time()
            _GATE["next"] = max(time.time(), _GATE["next"]) + 1.0
        if wait > 0:
            time.sleep(wait)
        try:
            return call(path)
        except RuntimeError as e:
            if "HTTP 429" not in str(e) or attempt == 4:
                raise
            time.sleep(60)


def history(key, unit, interval, start, end):
    """Candles from start to end (dates), oldest first, IST index, columns open/high/low/close/volume.
    Minute candles come a month per call (Upstox's limit, available from January 2022); days in one call."""
    step = 27 if unit == "minutes" else 3000
    rows, to = [], end
    while to >= start:
        fr = max(start, to - timedelta(days=step))
        rows += _paced(f"/v3/historical-candle/{urllib.parse.quote(key, safe='')}/{unit}/{interval}/{to}/{fr}")["candles"]
        to = fr - timedelta(days=1)
    df = pd.DataFrame([r[:6] for r in rows], columns=["t", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df.pop("t")).dt.tz_convert("Asia/Kolkata")
    return df[~df.index.duplicated()].sort_index().astype(float)


if __name__ == "__main__":
    got = fetch(["^NSEI", "RELIANCE.NS", "BAJAJ-AUTO.NS"])
    for y, g in got.items():
        print(y, "ltp", g["ltp"], "prev", g["prev"], "minutes", len(g["closes"]),
              "last", g["closes"].index[-1].tz_convert("Asia/Kolkata").strftime("%H:%M") if len(g["closes"]) else "-")
    assert "^NSEI" in got and len(got) == 3, list(got)
    q = quotes(["RELIANCE.NS", "BAJAJ-AUTO.NS", "^INDIAVIX"])
    print("full quotes:", {y: v for y, v in q.items()})
    assert q.get("RELIANCE.NS", {}).get("vwap") and q["RELIANCE.NS"]["volume"] > 0, q
