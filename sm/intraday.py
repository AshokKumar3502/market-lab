"""Intraday watchlist: the F&O stocks whose move today meets fixed, visible rules, long and short side, with a
stop at the 30-minute swing and a 2R target. Built from the Smart Money snapshot (feed.snapshot()).
Rules, not advice: they are not backtested, and nothing here knows your capital or risk.
    python -m sm.intraday     # self-check"""

RULES = {
    "long": ["NIFTY is up from its open", "up from the open by at least 1x its normal daily range",
             "latest structure break is bullish", "its sector is up today", "stop (30-minute swing low) 0.5% to 2% below the price",
             "entries before 14:00 IST only"],
    "short": ["NIFTY is down from its open", "down from the open by at least 1x its normal daily range",
              "latest structure break is bearish", "its sector is down today", "stop (30-minute swing high) 0.5% to 2% above the price",
              "entries before 14:00 IST only"],
    "rank": "strongest move first (displacement), +0.5 when beyond yesterday's high / low; at most 2 per sector, 5 per side. "
            "The checks from the rest of the site are shown for information: in the replay none of them predicted the result",
    "trades": "Today's trades: the first 2 picks of the day, kept with their stop and target until 15:15. In the replay the "
              "first two did better than later picks and kept the worst day near -2R (all picks: -11.6R)",
}
# From the 60-session replay (sm/intraday_backtest.py, Sep-Dec 2026): picks against NIFTY's move, moves under 1x the
# normal range, stops nearer than 0.5% and entries from 14:00 lost on average in both halves of the data.
# A stop farther than 2% is too much for a day trade.
MIN_DISP, MIN_RISK_PCT, MAX_RISK_PCT, PER_SIDE, PER_SECTOR, SWING_BARS = 1.0, 0.5, 2.0, 5, 2, 6
LAST_ENTRY_MIN = 285      # 14:00 IST, in minutes since 09:15
MAX_TRADES = 2            # the day's first picks only: later ones did worse and stacked losses on reversal days
EXIT_MIN = 360            # 15:15 IST


def _pick(r, side, sector_pct):
    """One stock's setup on one side, or None. r is a feed.snapshot() stock row."""
    bars, ltp, disp = r.get("bars") or [], r.get("ltp"), r.get("disp") or 0
    struct = ((r.get("read") or {}).get("struct") or {})
    sgn = 1 if side == "long" else -1
    if len(bars) < 3 or not ltp or sgn * disp < MIN_DISP or struct.get("dir") != ("bull" if side == "long" else "bear"):
        return None
    if sgn * sector_pct.get(r["sector"], 0) <= 0:
        return None
    swing = bars[-SWING_BARS:]
    stop = min(b[2] for b in swing) if side == "long" else max(b[1] for b in swing)
    risk = sgn * (ltp - stop)
    if not MIN_RISK_PCT <= risk / ltp * 100 <= MAX_RISK_PCT:
        return None
    beyond = (r.get("pdh") and ltp > r["pdh"]) if side == "long" else (r.get("pdl") and ltp < r["pdl"])
    why = [f"{abs(disp):.1f}x normal range from open", f"{struct.get('type')} {struct.get('dir')} {struct.get('time') or ''}".strip(),
           f"sector {sector_pct[r['sector']]:+.2f}%"] + (["above yesterday's high" if side == "long" else "below yesterday's low"] if beyond else [])
    return {"sym": r["sym"], "name": r.get("name"), "sector": r["sector"], "ltp": ltp, "pct": r.get("pct"), "from_open": r.get("from_open"),
            "disp": disp, "entry": ltp, "stop": round(stop, 2), "target": round(ltp + sgn * 2 * risk, 2),
            "risk_pct": round(risk / ltp * 100, 2), "score": round(abs(disp) + (0.5 if beyond else 0), 2), "why": why}


def build(snap, minute=None, confirm=None):
    """The watchlist from a feed.snapshot(). minute = minutes since 09:15 IST (None: take it from the clock).
    confirm(row, side) -> [{"pts", "text"}]: evidence from elsewhere, shown with each pick; it does not change the
    ranking (in the 60-session replay none of these checks predicted the result)."""
    if minute is None:
        from . import market as M
        minute = M.minute_now()
    sector_pct = {s["name"]: s["pct"] for s in snap.get("sectors", [])}
    out = {"time": snap.get("time"), "market": snap.get("market"), "rules": RULES, "long": [], "short": []}
    nifty = (snap.get("indices") or {}).get("NIFTY") or {}
    out["nifty"] = {"pct": nifty.get("pct"), "from_open": nifty.get("from_open"),
                    "struct": ((nifty.get("read") or {}).get("struct") or {}).get("dir")}
    if snap.get("market") == "open" and minute < 15:
        out["note"] = "The list forms after 09:30 IST, once the first 15 minutes have traded."
        return out
    if snap.get("market") == "open" and minute >= LAST_ENTRY_MIN:
        out["note"] = ("After 14:00 IST: no new entries (in testing, trades entered after 14:00 lost on average). "
                       "Manage trades taken earlier with their stop and target; Zerodha squares off MIS from 15:12 / 15:25.")
        return out
    fo = nifty.get("from_open") or 0
    nifty_dir = "long" if fo > 0 else "short" if fo < 0 else None
    rows = {r["sym"]: r for r in snap.get("stocks", [])}
    for side in ("long", "short"):
        if side != nifty_dir:                 # only the side NIFTY is moving today
            continue
        picks = list(filter(None, (_pick(r, side, sector_pct) for r in rows.values())))
        order = sorted(sector_pct, key=lambda s: -sector_pct[s] if side == "long" else sector_pct[s])
        for p in picks:
            p["side"] = side
            # 1 = the day's strongest sector for a long, weakest for a short: in the 2-year replay the only alerts
            # near break-even after costs were in that sector
            p["sector_rank"], p["sectors_n"] = order.index(p["sector"]) + 1, len(order)
            p["confirm"] = confirm(rows[p["sym"]], side) if confirm else []
        picks.sort(key=lambda p: -p["score"])
        per = {}
        for p in picks:
            if per.get(p["sector"], 0) < PER_SECTOR and len(out[side]) < PER_SIDE:
                out[side].append(p)
                per[p["sector"]] = per.get(p["sector"], 0) + 1
    if snap.get("market") != "open":
        out["note"] = "Market closed: this is the list as the last session ended, for review, not for trading now."
    return out


def day_trades(w, log, today, rows, minute):
    """Keep the day's first MAX_TRADES picks in log ({date: [trade]}) and say where each stands now.
    w: build()'s watchlist; rows: {sym: feed.snapshot() stock row} (its 5-minute bars, from 09:15); minute since 09:15."""
    trades = log.setdefault(str(today), [])
    if w.get("market") == "open" and 15 <= minute < LAST_ENTRY_MIN:
        have = {(t["sym"], t["side"]) for t in trades}
        for p in w["long"] + w["short"]:                     # strongest first
            if len(trades) < MAX_TRADES and (p["sym"], p["side"]) not in have:
                trades.append({k: p[k] for k in ("sym", "name", "sector", "side", "entry", "stop", "target", "risk_pct")}
                              | {"bar": minute // 5, "time": f"{(555 + minute) // 60:02d}:{(555 + minute) % 60:02d}"})
    out = []
    for t in trades:
        r, sg = rows.get(t["sym"]) or {}, (1 if t["side"] == "long" else -1)
        risk, status, px = abs(t["entry"] - t["stop"]), "open", r.get("ltp")
        for k, (o, h, lo, c) in enumerate(r.get("bars") or []):
            if k <= t["bar"]:
                continue
            if k >= EXIT_MIN // 5:                            # out at 15:15
                status, px = "closed 15:15", o
                break
            if (lo <= t["stop"]) if sg > 0 else (h >= t["stop"]):
                status, px = "stop hit", t["stop"]
                break
            if (h >= t["target"]) if sg > 0 else (lo <= t["target"]):
                status, px = "target hit", t["target"]
                break
        R = round(sg * (px - t["entry"]) / risk, 2) if px and risk else None
        out.append({**t, "status": status, "now": px, "R": R, "pnl100": round(sg * (px - t["entry"]) * 100) if px else None})
    return out


if __name__ == "__main__":
    up = [[101.6, 102, 101.5, 101.9], [101.9, 102.5, 101.8, 102.4], [102.4, 103, 102.0, 102.8]]
    row = lambda sym, sec, disp, d, bars, ltp: {"sym": sym, "name": sym, "sector": sec, "ltp": ltp, "pct": disp, "from_open": disp,
                                                "disp": disp, "pdh": 101, "pdl": 99, "bars": bars, "read": {"struct": {"type": "BOS", "dir": d}}}
    snap = {"market": "open", "indices": {"NIFTY": {"from_open": 0.4}}, "sectors": [{"name": "IT", "pct": 1.0}, {"name": "BANK", "pct": -1.0}], "stocks": [
        row("A", "IT", 1.2, "bull", up, 102.8), row("B", "IT", 0.9, "bull", up, 102.8), row("C", "IT", 2.0, "bull", up, 102.8),
        row("D", "IT", 0.3, "bull", up, 102.8),                   # too small a move
        row("E", "BANK", 1.5, "bull", up, 102.8),                 # sector down: no long
        row("F", "BANK", -1.1, "bear", [[98.9, 99.0, 98.4, 98.5], [98.5, 98.7, 98.1, 98.3], [98.3, 98.6, 97.9, 98.0]], 98.0),
        row("G", "BANK", -1.4, "bear", [[100, 101, 98, 98.2], [98.2, 98.4, 97.9, 98.1], [98.1, 98.3, 97.8, 98.0]], 98.0)]}  # stop 3% away
    w = build(snap, minute=60)
    assert [p["sym"] for p in w["long"]] == ["C", "A"], w["long"]          # B: move under 1x; D too small; E sector down
    assert w["short"] == [], w["short"]                                    # NIFTY up: longs only
    down = {**snap, "indices": {"NIFTY": {"from_open": -0.4}}}
    ws = build(down, minute=60)
    assert ws["long"] == [] and [p["sym"] for p in ws["short"]] == ["F"], ws
    assert (w["long"][0]["sector_rank"], w["long"][0]["sectors_n"]) == (1, 2) and ws["short"][0]["sector_rank"] == 1
    a = w["long"][1]
    assert a["stop"] == 101.5 and a["target"] == round(102.8 + 2 * (102.8 - 101.5), 2), a
    assert ws["short"][0]["stop"] == 99.0 and ws["short"][0]["target"] < 98.0
    assert build(snap, minute=5)["long"] == [] and build(snap, minute=290)["long"] == []   # before 09:30, after 14:00
    # evidence from the rest of the site is shown, not ranked on
    against = lambda r, side: [{"pts": -2.0, "text": "below its 50-day average"}] if r["sym"] == "C" else []
    w2 = build(snap, minute=60, confirm=against)
    assert [p["sym"] for p in w2["long"]] == ["C", "A"] and w2["long"][0]["confirm"][0]["pts"] == -2.0, w2["long"]
    # today's trades: the first 2 picks, kept; A's later bar reaches its target (105.4), C stays open
    log, rows = {}, {r["sym"]: r for r in snap["stocks"]}
    t1 = day_trades(w, log, "d", rows, 15)                                # 09:30, entry bar 3
    assert [(t["sym"], t["status"]) for t in t1] == [("C", "open"), ("A", "open")], t1
    rows["A"] = {**rows["A"], "bars": up + [[102.8, 103, 102.7, 102.9], [102.9, 105.6, 102.8, 105.5]], "ltp": 105.5}
    t2 = day_trades(build(down, minute=70), log, "d", rows, 70)          # later picks do not join
    assert [(t["sym"], t["status"], t["R"]) for t in t2] == [("C", "open", 0.0), ("A", "target hit", 2.0)], t2
    print("ok:", [(p["sym"], p["entry"], p["stop"], p["target"]) for p in w["long"] + ws["short"]])
