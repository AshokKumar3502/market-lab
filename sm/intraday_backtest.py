"""Replay the intraday watchlist rules (sm/intraday.py) on the last ~60 sessions of Yahoo 5-minute bars, every F&O
stock, and record each pick with what was known when it appeared, then how it ended: stop or target first (both in
one bar counts as the stop), else out at 15:15. Writes data/intraday_bt.csv for research.
    python ipv4_run.py sm.intraday_backtest
Close to the live list, not identical: live bars come from 1-minute closes and the live list adds the rest-of-site
points to the ranking; here those signals are recorded as columns instead (dma50, m1, nifty_*) so they can be tested."""
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from . import feed as F
from . import market as M
from . import structure as S
from .intraday import MAX_RISK_PCT, PER_SECTOR, PER_SIDE, SWING_BARS

MIN_DISP, MIN_RISK_PCT = 0.5, 0.3       # the looser rules from before the replay, so the filters can be re-tested

FIRST_BAR, LAST_ENTRY = 29, 68          # structure needs 30 bars (smc.read); no entries from the 15:00 bar on


def five(y):
    d = M.get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(y)}?interval=5m&range=60d")["chart"]["result"][0]
    q = d["indicators"]["quote"][0]
    idx = pd.to_datetime(d["timestamp"], unit="s", utc=True).tz_convert(M.IST)
    return pd.DataFrame({k: q[k] for k in ("open", "high", "low", "close")}, index=idx).dropna()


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
        f, d = five(y), F.daily_bars(y, "1y")
    except Exception:
        return sym, {}
    d.index = [t.tz_convert(M.IST).date() for t in d.index]
    out = {}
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
        db.attrs = {"pdh": float(past["high"].iloc[-1]), "pdl": float(past["low"].iloc[-1]), "prev": prev,
                    "gap": (opn / prev - 1) * 100, "dma50": float(past["close"].iloc[-50:].mean()),
                    "dma200": float(past["close"].iloc[-200:].mean()), "m1": float(past["close"].iloc[-1] / past["close"].iloc[-22] - 1) * 100}
        out[day] = db.reset_index(names="t")
    return sym, out


def trade(db, i, side, stop, target):
    sg, entry = (1 if side == "long" else -1), float(db["close"].iloc[i])
    for j in range(i + 1, len(db)):
        t = db["t"].iloc[j]
        if t.hour * 60 + t.minute >= 15 * 60 + 15:
            return "15:15", float(db["close"].iloc[j - 1])
        hi, lo = float(db["high"].iloc[j]), float(db["low"].iloc[j])
        if (lo <= stop) if sg > 0 else (hi >= stop):
            return "stop", stop
        if (hi >= target) if sg > 0 else (lo <= target):
            return "target", target
    return "close", float(db["close"].iloc[-1])


def main():
    meta, ind = F.fno_list(), F.industries()
    sector = {s: F.sector_of(s, ind.get(s, "")) for s in meta}
    with ThreadPoolExecutor(6) as ex:
        data = dict(ex.map(lambda s: days_of(s, s + ".NS"), sorted(meta)))
    _, nifty = days_of("NIFTY", "^NSEI")
    print(f"{sum(bool(v) for v in data.values())} stocks, {len(nifty)} sessions", flush=True)
    rows = []
    for day in sorted(nifty):
        nf = nifty[day]
        today = {s: v[day] for s, v in data.items() if day in v and len(v[day]) >= 70}
        taken = set()
        for i in range(FIRST_BAR, LAST_ENTRY + 1):
            t = nf["t"].iloc[i]
            at = {s: db.iloc[i] for s, db in today.items() if i < len(db) and db["t"].iloc[i] == t}
            sec = pd.Series({s: r["pct"] for s, r in at.items()}).groupby(pd.Series(sector)).mean()
            for side, sg in (("long", 1), ("short", -1)):
                cands = []
                for s, r in at.items():
                    if sg * r["disp"] < MIN_DISP or r["dir"] != sg or sg * sec.get(sector[s], 0) <= 0:
                        continue
                    db = today[s]
                    sw = db.iloc[max(0, i - SWING_BARS + 1):i + 1]
                    stop = float(sw["low"].min()) if sg > 0 else float(sw["high"].max())
                    risk = sg * (r["close"] - stop) / r["close"] * 100
                    if not MIN_RISK_PCT <= risk <= MAX_RISK_PCT:
                        continue
                    a = db.attrs
                    beyond = r["close"] > a["pdh"] if sg > 0 else r["close"] < a["pdl"]
                    cands.append((abs(r["disp"]) + 0.5 * beyond, s, stop, risk, beyond))
                per, n = {}, 0
                for score, s, stop, risk, beyond in sorted(cands, reverse=True):
                    if per.get(sector[s], 0) >= PER_SECTOR or n >= PER_SIDE:
                        continue
                    per[sector[s]] = per.get(sector[s], 0) + 1
                    n += 1
                    if (s, side) in taken:
                        continue
                    taken.add((s, side))
                    db, r, a = today[s], at[s], today[s].attrs
                    entry = float(r["close"])
                    target = entry + sg * 2 * abs(entry - stop)
                    how, exit_px = trade(db, i, side, stop, target)
                    R = sg * (exit_px - entry) / abs(entry - stop)
                    na = nf.attrs
                    rows.append({"day": day, "time": t.strftime("%H:%M"), "sym": s, "sector": sector[s], "side": side,
                                 "entry": entry, "stop": stop, "target": round(target, 2), "how": how, "exit": round(exit_px, 2),
                                 "R": round(R, 3), "pnl100": round(sg * (exit_px - entry) * 100, 2),
                                 "score": round(score, 2), "rank": n, "disp": round(r["disp"], 2), "risk_pct": round(risk, 2),
                                 "beyond": beyond, "pct": round(r["pct"], 2), "fo": round(r["fo"], 2), "gap": round(a["gap"], 2),
                                 "sector_pct": round(sec.get(sector[s], 0), 2), "with_dma50": sg * (entry - a["dma50"]) > 0,
                                 "with_m1": sg * a["m1"] > 0, "nifty_fo": round(nf["fo"].iloc[i], 2), "nifty_dir": int(nf["dir"].iloc[i]),
                                 "nifty_200": nf["close"].iloc[i] > na["dma200"]})
        print(day, len(rows), flush=True)
    out = pd.DataFrame(rows)
    out.to_csv(M.DATA / "intraday_bt.csv", index=False)
    print(f"{len(out)} picks -> {M.DATA / 'intraday_bt.csv'}")


if __name__ == "__main__":
    main()
