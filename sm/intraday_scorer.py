"""Multi-factor confluence score (0-100) for each intraday watchlist pick, shown on its Telegram alert.
Research screening, not advice. In the 2-year replay (9,348 candidates) a score built from the testable pillars
did not separate winners from losers after costs (correlation +0.03; every band lost), so alerts are only held
back by it when MIN_ALERT_SCORE is set (repo variable; default 0 = every alert, with its score).

Pillars (points in WEIGHTS; a pillar whose data is missing scores None and the rest are re-weighted to 100):
  regime     NIFTY's move from the open, NIFTY vs its 15-minute EMA, F&O advance/decline -> TRENDING BULL / BEAR / CHOPPY
  sector     the stock's sector rank today in the trade's direction (from sm/intraday.py)
  news       a headline from the last 2 days (the watchlist's Google News hook)
  gap        GAP-AND-GO (gap >1.5% the trade's way, beyond the opening range) or FADE-UP / FADE-DOWN (gap >1.5%
             against the trade, now through the open and the opening range)
  volume     relative volume: today's volume vs the 20-day average at this time of day (Upstox quotes only)
  structure  VWAP, 9/20 EMA, PDH/PDL, CPR, RSI 14, ADX 14 on 5-minute bars, 15-minute trend: share of checks agreeing
  oi         yesterday's futures OI build-up (NSE F&O bhavcopy) and stock option PCR
Gate (pass/fail, before scoring): price >= ₹20 and, when volume is known, ₹5 cr traded today. ASM/GSM lists are not
read (NSE keeps F&O stocks out of ASM; a hook is left in gate())."""
import csv
import io
import json
import os
import threading
import time
import zipfile
from datetime import timedelta

import pandas as pd

from . import market as M
from . import structure as S
from . import upstox

WEIGHTS = {"regime": 15, "sector": 10, "news": 10, "gap": 15, "volume": 15, "structure": 15, "oi": 15}
MIN_ALERT_SCORE = float(os.environ.get("MIN_ALERT_SCORE") or 0)
MIN_PRICE, MIN_VALUE_CR = 20.0, 5.0
FO_URL = "https://nsearchives.nseindia.com/content/fo/BhavCopy_NSE_FO_0_0_0_%s_F_0000.csv.zip"
_CACHE, _LOCK = {"quotes": (0.0, {}), "fo": (None, {})}, threading.Lock()


# ------------------------------------------------------------------ data, each with a quiet fallback

def fo_positions(today=None):
    """{SYM: {"buildup", "oi_chg", "pcr", "call_wall", "put_wall", "date"}} from the last session's NSE F&O
    bhavcopy (futures OI summed over expiries; options of the nearest expiry). {} when NSE does not answer."""
    today = today or M.now_ist().date()
    with _LOCK:
        if _CACHE["fo"][0] == today:
            return _CACHE["fo"][1]
    d, hol = today - timedelta(days=1), M.holidays()
    while not M.is_trading_day(d, hol):
        d -= timedelta(days=1)
    f = M.DATA / f"fo_positions_{d:%Y%m%d}.json"
    try:
        out = json.loads(f.read_text()) if f.exists() else parse_fo(M.get(FO_URL % f"{d:%Y%m%d}", 60), str(d))
        if out and not f.exists():
            f.write_text(json.dumps(out))
    except Exception as e:
        print(f"scorer: F&O file for {d}: {str(e)[:120]}", flush=True)
        out = {}
    with _LOCK:
        _CACHE["fo"] = (today, out)
    return out


def classify(pc, oc, p=1.0, o=5.0):
    """The same thresholds as the india-derivatives tool: price 1 %, OI 5 %."""
    if oc >= o:
        return "long buildup" if pc >= p else "short buildup" if pc <= -p else None
    if oc <= -o:
        return "short covering" if pc >= p else "long unwinding" if pc <= -p else None
    return None


def parse_fo(zbytes, date):
    with zipfile.ZipFile(io.BytesIO(zbytes)) as z:
        text = z.read(z.namelist()[0]).decode()
    num = lambda v: float(v) if v not in (None, "", "-") else 0.0
    fut, opt = {}, {}
    for r in csv.DictReader(io.StringIO(text)):
        t, s = r["FinInstrmTp"].strip(), r["TckrSymb"].strip().upper()
        if t == "STF":
            fut.setdefault(s, []).append((r["XpryDt"], num(r["ClsPric"]), num(r.get("PrvsClsgPric")),
                                          num(r["OpnIntrst"]), num(r.get("ChngInOpnIntrst"))))
        elif t == "STO":
            opt.setdefault(s, []).append((r["XpryDt"], num(r["StrkPric"]), r["OptnTp"].strip().upper(),
                                          num(r["OpnIntrst"]), num(r["UndrlygPric"])))
    out = {}
    for s, fs in fut.items():
        fs.sort()
        _, close, prev, _, _ = fs[0]
        oi = sum(x[3] for x in fs)
        prev_oi = oi - sum(x[4] for x in fs)
        if not (close and prev and prev_oi > 0):
            continue
        pc, oc = (close / prev - 1) * 100, (oi / prev_oi - 1) * 100
        row = {"buildup": classify(pc, oc), "oi_chg": round(oc, 1), "price_chg": round(pc, 2), "date": date,
               "pcr": None, "call_wall": None, "put_wall": None}
        os_ = opt.get(s) or []
        if os_:
            near = min(x[0] for x in os_)
            os_ = [x for x in os_ if x[0] == near]
            spot = os_[0][4]
            ce = {k: v for _, k, t, v, _ in os_ if t == "CE"}
            pe = {k: v for _, k, t, v, _ in os_ if t == "PE"}
            if sum(ce.values()):
                row["pcr"] = round(sum(pe.values()) / sum(ce.values()), 2)
            above = {k: v for k, v in ce.items() if k > spot and v}
            below = {k: v for k, v in pe.items() if k < spot and v}
            row["call_wall"] = max(above, key=above.get) if above else None
            row["put_wall"] = max(below, key=below.get) if below else None
        out[s] = row
    return out


def live_quotes(syms):
    """{SYM: {"vwap", "volume", "ltp"}} plus "VIX", from Upstox (every 30 s at most); {} without a token or on error."""
    if not upstox.token():
        return {}
    with _LOCK:
        t, q = _CACHE["quotes"]
        if time.time() - t < 30:
            return q
    try:
        got = upstox.quotes([s + ".NS" for s in syms] + ["^INDIAVIX"])
        q = {y[:-3]: v for y, v in got.items() if y.endswith(".NS")}
        if "^INDIAVIX" in got:
            q["VIX"] = got["^INDIAVIX"]["ltp"]
    except Exception as e:
        print(f"scorer: Upstox quotes: {str(e)[:120]}", flush=True)
        q = {}
    with _LOCK:
        _CACHE["quotes"] = (time.time(), q)
    return q


# ------------------------------------------------------------------ indicators

def frame(bars):
    return pd.DataFrame(bars, columns=["open", "high", "low", "close"], dtype=float)


def adx(df, n=14):
    up, dn = df["high"].diff(), -df["low"].diff()
    plus = up.where((up > dn) & (up > 0), 0.0)
    minus = dn.where((dn > up) & (dn > 0), 0.0)
    tr = S.atr(df, n)
    pdi = 100 * plus.ewm(alpha=1 / n, adjust=False).mean() / tr
    mdi = 100 * minus.ewm(alpha=1 / n, adjust=False).mean() / tr
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, float("nan"))
    return dx.ewm(alpha=1 / n, adjust=False).mean()


def trend15(bars):
    """+1 / -1 / None: the last 15-minute close against its 9-period EMA (15-minute bars from three 5-minute bars)."""
    c = frame(bars)["close"]
    c15 = c.groupby(c.index // 3).last()
    if len(c15) < 5:
        return None
    e = S.ema(c15, 9).iloc[-1]
    return 1 if c15.iloc[-1] > e else -1 if c15.iloc[-1] < e else 0


def regime(snap):
    """{"name", "dir", "nifty_fo", "ad", "vix"}: TRENDING BULL when NIFTY is up from its open by 0.25% or more, above
    its 15-minute EMA and F&O stocks advance 1.2:1 or better; TRENDING BEAR the mirror; else CHOPPY/RANGE."""
    n = (snap.get("indices") or {}).get("NIFTY") or {}
    fo = n.get("from_open") or 0
    t15 = trend15(n["bars"]) if n.get("bars") else None
    up = sum(1 for r in snap.get("stocks", []) if (r.get("pct") or 0) > 0)
    dn = sum(1 for r in snap.get("stocks", []) if (r.get("pct") or 0) < 0)
    ad = round(up / dn, 2) if dn else None
    d = 0
    if fo >= 0.25 and t15 != -1 and (ad or 9) >= 1.2:
        d = 1
    elif fo <= -0.25 and t15 != 1 and (ad if ad is not None else 0) <= 1 / 1.2:
        d = -1
    return {"name": {1: "TRENDING BULL", -1: "TRENDING BEAR", 0: "CHOPPY/RANGE"}[d], "dir": d, "nifty_fo": fo, "ad": ad}


# ------------------------------------------------------------------ the score

def gate(p, q):
    """(passes, reason). shortcut: no ASM/GSM list is read (F&O stocks are kept out of ASM by NSE); add one here."""
    if (p.get("ltp") or 0) < MIN_PRICE:
        return False, f"price under ₹{MIN_PRICE:.0f}"
    if q.get("volume") and q["volume"] * p["ltp"] / 1e7 < MIN_VALUE_CR:
        return False, f"under ₹{MIN_VALUE_CR:.0f} cr traded today"
    return True, None


def score(p, row, side, reg, q, fo, daily, minute):
    """The pick's confluence: {"score", "pillars", "setup", "regime", "metrics", "levels", "gate"}."""
    sg, ltp = (1 if side == "long" else -1), p["ltp"]
    bars = row.get("bars") or []
    pts, m = {}, {}
    ok, why = gate(p, q)
    # 1 regime
    pts["regime"] = 15 if reg["dir"] == sg else 5 if reg["dir"] == 0 else 0
    # 2 sector
    k = p.get("sector_rank")
    pts["sector"] = None if not k else 10 if k <= 2 else 5 if k <= 4 else 0
    # 3 news: a headline from the last 2 days
    nw = p.get("news")
    if "news" in p:
        fresh = bool(nw) and pd.Timestamp(nw["time"]) >= pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=2)
        pts["news"] = 10 if fresh else 3 if nw else 0
        m["news"] = nw["title"] if nw else None
    else:
        pts["news"] = None
    # 4 gap, and the setup's name
    fo_ = row.get("from_open") or 0
    opn, prev = ltp / (1 + fo_ / 100), ltp / (1 + (row.get("pct") or 0) / 100)
    gap = (opn / prev - 1) * 100
    orh = max(b[1] for b in bars[:3]) if bars else None
    orl = min(b[2] for b in bars[:3]) if bars else None
    vwap = q.get("vwap")
    dl = daily or {}
    rvol = None
    if q.get("volume") and dl.get("vol20"):
        rvol = q["volume"] / (dl["vol20"] * max(minute, 15) / 375)   # shortcut: even pace through the day; real volume is U-shaped
    beyond_or = orh is not None and (ltp > orh if sg > 0 else ltp < orl)
    setup = "BREAKOUT" if sg > 0 else "BREAKDOWN"
    if sg * gap > 1.5 and beyond_or and (vwap is None or sg * (ltp - vwap) > 0) and (rvol is None or rvol > 1.5):
        setup, pts["gap"] = "GAP-AND-GO", 15
    elif sg * gap < -1.5 and sg * (ltp - opn) > 0 and beyond_or:
        setup, pts["gap"] = ("FADE-DOWN" if sg > 0 else "FADE-UP"), 15
    else:
        pts["gap"] = 7 if sg * gap > 0.5 else 0
    m["gap"] = round(gap, 2)
    # 5 volume
    pts["volume"] = None if rvol is None else 15 if rvol >= 2.5 else 12 if rvol >= 2 else 8 if rvol >= 1.5 else 0
    m["rvol"] = None if rvol is None else round(rvol, 2)
    # 6 structure: the share of checks that agree, of those with data
    df = frame(bars) if bars else None
    pdh, pdl, pdc = dl.get("pdh"), dl.get("pdl"), dl.get("pdc")
    piv = None
    if pdh and pdl and pdc:
        P = (pdh + pdl + pdc) / 3
        bc, tc = sorted(((pdh + pdl) / 2, 2 * P - (pdh + pdl) / 2))
        piv = {"P": P, "BC": bc, "TC": tc, "R1": 2 * P - pdl, "S1": 2 * P - pdh, "R2": P + pdh - pdl, "S2": P - (pdh - pdl)}
    checks = {"vwap": None if vwap is None else sg * (ltp - vwap) > 0,
              "ema": None if df is None or len(df) < 20 else bool(
                  sg * (S.ema(df.close, 9).iloc[-1] - S.ema(df.close, 20).iloc[-1]) > 0 and sg * (ltp - S.ema(df.close, 9).iloc[-1]) > 0),
              "pdh_pdl": None if not (pdh and pdl) else (ltp > pdh if sg > 0 else ltp < pdl),
              "cpr": None if not piv else (ltp > piv["TC"] if sg > 0 else ltp < piv["BC"]),
              "rsi": None, "adx": None, "trend15": None}
    if df is not None and len(df) >= 15:
        r = float(S.rsi(df.close, 14).iloc[-1])
        if r == r:                                   # NaN when there were no down (or up) moves: no reading
            checks["rsi"], m["rsi"] = (55 <= r <= 80) if sg > 0 else (20 <= r <= 45), round(r)
    if df is not None and len(df) >= 28:
        a = float(adx(df).iloc[-1])
        if a == a:
            checks["adx"], m["adx"] = a >= 20, round(a)
    t15 = trend15(bars) if bars else None
    checks["trend15"] = None if t15 is None else t15 == sg
    have = [v for v in checks.values() if v is not None]
    pts["structure"] = round(15 * sum(have) / len(have), 1) if have else None
    m["checks"] = checks
    m["vwap"] = vwap
    # 7 OI and PCR (yesterday's close)
    f = fo.get(p["sym"])
    if f:
        b = f.get("buildup")
        good, ok2 = ("long buildup", "short covering") if sg > 0 else ("short buildup", "long unwinding")
        pts["oi"] = (10 if b == good else 5 if b == ok2 else 0) + (5 if f.get("pcr") and (f["pcr"] > 1.0 if sg > 0 else f["pcr"] < 0.7) else 0)
        m["oi"] = f
    else:
        pts["oi"] = None
    avail = {k: v for k, v in pts.items() if v is not None}
    total = round(100 * sum(avail.values()) / sum(WEIGHTS[k] for k in avail)) if avail else None
    return {"score": total if ok else 0, "pillars": pts, "setup": setup, "regime": reg, "metrics": m,
            "levels": levels(ltp, sg, p, bars, vwap, piv, dl, f, orh, orl), "gate": why}


def levels(ltp, sg, p, bars, vwap, piv, dl, f, orh, orl):
    """Confirmation level, and the two nearest reference levels below (support) and above (resistance) the price."""
    lv = [("VWAP", vwap), ("PDH", dl.get("pdh")), ("PDL", dl.get("pdl")), ("stop", p.get("stop")), ("target", p.get("target"))]
    if piv:
        lv += [("CPR top", piv["TC"]), ("CPR bottom", piv["BC"]), ("R1", piv["R1"]), ("S1", piv["S1"]), ("R2", piv["R2"]), ("S2", piv["S2"])]
    if f:
        lv += [("call OI wall", f.get("call_wall")), ("put OI wall", f.get("put_wall"))]
    if bars:
        lv += [("day high", max(b[1] for b in bars)), ("day low", min(b[2] for b in bars))]
    lv = [(n, round(v, 2)) for n, v in lv if v]
    below = sorted([x for x in lv if x[1] < ltp], key=lambda x: -x[1])[:2]
    above = sorted([x for x in lv if x[1] > ltp], key=lambda x: x[1])[:2]
    pd_, or_ = (dl.get("pdh"), orh) if sg > 0 else (dl.get("pdl"), orl)
    conf = ("PDH" if sg > 0 else "PDL", pd_) if pd_ and sg * (ltp - pd_) > 0 else ("opening range", or_)
    return {"confirmation": conf if conf[1] else None, "support": below, "resistance": above}


def score_all(w, snap, daily, minute):
    """Attach p["conf"] to every pick in w (the watchlist); a pick whose scoring fails gets None, never an error."""
    picks = w.get("long", []) + w.get("short", [])
    if not picks:
        return w
    rows = {r["sym"]: r for r in snap.get("stocks", [])}
    reg, fo = regime(snap), fo_positions()
    q = live_quotes([p["sym"] for p in picks])
    reg = {**reg, "vix": q.get("VIX")}
    for p in picks:
        try:
            p["conf"] = score(p, rows.get(p["sym"], {}), p["side"], reg, q.get(p["sym"], {}), fo, (daily or {}).get(p["sym"]), minute)
        except Exception as e:
            print(f"scorer: {p['sym']}: {str(e)[:120]}", flush=True)
            p["conf"] = None
    return w


if __name__ == "__main__":
    import math
    up = [[100 + i * 0.3, 100.4 + i * 0.3, 99.8 + i * 0.3, 100.3 + i * 0.3] for i in range(40)]   # a steady 5-minute climb
    snap = {"indices": {"NIFTY": {"from_open": 0.6, "bars": up}},
            "stocks": [{"sym": "A", "pct": 3.0}, {"sym": "B", "pct": 1.0}, {"sym": "C", "pct": -0.5}]}
    reg = regime(snap)
    assert reg["name"] == "TRENDING BULL" and reg["ad"] == 2.0, reg
    assert regime({**snap, "indices": {"NIFTY": {"from_open": 0.1, "bars": up}}})["name"] == "CHOPPY/RANGE"
    p = {"sym": "A", "ltp": 112.0, "stop": 110.5, "target": 115.0, "sector_rank": 1, "side": "long",
         "news": {"time": pd.Timestamp.now(tz="UTC").isoformat(), "title": "A wins order"}}
    row = {"bars": up, "pct": 4.0, "from_open": 2.0}
    daily = {"pdh": 105.0, "pdl": 101.0, "pdc": 103.0, "vol20": 1e6}
    q = {"vwap": 108.0, "volume": 2.4e6}                      # 2.4x the day's average by midday -> rvol about 4.8
    fo = {"A": {"buildup": "long buildup", "pcr": 1.2, "call_wall": 120.0, "put_wall": 105.0, "oi_chg": 6.0}}
    c = score(p, row, "long", reg, q, fo, daily, 187)
    assert c["pillars"]["regime"] == 15 and c["pillars"]["sector"] == 10 and c["pillars"]["news"] == 10, c["pillars"]
    assert c["pillars"]["volume"] == 15 and c["pillars"]["oi"] == 15 and c["metrics"]["rvol"] > 2.5, c
    assert c["metrics"]["checks"]["vwap"] and c["metrics"]["checks"]["pdh_pdl"] and c["metrics"]["checks"]["trend15"], c["metrics"]
    assert c["score"] >= 80 and c["gate"] is None, c["score"]
    assert c["levels"]["confirmation"] == ("PDH", 105.0) and c["levels"]["support"][0][1] < 112 < c["levels"]["resistance"][0][1], c["levels"]
    # missing data: no quotes, no OI, no news -> those pillars drop out and the rest are re-weighted, no error
    c2 = score({k: v for k, v in p.items() if k != "news"}, row, "long", reg, {}, {}, daily, 187)
    assert c2["pillars"]["volume"] is None and c2["pillars"]["oi"] is None and c2["pillars"]["news"] is None, c2["pillars"]
    assert 0 <= c2["score"] <= 100, c2
    # gate: a ₹12 stock is skipped
    assert score({**p, "ltp": 12.0}, row, "long", reg, q, fo, daily, 187)["gate"] == "price under ₹20"
    # a short against a bull regime gets no regime points
    assert score({**p, "side": "short"}, row, "short", reg, q, fo, daily, 187)["pillars"]["regime"] == 0
    assert classify(2.0, 6.0) == "long buildup" and classify(-2.0, 6.0) == "short buildup" and classify(0.5, 9.0) is None
    assert not math.isnan(float(adx(frame(up)).iloc[-1]))
    print("ok:", c["score"], c["setup"], c["pillars"], "| missing data:", c2["score"])
