"""Replay the intraday watchlist rules (sm/intraday.py) on the last ~60 sessions of Yahoo 5-minute bars, every F&O
stock, and record each pick with what was known when it appeared, then how it ended: stop or target first (both in
one bar counts as the stop), else out at 15:15. Writes data/intraday_signals.csv for research.
    python ipv4_run.py sm.intraday_backtest
    UPSTOX_ANALYTICS_TOKEN=... python ipv4_run.py sm.intraday_backtest --upstox 730
        the last 730 days of Upstox 5-minute bars instead (writes data/intraday_signals_upstox.csv; the bars are kept
        in data/hist/ so a rerun downloads nothing). Today's F&O list, so stocks that left F&O are missing.
Close to the live list, not identical: live bars come from 1-minute closes and the live list adds the rest-of-site
points to the ranking; here those signals, and more the site shows (volume, VWAP, opening range, sector trend and rank, 52-week levels),
are recorded as columns instead so they can be tested, with the R of other targets (R_1, R_1.5, R_3, R_none) and of a breakeven trail (R_be).
    ... --profile loose,baseline,enhanced    one CSV per profile (sm/intraday_config.py), loose by default."""
import sys
import urllib.parse
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import feed as F
from . import market as M
from . import structure as S
from . import upstox as U
from .intraday import PER_SECTOR, PER_SIDE, SWING_BARS, decide, entry_kind, rank_key, rank_top_5
from .intraday_config import PROFILES

# --profile loose,baseline,enhanced: one replay per profile from the same bars (sm/intraday_config.py). "loose" records
# a wide net for single-factor tests (sm/intraday_ablation.py); the others follow their rules exactly, Top-5 cap included.
PROFILE_NAMES = (sys.argv[sys.argv.index("--profile") + 1] if "--profile" in sys.argv else "loose").split(",")
LAST_BAR = 68                           # no entries from the 15:00 bar on, whatever the profile says


def five(y):
    d = M.get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(y)}?interval=5m&range=60d")["chart"]["result"][0]
    q = d["indicators"]["quote"][0]
    idx = pd.to_datetime(d["timestamp"], unit="s", utc=True).tz_convert(M.IST)
    return pd.DataFrame({k: q[k] for k in ("open", "high", "low", "close", "volume")}, index=idx).dropna(subset=["close"])


def daily(y):
    return F.daily_bars(y, "1y")


UPSTOX_DAYS = int(sys.argv[sys.argv.index("--upstox") + 1]) if "--upstox" in sys.argv else None


def upstox_bars(y, unit, interval, back):
    """Upstox candles for a Yahoo-style symbol, kept in data/hist/ (a rerun reads the file)."""
    f = M.DATA / "hist" / f"{y}_{unit}{interval}_{UPSTOX_DAYS}.pkl"
    if f.exists():
        return pd.read_pickle(f)
    end = M.now_ist().date()
    df = U.history(U.keys()[y], unit, interval, end - timedelta(days=back), end)
    f.parent.mkdir(exist_ok=True)
    df.to_pickle(f)
    return df


if UPSTOX_DAYS:
    five = lambda y: upstox_bars(y, "minutes", 5, UPSTOX_DAYS)                  # noqa: E731
    daily = lambda y: upstox_bars(y, "days", 1, UPSTOX_DAYS + 420)              # noqa: E731  200-day average from day one


def struct_dirs(db):
    """For each bar, the direction of the latest structure break so far (+1 / -1 / 0); causal: swings count from
    the bar they are confirmed."""
    ev, _ = S.structure_events(db, S.label_swings(S.swings(db, 2)))
    out, k, cur = [], 0, 0
    for t in db.index:
        while k < len(ev) and ev["time"].iloc[k] <= t:
            cur = 1 if ev["dir"].iloc[k] == "bull" else -1
            k += 1
        out.append(cur)
    return np.array(out)


def days_of(sym, y):
    """{date: per-bar frame with the rule inputs} for one symbol."""
    try:
        f, d = five(y), daily(y)
    except Exception as e:
        print(f"{sym}: no data ({str(e)[:150]})", flush=True)
        return sym, {}
    d.index = [t.tz_convert(M.IST).date() for t in d.index]
    out, cumv = {}, []                 # cumv: earlier sessions' running volume, for relative volume
    for day, db in f.groupby(f.index.date):
        past = d[d.index < day]
        if len(db) < 70 or len(past) < 60:
            continue
        db = db.copy()
        opn, prev = float(db["open"].iloc[0]), float(past["close"].iloc[-1])
        rng = float(((past["high"] - past["low"]) / past["close"] * 100).iloc[-20:].mean())
        db["fo"] = (db["close"] / opn - 1) * 100
        db["pct"] = (db["close"] / prev - 1) * 100
        db["disp"] = db["fo"] / rng
        db["dir"] = struct_dirs(db)
        v = db["volume"].fillna(0).values
        cv = np.cumsum(v)
        ref = [c for c in cumv[-10:] if len(c) == len(cv)]
        db["rvol"] = cv / np.mean(ref, axis=0) if len(ref) >= 5 else np.nan
        cumv.append(cv)
        tp = (db["high"] + db["low"] + db["close"]) / 3
        db["vwap"] = np.where(cv > 0, np.cumsum(tp.values * v) / np.where(cv > 0, cv, 1), db["close"])
        db["hi_sofar"], db["lo_sofar"] = db["high"].cummax(), db["low"].cummin()
        db.attrs = {"pdh": float(past["high"].iloc[-1]), "pdl": float(past["low"].iloc[-1]), "prev": prev,
                    "gap": (opn / prev - 1) * 100, "dma50": float(past["close"].iloc[-50:].mean()),
                    "dma200": float(past["close"].iloc[-200:].mean()), "m1": float(past["close"].iloc[-1] / past["close"].iloc[-22] - 1) * 100,
                    "w1": float(past["close"].iloc[-1] / past["close"].iloc[-6] - 1) * 100,
                    "d1": float(past["close"].iloc[-1] / past["close"].iloc[-2] - 1) * 100,
                    "hi52": float(past["high"].iloc[-250:].max()), "lo52": float(past["low"].iloc[-250:].min()),
                    "orh": float(db["high"].iloc[:3].max()), "orl": float(db["low"].iloc[:3].min()), "opn": opn, "rng": rng}
        out[day] = db.reset_index(names="t")
    return sym, out


def trade(db, i, side, stop, target, be_r=None):
    """(how, exit price) from the bar after i: stop / breakeven / target (intraday.decide), else out at 15:15."""
    sg, entry = (1 if side == "long" else -1), float(db["close"].iloc[i])
    end = next((j for j in range(i + 1, len(db)) if db["t"].iloc[j].hour * 60 + db["t"].iloc[j].minute >= 15 * 60 + 15), None)
    seq = list(zip(db["high"].iloc[i + 1:end].astype(float), db["low"].iloc[i + 1:end].astype(float)))
    hit = decide(sg, entry, stop, target, seq, be_r)
    if hit:
        return hit
    return ("15:15", float(db["close"].iloc[end - 1])) if end else ("close", float(db["close"].iloc[-1]))


def other_exits(db, i, side, stop):
    """R for other exits: 1, 1.5, 3 x the risk, no target (stop or 15:15), and 2R with the stop to entry at +1R."""
    sg, entry = (1 if side == "long" else -1), float(db["close"].iloc[i])
    risk = abs(entry - stop)
    out = {}
    for k in (1, 1.5, 3, None):
        _, px = trade(db, i, side, stop, None if k is None else entry + sg * k * risk)
        out[f"R_{k or 'none'}"] = round(sg * (px - entry) / risk, 3)
    _, px = trade(db, i, side, stop, entry + sg * 2 * risk, 1.0)
    out["R_be"] = round(sg * (px - entry) / risk, 3)
    return out


def replay(name, data, nifty, sector):
    """Every pick the profile's rules make, with what was known then and how it ended."""
    c = PROFILES[name]
    first = max(c["STRUCT_BARS"] - 1, -(-c["MIN_ENTRY_MIN"] // 5))
    last = min(LAST_BAR, (c["MAX_ENTRY_MIN"] - 1) // 5)
    rows = []
    for day in sorted(nifty):
        nf = nifty[day]
        today = {s: v[day] for s, v in data.items() if day in v and len(v[day]) >= 70}
        taken, day_secs = set(), {}
        for i in range(first, last + 1):
            t = nf["t"].iloc[i]
            at = {s: db.iloc[i] for s, db in today.items() if i < len(db) and db["t"].iloc[i] == t}
            sec = pd.Series({s: r["pct"] for s, r in at.items()}).groupby(pd.Series(sector)).mean()
            sec_rank = sec.rank(ascending=False)
            sec_w1 = pd.Series({s: today[s].attrs["w1"] for s in at}).groupby(pd.Series(sector)).mean()
            nfo = float(nf["fo"].iloc[i])
            for side, sg in (("long", 1), ("short", -1)):
                if c.get("NIFTY_SIDE_ONLY", True) and (sg * nfo <= 0 or abs(nfo) < c["MIN_NIFTY_MOVE"]):
                    continue
                cands = []
                for s, r in at.items():
                    if r["dir"] != sg or sg * sec.get(sector[s], 0) <= 0:
                        continue
                    db, a = today[s], today[s].attrs
                    peak = sg * ((r["hi_sofar"] if sg > 0 else r["lo_sofar"]) / a["opn"] - 1) * 100 / a["rng"]
                    kind = entry_kind(sg, r["disp"], peak, float(r["close"]), a["orh"], a["orl"], float(r["vwap"]), c)
                    if not kind:
                        continue
                    sw = db.iloc[max(0, i - SWING_BARS + 1):i + 1]
                    stop = float(sw["low"].min()) if sg > 0 else float(sw["high"].max())
                    risk = sg * (r["close"] - stop) / r["close"] * 100
                    if not c["MIN_STOP_PCT"] <= risk <= c["MAX_STOP_PCT"]:
                        continue
                    beyond = bool(r["close"] > a["pdh"] if sg > 0 else r["close"] < a["pdl"])
                    p = {"sym": s, "sector": sector[s], "disp": float(r["disp"]), "beyond": beyond, "kind": kind,
                         "rs": sg * (float(r["fo"]) - nfo), "rvol": float(r["rvol"]) if r["rvol"] == r["rvol"] else None,
                         "stop": stop, "risk": risk, "peak": peak}
                    p["score"] = rank_key(p, c)
                    cands.append(p)
                if c["MAX_DAILY_ALERTS"] is not None:          # the Telegram cap: the day's best, 1 per sector
                    new = [p for p in cands if (p["sym"], side) not in taken]
                    chosen = rank_top_5(new, day_secs, len(taken), c)
                else:                                          # the watchlist: 5 a side, 2 a sector, each pick once
                    per, chosen = {}, []
                    for p in sorted(cands, key=lambda p: -p["score"]):
                        if per.get(p["sector"], 0) >= PER_SECTOR or len(chosen) >= PER_SIDE:
                            continue
                        per[p["sector"]] = per.get(p["sector"], 0) + 1
                        chosen.append(p)
                    chosen = [p for p in chosen if (p["sym"], side) not in taken]
                for n, p in enumerate(chosen, 1):
                    s = p["sym"]
                    taken.add((s, side))
                    day_secs[p["sector"]] = day_secs.get(p["sector"], 0) + 1
                    db, r, a = today[s], at[s], today[s].attrs
                    entry, stop = float(r["close"]), p["stop"]
                    target = entry + sg * c["TARGET_R"] * abs(entry - stop)
                    how, exit_px = trade(db, i, side, stop, target, c["BREAKEVEN_R"])
                    R = sg * (exit_px - entry) / abs(entry - stop)
                    na = nf.attrs
                    rows.append({"day": day, "time": t.strftime("%H:%M"), "sym": s, "sector": sector[s], "side": side,
                                 "entry": entry, "stop": stop, "target": round(target, 2), "how": how, "exit": round(exit_px, 2),
                                 "R": round(R, 3), "pnl100": round(sg * (exit_px - entry) * 100, 2), "kind": p["kind"],
                                 "score": round(p["score"], 2), "rank": n, "alert_no": len(taken), "disp": round(r["disp"], 2),
                                 "peak": round(p["peak"], 2), "risk_pct": round(p["risk"], 2), "beyond": p["beyond"],
                                 "pct": round(r["pct"], 2), "fo": round(r["fo"], 2), "gap": round(a["gap"], 2),
                                 "sector_pct": round(sec.get(sector[s], 0), 2), "with_dma50": sg * (entry - a["dma50"]) > 0,
                                 "with_m1": sg * a["m1"] > 0, "nifty_fo": round(nfo, 2), "nifty_dir": int(nf["dir"].iloc[i]),
                                 "nifty_200": nf["close"].iloc[i] > na["dma200"],
                                 "rvol": round(p["rvol"], 2) if p["rvol"] is not None else None,
                                 "with_vwap": sg * (entry - r["vwap"]) > 0, "orb": entry > a["orh"] if sg > 0 else entry < a["orl"],
                                 "rs": round(p["rs"], 2), "rank_top5": round(rank_key(p, PROFILES["enhanced"]), 2),
                                 "sec_rank": int(sec_rank[sector[s]]) if sg > 0 else int(len(sec) + 1 - sec_rank[sector[s]]),
                                 "with_sec_w1": sg * sec_w1.get(sector[s], 0) > 0, "with_w1": sg * a["w1"] > 0, "with_d1": sg * a["d1"] > 0,
                                 "near52": entry >= 0.95 * a["hi52"] if sg > 0 else entry <= 1.05 * a["lo52"],
                                 "day_pos": round(((entry - r["lo_sofar"]) if sg > 0 else (r["hi_sofar"] - entry)) / max(r["hi_sofar"] - r["lo_sofar"], 1e-9), 2),
                                 "nifty_abs": round(abs(nfo), 2), **other_exits(db, i, side, stop)})
        print(name, day, len(rows), flush=True)
    return pd.DataFrame(rows)


def main():
    meta, ind = F.fno_list(), F.industries()
    sector = {s: F.sector_of(s, ind.get(s, "")) for s in meta}
    if UPSTOX_DAYS:
        meta = {s: v for s, v in meta.items() if s + ".NS" in U.keys()}
    with ThreadPoolExecutor(6) as ex:
        data = dict(ex.map(lambda s: days_of(s, s + ".NS"), sorted(meta)))
    _, nifty = days_of("NIFTY", "^NSEI")
    print(f"{sum(bool(v) for v in data.values())} stocks, {len(nifty)} sessions", flush=True)
    for name in PROFILE_NAMES:
        out = replay(name, data, nifty, sector)
        path = M.DATA / f"intraday_signals{'_upstox' if UPSTOX_DAYS else ''}_{name}.csv"
        out.to_csv(path, index=False)
        print(f"{name}: {len(out)} picks -> {path}", flush=True)


if __name__ == "__main__":
    main()
