"""The most traded NSE stocks as known on each past date, and their Upstox bars for the wider-universe test. Research only.
    python -u ipv4_run.py sm.liquidity_universe --upstox 730     # the list, then the bars into data/hist/ (resumes)
    python -m sm.liquidity_universe --check
For each session: the TOP EQ-series companies by average turnover over the previous 60 sessions (ETFs left out), with that
average, the last close and the 20-day average range, all from before the session. F&O stocks are marked, not dropped.
Limits: Upstox has no delisted stocks and lists renamed ones under the new name only; both are counted as missing."""
import io
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd

from hosting.tomorrow import DELIV_URL
from . import intraday_backtest as B
from . import market as M
from . import upstox as U

TOP, LOOKBACK = 500, 60
MIN_TURNOVER_CR, MIN_PRICE, ADR = 25, 100, (2, 6)       # Tier 2; price bands and ASM/GSM are applied in the test itself
RUN_MIN, STOP_AT = 320, (8, 30)                          # stop after 320 minutes, or from 08:30 IST: the live job needs Upstox


def bhav(d):
    """One session's EQ rows from NSE's delivery file, or None when there was no session."""
    for k in range(3):
        try:
            x = pd.read_csv(io.BytesIO(M.get(DELIV_URL % f"{d:%d%m%Y}", 60)), skipinitialspace=True)
            break
        except Exception as e:
            if "404" in str(e):
                return None
            if k == 2:
                raise
            time.sleep(3)
    x.columns = x.columns.str.strip()
    x = x[x["SERIES"].astype(str).str.strip() == "EQ"]
    n = lambda c: pd.to_numeric(x[c], errors="coerce").values
    return pd.DataFrame({"day": d, "sym": x["SYMBOL"].astype(str).str.strip().values, "turnover": n("TURNOVER_LACS") / 100, "close": n("CLOSE_PRICE"),
                         "adr": (n("HIGH_PRICE") - n("LOW_PRICE")) / n("CLOSE_PRICE") * 100})


def universe(rows, first, etfs=(), fo=()):
    """One row per session from `first` and stock in that session's TOP, using earlier sessions only."""
    rows = rows[~rows["sym"].isin(set(etfs))]
    wide = {c: rows.pivot_table(index="day", columns="sym", values=c).sort_index() for c in ("turnover", "close", "adr")}
    to = wide["turnover"].fillna(0).rolling(LOOKBACK).mean().shift(1)      # not traded in EQ that day = 0
    adr, close = wide["adr"].rolling(20, min_periods=15).mean().shift(1), wide["close"].ffill().shift(1)
    out = []
    for d in to.index[to.index >= first]:
        t = to.loc[d].dropna().nlargest(TOP)
        out.append(pd.DataFrame({"day": d, "sym": t.index, "rank": range(1, len(t) + 1), "turnover_cr": t.values.round(1),
                                 "close": close.loc[d, t.index].values, "adr": adr.loc[d, t.index].values.round(2)}))
    u = pd.concat(out, ignore_index=True)
    u["fo"] = u["sym"].isin(set(fo))
    u["tier2"] = ~u["fo"] & (u["turnover_cr"] >= MIN_TURNOVER_CR) & (u["close"] >= MIN_PRICE) & u["adr"].between(*ADR)
    return u


def main():
    t0, today = time.time(), M.now_ist().date()
    first = today - timedelta(days=B.UPSTOX_DAYS)
    ds = [d for k in range(B.UPSTOX_DAYS + 100) if (d := today - timedelta(days=k)).weekday() < 5]
    with ThreadPoolExecutor(6) as ex:
        rows = pd.concat([x for x in ex.map(bhav, ds) if x is not None])
    e = pd.read_csv(io.BytesIO(M.get("https://nsearchives.nseindia.com/content/equities/eq_etfseclist.csv", 60)), encoding="latin-1")
    etfs = e[next(c for c in e.columns if "SYMBOL" in c.upper())].astype(str).str.strip()
    u = universe(rows, first, etfs, M.fno_symbols())
    u.to_csv(M.DATA / "universe_top500.csv", index=False)
    x = u[~u["fo"]].groupby("sym").agg(days=("day", "size"), t2=("tier2", "sum")).sort_values(["t2", "days"], ascending=False)
    keys = U.keys()
    have = [s for s in x.index if s + ".NS" in keys]
    print(f"{rows.day.nunique()} sessions of NSE files, {len(etfs)} ETFs left out; {len(x)} stocks outside F&O were in the top {TOP} at some point, "
          f"{(x.t2 > 0).sum()} met the Tier 2 filters; {u[u.tier2].groupby('day').size().mean():.0f} Tier 2 stocks on an average day", flush=True)
    gone = x[~x.index.isin(have)]
    print(f"not on Upstox (delisted or renamed): {len(gone)}, {gone.days.sum() / x.days.sum() * 100:.1f}% of stock-days: {list(gone.index)[:40]}", flush=True)
    halt = lambda: time.time() - t0 > RUN_MIN * 60 or STOP_AT <= (M.now_ist().hour, M.now_ist().minute) < (15, 30)

    def bars(s):
        if halt():
            return "left"
        try:
            for unit, n, back in (("minutes", 5, B.UPSTOX_DAYS), ("days", 1, B.UPSTOX_DAYS + 420)):
                B.upstox_bars(s + ".NS", unit, n, back)
            return "ok"
        except Exception as ex_:
            print(f"{s}: {str(ex_)[:120]}", flush=True)
            return "failed"
    done = []
    with ThreadPoolExecutor(6) as ex:                    # Tier 2 stocks with the most days first
        for k, r in enumerate(ex.map(bars, have), 1):
            done.append(r)
            if k % 25 == 0 or k == len(have):
                print(f"{M.now_ist():%H:%M} IST: {k}/{len(have)} stocks, {done.count('ok')} ready", flush=True)
    n2 = int((x.loc[have].t2 > 0).sum())
    print(f"bars ready for {done.count('ok')} of {len(have)} stocks ({done[:n2].count('ok')} of the {n2} Tier 2 ones); failed {done.count('failed')}, "
          f"left for another run {done.count('left')}", flush=True)


def check():
    days = pd.bdate_range("2026-01-01", periods=70).date
    r = lambda s, to, px, frm=0: pd.DataFrame({"day": days[frm:], "sym": s, "turnover": to, "close": px, "adr": 3.0})
    late = r("LATE", 1.0, 500.0)
    late.loc[late.index[-1], "turnover"] = 1e6                       # huge turnover on the last day only: not known that morning
    u = universe(pd.concat([r("BIG", 900.0, 200.0), r("ETF", 999.0, 200.0), r("CHEAP", 50.0, 20.0), r("FO", 800.0, 300.0), late,
                            r("NEW", 700.0, 300.0, 30)]), days[60], ["ETF"], ["FO"])
    d = u[u.day == days[-1]].set_index("sym")
    assert list(d.index) == ["BIG", "FO", "NEW", "CHEAP", "LATE"] and d.turnover_cr["LATE"] == 1.0, d
    assert d.turnover_cr["NEW"] == round(700 * 39 / 60, 1), d         # listed 39 sessions before: the missing ones count as 0
    assert list(d.index[d.tier2]) == ["BIG", "NEW"] and u.day.min() == days[60], d
    print("ok: earlier sessions only, ETFs out, F&O marked, Tier 2 filters")


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
