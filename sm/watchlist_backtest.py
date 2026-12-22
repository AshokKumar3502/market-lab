"""Replay the evening watchlist (hosting/tomorrow.py, the same points and ranking code) on every session of the last
two years and measure the next session: NSE's F&O and delivery files of each day, Yahoo daily bars up to that day, then
Yahoo 60-minute bars of the next session (open -> 15:15 and 10:15 -> 15:15, before the closing auction).
    python -m sm.watchlist_backtest [--days N]     # writes data/watchlist_signals.csv: every stock with a lean, every day
    python -m sm.watchlist_backtest --check        # self-check, no network
All moves are % in the direction of the lean. "vs all" subtracts the average F&O stock over the same hours, so a
falling market does not count as skill. Research, not advice."""
import sys
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import timedelta

import numpy as np
import pandas as pd

from hosting import tomorrow as W
from . import feed as F
from . import intraday_scorer as SC
from . import market as M

COST = 0.0825                 # % of the position, one Zerodha MIS round trip on Rs 1 lakh; no slippage
FACTORS = ["buildup (OI", "NR7", "inside day", "closed near", "52-week", "delivery"]


def hourly(y):
    url, now = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(y)}?interval=60m&", int(time.time())
    try:
        d = M.get_json(url + "range=730d", 60)
    except Exception:                       # Yahoo answers 422 to that range for a stock listed after its start
        d = M.get_json(url + f"period1={now - 729 * 86400}&period2={now}", 60)
    d = d["chart"]["result"][0]
    q = d["indicators"]["quote"][0]
    return pd.DataFrame({k: q[k] for k in ("open", "high", "low", "close")},
                        index=pd.to_datetime(d["timestamp"], unit="s", utc=True).tz_convert(M.IST)).dropna()


def windows(h):
    """{date: moves of that session} from 60-minute bars; sessions without the 09:15, 10:15 and 14:15 bars are left out."""
    out = {}
    for day, b in h.groupby(h.index.date):
        b = b[b.index.strftime("%H:%M") < "15:15"]
        at = {t.strftime("%H:%M"): i for i, t in enumerate(b.index)}
        if not {"09:15", "10:15", "14:15"} <= set(at):
            continue
        o, end = b["open"].iloc[at["09:15"]], b["close"].iloc[at["14:15"]]
        out[day] = {"open": o, "oc": (end / o - 1) * 100, "late": (end / b["open"].iloc[at["10:15"]] - 1) * 100,
                    "hi": (b["high"].max() / o - 1) * 100, "lo": (b["low"].min() / o - 1) * 100}
    return out


def day_files(d):
    """(date, F&O rows, delivery %) from NSE's two files, or the reason they are missing."""
    err = ""
    for _ in range(3):
        try:
            fo = SC.parse_fo(M.get(SC.FO_URL % f"{d:%Y%m%d}", 60), str(d))
            return d, fo, W.parse_deliv(M.get(W.DELIV_URL % f"{d:%d%m%Y}", 60).decode())
        except Exception as e:
            err = str(e)[:120]
    return d, None, err


def stock(s):
    try:
        b = F.daily_bars(s + ".NS", "5y")
        b.index = [t.tz_convert(M.IST).date() for t in b.index]
        return s, b[~b.index.duplicated(keep="last")], windows(hourly(s + ".NS"))
    except Exception as e:
        print(f"{s}: no data ({str(e)[:80]})", flush=True)
        return s, None, {}


def replay(files, daily, moves, nifty, sector):
    """One row per stock with a lean per day: its points, whether it was listed, and the next session's moves."""
    days, rows = sorted(nifty), []
    for d, nxt in zip(days, days[1:]):
        if d not in files:
            continue
        fo, deliv = files[d]
        bars = {}
        for s in fo:
            b = daily.get(s)
            if b is not None:
                b = b.iloc[:b.index.searchsorted(d, side="right")]
                if len(b) and b.index[-1] == d:                     # as live: the day's own bar must be in
                    bars[s] = b
        listed = [x["sym"] for x in W.rank_tomorrow(fo, deliv, bars, sector)]
        allm = [moves[s][nxt] for s in fo if nxt in moves.get(s, {})]
        if len(allm) < 50:
            continue
        mean = {k: np.mean([m[k] for m in allm]) for k in ("oc", "late")}
        for s in bars:
            r, m = W.points(fo[s], deliv.get(s), bars[s]), moves.get(s, {}).get(nxt)
            if not r or not m:
                continue
            sg, why = (1 if r[0] == "long" else -1), " · ".join(r[2])
            rows.append({"day": d, "next": nxt, "sym": s, "sector": sector.get(s, "OTHER"), "side": r[0], "points": r[1],
                         "rank": listed.index(s) + 1 if s in listed else 0, "oi_chg": fo[s]["oi_chg"], "why": why,
                         "gap": sg * (m["open"] / float(bars[s]["close"].iloc[-1]) - 1) * 100,
                         "oc": sg * m["oc"], "late": sg * m["late"], "oc_x": sg * (m["oc"] - mean["oc"]), "late_x": sg * (m["late"] - mean["late"]),
                         "best": m["hi"] if sg > 0 else -m["lo"], "worst": m["lo"] if sg > 0 else -m["hi"],
                         "nifty_oc": nifty[nxt]["oc"]})
    return pd.DataFrame(rows)


def line(d):
    """Averages per pick; t is on daily averages, since picks of one day move together."""
    if d.empty:
        return {"picks": 0}
    by = d.groupby("next")[["oc", "oc_x"]].mean()
    t = lambda x: x.mean() / x.std() * len(x) ** 0.5 if len(x) > 2 else np.nan
    h = sorted(d["next"].unique())
    mid = h[len(h) // 2]
    q = by["oc_x"].groupby(pd.PeriodIndex(pd.to_datetime(by.index), freq="Q")).mean()
    return {"picks": len(d), "days": len(by), "gap": d["gap"].mean(), "open-15:15": d["oc"].mean(), "net": d["oc"].mean() - COST,
            "right%": (d["oc"] > 0).mean() * 100, "t": t(by["oc"]), "vs all": d["oc_x"].mean(), "t vs all": t(by["oc_x"]),
            "10:15-15:15": d["late"].mean(), "late vs all": d["late_x"].mean(), "half1 x": d[d["next"] < mid]["oc_x"].mean(),
            "half2 x": d[d["next"] >= mid]["oc_x"].mean(), "q_pos": f"{(q > 0).sum()}/{len(q)}"}


def report(d):
    L = d[d["rank"] > 0]
    cuts = {"THE LIST": L, "list: long": L[L["side"] == "long"], "list: short": L[L["side"] == "short"], "list: top 3": L[L["rank"] <= 3],
            "all with a lean": d, "not listed": d[d["rank"] == 0]}
    cuts.update({f"{p} points": d[d["points"] == p] for p in sorted(d["points"].unique())})
    for f in FACTORS:
        has = d["why"].str.contains(f, regex=False)
        cuts[f"with: {f.strip('( OI')}"], cuts[f"  without"+" " * len(cuts)] = d[has], d[~has]
    pd.set_option("display.width", 250, "display.max_columns", 30)
    print(pd.DataFrame({k: line(v) for k, v in cuts.items()}).T.to_string(float_format=lambda v: f"{v:.3f}"))
    print(f"\n% in the lean's direction; net = after {COST}% charges; vs all = minus the average F&O stock; an edge needs t vs all above 2 and both halves positive")


def main():
    n = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 730
    nifty = windows(hourly("^NSEI"))
    first = M.now_ist().date() - timedelta(days=n)
    nifty = {d: v for d, v in nifty.items() if d >= first}
    with ProcessPoolExecutor(4) as ex:
        got = list(ex.map(day_files, sorted(nifty)))
    files = {d: (fo, dl) for d, fo, dl in got if fo}
    print(f"{len(nifty)} sessions, NSE files for {len(files)}; missing: {[(str(d), e) for d, fo, e in got if not fo][:8]}", flush=True)
    syms = sorted({s for fo, _ in files.values() for s in fo})
    with ThreadPoolExecutor(6) as ex:
        st = list(ex.map(stock, syms))
    daily, moves = {s: b for s, b, _ in st if b is not None}, {s: m for s, _, m in st}
    ind = F.industries()
    d = replay(files, daily, moves, nifty, {s: F.sector_of(s, ind.get(s, "")) for s in syms})
    print(f"{len(syms)} stocks were in F&O at some point, {len(daily)} with prices", flush=True)
    d.to_csv(M.DATA / "watchlist_signals.csv", index=False)
    report(d)


def check():
    ix = pd.DatetimeIndex([f"2026-12-22 {h}:15" for h in ("09", "10", "11", "12", "13", "14", "15")], tz=M.IST)
    h = pd.DataFrame({"open": [100, 99, 99, 98, 98, 97, 96.0], "high": 101.0, "low": 95.0, "close": [99, 99, 98, 98, 97, 96, 80.0]}, index=ix)
    w = windows(h)[ix[0].date()]
    assert round(w["oc"], 6) == -4.0 and round(w["late"], 4) == round((96 / 99 - 1) * 100, 4), w        # the 15:15 bar (auction) is not used
    assert windows(h.drop(ix[5])) == {}
    days = [x.date() for x in pd.bdate_range("2026-01-01", periods=70)]
    b = pd.DataFrame({"open": 100.0, "high": 104.0, "low": 96.0, "close": 100.0}, index=days)
    b.iloc[-2] = [100, 104, 96, 96.5]                       # listed after day -2; the crash on day -1 must not be seen that evening
    b.iloc[-1] = [96, 96, 50, 50]
    fo = {f"S{i}": {"buildup": "short buildup" if i == 0 else None, "oi_chg": 9.0} for i in range(60)}
    mv = {s: {days[-1]: {"open": 96.5, "oc": -3.0 if s == "S0" else 0.0, "late": 0.0, "hi": 1.0, "lo": -4.0}} for s in fo}
    nf = {days[-2]: {"oc": 0}, days[-1]: {"oc": 0}}
    r = replay({days[-2]: (fo, {}), days[-1]: (fo, {})}, {s: b for s in fo}, mv, nf, {})
    assert len(r) == 1 and r.iloc[0]["rank"] == 1 and r.iloc[0]["points"] == 4 and r.iloc[0]["gap"] == 0, r     # future bar would change the points and gap
    assert r.iloc[0]["oc"] == 3.0 and round(r.iloc[0]["oc_x"], 3) == 2.95 and r.iloc[0]["best"] == 4 and r.iloc[0]["worst"] == -1, r
    print("ok: windows stop before the auction, no look-ahead, short side, market-relative move")


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
