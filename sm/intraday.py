"""Intraday watchlist: the F&O stocks whose move today meets fixed, visible rules, long and short side, with a
stop at the 30-minute swing and a 2R target. Built from the Smart Money snapshot (feed.snapshot()).
Rules, not advice: they are not backtested, and nothing here knows your capital or risk.
    python -m sm.intraday     # self-check"""

from .intraday_config import C, NAME as PROFILE, hm


def rules_text(c=C):
    """The rules as the watchlist page lists them, for the active profile."""
    out = {}
    for side, up, sw in (("long", "up", "low"), ("short", "down", "high")):
        mv = [f"{up} from the open by at least {c['MIN_DISP']:g}x its normal daily range"
              + (f" and at most {c['MAX_DISP']:g}x (room left)" if c["MAX_DISP"] else "")] if c["ENTRY_MODE"] != "pullback" else []
        if c["ENTRY_MODE"] != "momentum":
            mv.append(("or: " if mv else "") + f"after a {c['PB_IMPULSE']:g}x move, back within {c['PB_ZONE_PCT']:g}% of VWAP "
                      f"or the 15-minute opening range {'high' if side == 'long' else 'low'}")
        out[side] = ([f"NIFTY is {up} from its open" + (f" by {c['MIN_NIFTY_MOVE']:g}% or more" if c["MIN_NIFTY_MOVE"] else "")] + mv
                     + [f"latest structure break is {'bullish' if side == 'long' else 'bearish'}", f"its sector is {up} today",
                        f"stop (30-minute swing {sw}) {c['MIN_STOP_PCT']:g}% to {c['MAX_STOP_PCT']:g}% {'below' if side == 'long' else 'above'} the price",
                        f"entries {hm(c['MIN_ENTRY_MIN'])} to {hm(c['MAX_ENTRY_MIN'])} IST only"])
    out["rank"] = (("relative strength vs NIFTY + RVOL + room left to the normal range; "
                    f"{c['MAX_DAILY_ALERTS']} Telegram alerts a day, {c['ALERTS_PER_SECTOR']} per sector. ")
                   if c["RANKER"] == "top5" else
                   "strongest move first (displacement), +0.5 when beyond yesterday's high / low; at most 2 per sector, 5 per side. ") + \
        "The checks from the rest of the site are shown for information: in the replay none of them predicted the result"
    out["trades"] = (f"Today's trades: the first 2 picks of the day, kept with their stop and target until 15:15"
                     + (f", stop to entry at +{c['BREAKEVEN_R']:g}R" if c["BREAKEVEN_R"] else "") + f". Profile: {PROFILE}.")
    return out


RULES = rules_text()
# From the 60-session replay (sm/intraday_backtest.py, Sep-Dec 2026): picks against NIFTY's move, moves under 1x the
# normal range, stops nearer than 0.5% and entries from 14:00 lost on average in both halves of the data.
# A stop farther than 2% is too much for a day trade.
MIN_DISP, MIN_RISK_PCT, MAX_RISK_PCT = C["MIN_DISP"], C["MIN_STOP_PCT"], C["MAX_STOP_PCT"]
PER_SIDE, PER_SECTOR, SWING_BARS = 5, 2, 6
LAST_ENTRY_MIN = C["MAX_ENTRY_MIN"]      # baseline 285 = 14:00 IST, in minutes since 09:15
MAX_TRADES = 2            # the day's first picks only: later ones did worse and stacked losses on reversal days
EXIT_MIN = 360            # 15:15 IST


def entry_kind(sg, disp, peak, ltp, orh, orl, vwap, c=C):
    """"momentum", "pullback" or None: whether the move from open qualifies. sg +1 long / -1 short; disp and peak
    (the best move so far, on the trade's side) in multiples of the normal daily range (ADR)."""
    if c["ENTRY_MODE"] in ("momentum", "both") and sg * disp >= c["MIN_DISP"] and (c["MAX_DISP"] is None or sg * disp <= c["MAX_DISP"]):
        return "momentum"
    if c["ENTRY_MODE"] in ("pullback", "both") and sg * disp > 0 and (peak or 0) >= c["PB_IMPULSE"]:
        for lvl in (vwap, orh if sg > 0 else orl):
            if lvl and 0 <= sg * (ltp - lvl) / ltp * 100 <= c["PB_ZONE_PCT"]:
                return "pullback"
    return None


def decide(sg, entry, stop, target, seq, be_r=None):
    """("stop" | "breakeven" | "target", price) for the first level reached over seq [(high, low)] in time order, else
    None. Stop first when one bar holds both. be_r: the stop moves to the entry once a bar reaches +be_r x the risk
    (from the next bar on); a later return there is "breakeven"."""
    risk, moved = abs(entry - stop), False
    for h, lo in seq:
        if (lo <= stop) if sg > 0 else (h >= stop):
            return ("breakeven" if moved else "stop"), stop
        if target is not None and ((h >= target) if sg > 0 else (lo <= target)):
            return "target", target
        if be_r and not moved and sg * ((h if sg > 0 else lo) - entry) >= be_r * risk:
            stop, moved = entry, True
    return None


def rank_key(p, c=C):
    if c["RANKER"] == "top5":
        # shortcut: fixed weights in mixed units (RS in %, RVOL capped at 3x, room in ADR); refit if the ablation says so
        rv = p.get("rvol", ((p.get("conf") or {}).get("metrics") or {}).get("rvol"))
        return (p.get("rs") or 0) + (min(rv, 3.0) - 1 if rv else 0) + max(0.0, 1 - abs(p.get("disp") or 0))
    return abs(p.get("disp") or 0) + (0.5 if p.get("beyond") else 0)


def rank_top_5(cands, taken_sectors=None, taken_n=0, c=C):
    """The candidates to alert now, best first, within the day's cap. cands: setups not alerted yet today, each with
    "sector" (and "rs", "rvol", "disp" for the top5 ranker); taken_sectors {sector: alerts today}; taken_n alerts today."""
    cap, per, secs, out = c["MAX_DAILY_ALERTS"], c["ALERTS_PER_SECTOR"], dict(taken_sectors or {}), []
    for p in sorted(cands, key=lambda p: -rank_key(p, c)):
        if cap is not None and taken_n + len(out) >= cap:
            break
        if per is not None and secs.get(p["sector"], 0) >= per:
            continue
        secs[p["sector"]] = secs.get(p["sector"], 0) + 1
        out.append(p)
    return out


def _pick(r, side, sector_pct, nifty_fo=0.0, c=C):
    """One stock's setup on one side, or None. r is a feed.snapshot() stock row."""
    bars, ltp, disp, fo = r.get("bars") or [], r.get("ltp"), r.get("disp") or 0, r.get("from_open") or 0
    struct = ((r.get("read") or {}).get("struct") or {})
    sgn = 1 if side == "long" else -1
    if len(bars) < 3 or not ltp or struct.get("dir") != ("bull" if side == "long" else "bear"):
        return None
    if sgn * sector_pct.get(r["sector"], 0) <= 0:
        return None
    adr, opn = (fo / disp if disp else None), ltp / (1 + fo / 100)
    best = max(b[1] for b in bars) if sgn > 0 else min(b[2] for b in bars)
    peak = sgn * (best / opn - 1) * 100 / adr if adr else None
    kind = entry_kind(sgn, disp, peak, ltp, max(b[1] for b in bars[:3]), min(b[2] for b in bars[:3]), r.get("vwap"), c)
    if not kind:
        return None
    swing = bars[-SWING_BARS:]
    stop = min(b[2] for b in swing) if side == "long" else max(b[1] for b in swing)
    risk = sgn * (ltp - stop)
    if not c["MIN_STOP_PCT"] <= risk / ltp * 100 <= c["MAX_STOP_PCT"]:
        return None
    beyond = bool((r.get("pdh") and ltp > r["pdh"]) if side == "long" else (r.get("pdl") and ltp < r["pdl"]))
    why = [f"{abs(disp):.1f}x normal range from open" + (" (pullback)" if kind == "pullback" else ""),
           f"{struct.get('type')} {struct.get('dir')} {struct.get('time') or ''}".strip(),
           f"sector {sector_pct[r['sector']]:+.2f}%"] + (["above yesterday's high" if side == "long" else "below yesterday's low"] if beyond else [])
    p = {"sym": r["sym"], "name": r.get("name"), "sector": r["sector"], "ltp": ltp, "pct": r.get("pct"), "from_open": r.get("from_open"),
         "disp": disp, "kind": kind, "beyond": beyond, "rs": round(sgn * (fo - nifty_fo), 2), "entry": ltp, "stop": round(stop, 2),
         "target": round(ltp + sgn * c["TARGET_R"] * risk, 2), "risk_pct": round(risk / ltp * 100, 2), "why": why}
    p["score"] = round(rank_key(p, c), 2)
    return p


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
    if snap.get("market") == "open" and minute < C["MIN_ENTRY_MIN"]:
        out["note"] = f"The list forms after {hm(C['MIN_ENTRY_MIN'])} IST."
        return out
    if snap.get("market") == "open" and minute >= C["MAX_ENTRY_MIN"]:
        out["note"] = (f"After {hm(C["MAX_ENTRY_MIN"])} IST: no new entries ({PROFILE} rules). "
                       "Manage trades taken earlier with their stop and target; Zerodha squares off MIS from 15:12 / 15:25.")
        return out
    fo = nifty.get("from_open") or 0
    nifty_dir = None if abs(fo) < max(C["MIN_NIFTY_MOVE"], 1e-9) else "long" if fo > 0 else "short"
    rows = {r["sym"]: r for r in snap.get("stocks", [])}
    for side in ("long", "short"):
        if side != nifty_dir:                 # only the side NIFTY is moving today
            continue
        picks = list(filter(None, (_pick(r, side, sector_pct, fo) for r in rows.values())))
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
    if w.get("market") == "open" and 15 <= minute < C["MAX_ENTRY_MIN"]:
        have = {(t["sym"], t["side"]) for t in trades}
        for p in w["long"] + w["short"]:                     # strongest first
            if len(trades) < MAX_TRADES and (p["sym"], p["side"]) not in have:
                trades.append({k: p[k] for k in ("sym", "name", "sector", "side", "entry", "stop", "target", "risk_pct")}
                              | {"bar": minute // 5, "time": f"{(555 + minute) // 60:02d}:{(555 + minute) % 60:02d}"})
    out = []
    for t in trades:
        r, sg = rows.get(t["sym"]) or {}, (1 if t["side"] == "long" else -1)
        risk, status, px = abs(t["entry"] - t["stop"]), "open", r.get("ltp")
        after = [b for k, b in enumerate(r.get("bars") or []) if k > t["bar"]]
        upto = after[:max(0, EXIT_MIN // 5 - t["bar"] - 1)]
        hit = decide(sg, t["entry"], t["stop"], t["target"], [(b[1], b[2]) for b in upto], C["BREAKEVEN_R"])
        if hit:
            status, px = f"{hit[0]} hit", hit[1]
        elif len(after) > len(upto):                          # out at 15:15
            status, px = "closed 15:15", after[len(upto)][0]
        R = round(sg * (px - t["entry"]) / risk, 2) if px and risk else None
        out.append({**t, "status": status, "now": px, "R": R, "pnl100": round(sg * (px - t["entry"]) * 100) if px else None})
    return out


if __name__ == "__main__":
    from .intraday_config import PROFILES
    C.update(PROFILES["baseline"])                  # the rule tests below are for the baseline profile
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
    # --- the profile pieces (enhanced values, whatever profile is active) ---
    from .intraday_config import PROFILES
    E = PROFILES["enhanced"]
    # ADR-used band: 0.2-0.6x qualifies, an exhausted 1.2x move does not, unless it is a pullback to VWAP / OR high
    assert entry_kind(1, 0.4, 0.4, 100, None, None, None, E) == "momentum"
    assert entry_kind(1, 1.2, 1.3, 100, 101, 98, 103, E) is None                     # 1.2x and far from VWAP / ORH
    assert entry_kind(1, 1.2, 1.3, 100, 99.9, 98, None, E) == "pullback"             # 0.1% above the opening-range high
    assert entry_kind(-1, -0.9, 0.9, 100, 102, 100.2, None, E) == "pullback"         # short: 0.2% below the OR low
    assert entry_kind(1, 0.1, 0.1, 100, 99.9, 98, None, E) is None                   # no impulse yet
    assert entry_kind(1, 1.2, 1.3, 100, None, None, None, PROFILES["baseline"]) == "momentum"
    # MIN_STOP_PCT guard: a 0.6% stop passes baseline (0.5%) and is refused by enhanced (0.75%)
    r6 = {**row("S", "IT", 0.4, "bull", [[100, 100.2, 99.4, 100], [100, 100.1, 99.5, 100], [100, 100.1, 99.6, 100]], 100.0), "from_open": 0.4}
    assert _pick(r6, "long", {"IT": 1.0}, 0.1, {**E, "MIN_STOP_PCT": 0.5})["risk_pct"] == 0.6
    assert _pick(r6, "long", {"IT": 1.0}, 0.1, E) is None
    # Top-5 cap: 5 a day, 1 per sector, best rank first; alerts already sent today use up slots and sectors
    cs = [{"sym": f"S{i}", "sector": sec, "rs": rs, "rvol": 1.0, "disp": 0.5}
          for i, (sec, rs) in enumerate([("IT", 3), ("IT", 2.5), ("BANK", 2), ("AUTO", 1.5), ("METAL", 1), ("PHARMA", .5), ("FMCG", .2)])]
    assert [x["sym"] for x in rank_top_5(cs, c=E)] == ["S0", "S2", "S3", "S4", "S5"]              # S1: second IT
    assert [x["sym"] for x in rank_top_5(cs, {"IT": 1, "BANK": 1}, 3, E)] == ["S3", "S4"]         # 3 sent, 2 slots
    assert rank_top_5(cs, {}, 5, E) == [] and len(rank_top_5(cs, c=PROFILES["baseline"])) == 7   # baseline: no cap
    assert rank_key({"rs": 1.0, "rvol": 2.0, "disp": 0.4}, E) == 1.0 + 1.0 + 0.6
    # breakeven trail: +1R reached, then back to the entry
    assert decide(1, 100, 99, 102, [(101.2, 99.8), (100.5, 99.9)], 1.0) == ("breakeven", 100)
    assert decide(1, 100, 99, 102, [(101.2, 99.8), (100.5, 99.9)], None) is None
    assert decide(-1, 100, 101, 98, [(100.2, 98.9), (100.1, 99.5)], 1.0) == ("breakeven", 100)
    assert decide(1, 100, 99, 102, [(102.5, 98.5)], 1.0) == ("stop", 99)                         # both in one bar: stop
    print("ok:", [(p["sym"], p["entry"], p["stop"], p["target"]) for p in w["long"] + ws["short"]])
