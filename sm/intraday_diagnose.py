"""Step 1 of the screener review: where the enhanced rules lose money. Research only, changes no live rule.
    python ipv4_run.py sm.intraday_diagnose --upstox 730      # needs the replay's bars (sm/intraday_backtest.py)
    python -m sm.intraday_diagnose --check
Every (bar, stock, side) that meets all 6 conditions, or all but one, goes in one table; each variant then picks from
it with the live ranker and caps. Outcomes come from the replay's own trade(). R = Rs lost at the stop.
Costs per trade in R: Zerodha MIS charges at the alerts' size, and slippage at 0.05% and 0.10% of the price a side."""
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

import numpy as np
import pandas as pd

from hosting.telegram import charges, size
from . import feed as F
from . import intraday_backtest as B
from . import intraday_scorer as SC
from . import market as M
from . import upstox as U
from .intraday import SWING_BARS, rank_top_5
from .intraday_config import PROFILES

E = PROFILES["enhanced"]
CONDS = ["time", "market", "sector", "move", "structure", "stop"]
MIN_STOP = 0.1            # with the stop condition removed: nearer stops cannot be sized or costed sensibly
N_RANDOM = 200


def day_table(day, nf, today, sector):
    """All candidates of one day failing at most one condition; "fail" is its index in CONDS, or -1 for none."""
    syms, T = list(today), min(len(nf), B.LAST_BAR + 1)
    A = {k: np.full((len(syms), T), np.nan) for k in ("close", "low", "high", "fo", "pct", "disp", "dir", "rvol", "vwap", "hi_sofar", "lo_sofar", "slo", "shi")}
    for k, s in enumerate(syms):
        db = today[s]
        n = min(len(db), T)
        ok = db["t"].iloc[:n].eq(nf["t"].iloc[:n]).values
        for c in ("close", "low", "high", "fo", "pct", "disp", "dir", "rvol", "vwap", "hi_sofar", "lo_sofar"):
            A[c][k, :n] = np.where(ok, db[c].values[:n].astype(float), np.nan)
        A["slo"][k, :n] = np.where(ok, db["low"].rolling(SWING_BARS, min_periods=1).min().values[:n], np.nan)
        A["shi"][k, :n] = np.where(ok, db["high"].rolling(SWING_BARS, min_periods=1).max().values[:n], np.nan)
    secs = np.array([sector[s] for s in syms])
    sec = pd.DataFrame(A["pct"]).groupby(secs).mean()
    secv, rank = sec.loc[secs].values, sec.rank(ascending=False).loc[secs].values
    at = {k: np.array([today[s].attrs[k] for s in syms])[:, None] for k in ("opn", "rng", "orh", "orl")}
    nfo, bar = nf["fo"].values[:T].astype(float), np.arange(T)
    px, rows = A["close"], []
    for side, sg in (("long", 1), ("short", -1)):
        stop = A["slo"] if sg > 0 else A["shi"]
        risk, disp = sg * (px - stop) / px * 100, sg * A["disp"]
        peak = sg * ((A["hi_sofar"] if sg > 0 else A["lo_sofar"]) / at["opn"] - 1) * 100 / at["rng"]
        near = lambda lvl: (sg * (px - lvl) / px * 100 >= 0) & (sg * (px - lvl) / px * 100 <= E["PB_ZONE_PCT"])
        flags = [np.broadcast_to((bar >= -(-E["MIN_ENTRY_MIN"] // 5)) & (bar <= (E["MAX_ENTRY_MIN"] - 1) // 5), px.shape),
                 np.broadcast_to(sg * nfo > 0, px.shape),
                 sg * secv > 0,
                 ((disp >= E["MIN_DISP"]) & (disp <= E["MAX_DISP"])) | ((disp > 0) & (peak >= E["PB_IMPULSE"]) & (near(A["vwap"]) | near(at["orh"] if sg > 0 else at["orl"]))),
                 (A["dir"] == sg) & (bar >= E["STRUCT_BARS"] - 1),
                 (risk >= E["MIN_STOP_PCT"]) & (risk <= E["MAX_STOP_PCT"])]
        bad = np.stack([~f for f in flags])
        n = bad.sum(0)
        ks, bs = np.nonzero((n <= 1) & np.isfinite(px) & np.isfinite(A["disp"]) & (risk >= MIN_STOP) & (bar >= -(-E["MIN_ENTRY_MIN"] // 5)))
        for k, i in zip(ks, bs):
            rv = A["rvol"][k, i]
            rows.append({"day": day, "i": int(i), "k": int(k), "sym": syms[k], "sector": secs[k], "side": side,
                         "fail": int(bad[:, k, i].argmax()) if n[k, i] else -1, "entry": float(px[k, i]), "stop": float(stop[k, i]),
                         "risk_pct": float(risk[k, i]), "disp": float(A["disp"][k, i]), "rs": float(sg * (A["fo"][k, i] - nfo[i])),
                         "rvol": float(rv) if rv == rv else None, "sec_rank": int(rank[k, i] if sg > 0 else len(sec) + 1 - rank[k, i]), "n_sec": len(sec)})
    rows.sort(key=lambda r: (r["i"], r["side"], r["k"]))       # the replay's order, so equal ranks fall the same way
    return rows


def pick(rows, drop=None, rng=None):
    """The day's alerts from one day's table: live ranker and caps; drop = a condition not required; rng = random order."""
    ok = {-1, CONDS.index(drop)} if drop else {-1}
    taken, secs, out, by = set(), {}, [], {}
    for r in rows:
        if r["fail"] in ok:
            by.setdefault(r["i"], []).append(r)
    for i in sorted(by):
        new = [r for r in by[i] if (r["sym"], r["side"]) not in taken]
        if rng is not None:
            new = [{**r, "rs": x, "rvol": None, "disp": 1.0} for r, x in zip(new, rng.random(len(new)))]     # rank_key is then x
        for r in rank_top_5(new, secs, len(taken), E):
            taken.add((r["sym"], r["side"]))
            secs[r["sector"]] = secs.get(r["sector"], 0) + 1
            out.append({**r, "alert_no": len(taken)})
        if len(taken) >= E["MAX_DAILY_ALERTS"]:
            break
    return out


def costed(entry, stop, side, exit_px):
    """(gross, charges, slippage at 0.05% a side), each in R; None when one share is over the rupee risk."""
    sg, per, q = (1 if side == "long" else -1), abs(entry - stop), size(entry, stop, side)
    if q < 1:
        return None
    b, s = (entry, exit_px) if sg > 0 else (exit_px, entry)
    return sg * (exit_px - entry) / per, charges(b * q, s * q) / (q * per), 0.0005 * (entry + exit_px) / per


class Outcomes:
    """The replay's result of a candidate, with the stop to entry at +1R (be) and with the stop kept (keep)."""
    def __init__(self, data):
        self.data, self.memo = data, {}

    def __call__(self, r):
        key = (r["day"], r["sym"], r["side"], r["i"])
        if key not in self.memo:
            db, sg = self.data[r["sym"]][r["day"]], 1 if r["side"] == "long" else -1
            target, res = r["entry"] + sg * E["TARGET_R"] * abs(r["entry"] - r["stop"]), {}
            for name, be in (("be", E["BREAKEVEN_R"]), ("keep", None)):
                how, px = B.trade(db, r["i"], r["side"], r["stop"], target, be)
                c = costed(r["entry"], r["stop"], r["side"], px)
                if c is None:
                    res = None
                    break
                res |= {f"how_{name}": how, f"gross_{name}": c[0], f"chg_{name}": c[1], f"slip_{name}": c[2]}
            self.memo[key] = res
        return self.memo[key]

    def table(self, picks):
        return pd.DataFrame([{**r, **o} for r in picks if (o := self(r))])


def stats(d, mid, x="be"):
    """One line per group. t counts each day as one bet (the mean of its trades)."""
    if not len(d):
        return {"trades": 0}
    g, c, s = d[f"gross_{x}"], d[f"chg_{x}"], d[f"slip_{x}"]
    n05, n10 = g - c - s, g - c - 2 * s
    by = n05.groupby(d.day).mean()
    pf = lambda v: v[v > 0].sum() / -v[v < 0].sum() if (v < 0).any() else np.nan
    return {"trades": len(d), "days": len(by), "gross": g.mean(), "charges": c.mean(), "slip.05": s.mean(), "after chg": (g - c).mean(),
            "net.05": n05.mean(), "net.10": n10.mean(), "win%": (n05 > 0).mean() * 100, "PF.05": pf(n05),
            "t.05": by.mean() / by.std() * len(by) ** 0.5 if len(by) > 2 else np.nan,
            "t gross": (lambda v: v.mean() / v.std() * len(v) ** 0.5 if len(v) > 2 else np.nan)(g.groupby(d.day).mean()),
            "yr1 net.05": n05[d.day < mid].mean(), "yr2 net.05": n05[d.day >= mid].mean()}


def show(title, groups, mid, x="be"):
    print(f"\n== {title}")
    print(pd.DataFrame({k: stats(v, mid, x) for k, v in groups.items()}).T.to_string(float_format=lambda v: f"{v:.3f}"), flush=True)


def score_of(r, nf, today, vol20, fo, sector_n):
    """The alert's 0-100 score as the live scorer computes it, from what was known at that bar. No news history: that
    pillar is left out and the rest re-weighted, as live does for missing data."""
    db, i = today[r["sym"]], r["i"]
    x, a = db.iloc[i], db.attrs
    bars = lambda f: f[["open", "high", "low", "close"]].iloc[:i + 1].astype(float).values.tolist()
    reg = SC.regime({"indices": {"NIFTY": {"from_open": float(nf["fo"].iloc[i]), "bars": bars(nf)}},
                     "stocks": [{"pct": float(o["pct"].iloc[i])} for o in today.values() if i < len(o)]})
    p = {"sym": r["sym"], "ltp": r["entry"], "stop": r["stop"], "sector_rank": r["sec_rank"], "sectors_n": sector_n}
    q = {"vwap": float(x["vwap"]), "volume": float(db["volume"].iloc[:i + 1].sum())}
    return SC.score(p, {"bars": bars(db), "from_open": float(x["fo"]), "pct": float(x["pct"])}, r["side"], reg, q, fo,
                    {"pdh": a["pdh"], "pdl": a["pdl"], "pdc": a["prev"], "vol20": vol20}, (i + 1) * 5)


def load():
    """Every stock's and NIFTY's bars from the replay, the sessions and each stock's sector."""
    meta, ind = F.fno_list(), F.industries()
    sector = {s: F.sector_of(s, ind.get(s, "")) for s in meta}
    if B.UPSTOX_DAYS:
        meta = {s: v for s, v in meta.items() if s + ".NS" in U.keys()}
    with ThreadPoolExecutor(6) as ex:
        data = dict(ex.map(lambda s: B.days_of(s, s + ".NS"), sorted(meta)))
    _, nifty = B.days_of("NIFTY", "^NSEI")
    days = sorted(nifty)
    print(f"{sum(bool(v) for v in data.values())} stocks, {len(days)} sessions {days[0]} to {days[-1]}", flush=True)
    return data, nifty, days, sector


def main():
    from .watchlist_backtest import day_files
    data, nifty, days, sector = load()
    today_of = lambda d: {s: v[d] for s, v in data.items() if d in v}
    tab = {d: day_table(d, nifty[d], today_of(d), sector) for d in days}
    print(f"{sum(map(len, tab.values()))} candidates failing at most one condition", flush=True)
    diagnose(tab, data, nifty, days, today_of, lambda ds: {d: fo for d, fo, _ in ProcessPoolExecutor(4).map(day_files, ds) if fo})


def diagnose(tab, data, nifty, days, today_of, fo_files):
    out, mid = Outcomes(data), days[len(days) // 2]
    base = out.table([p for d in days for p in pick(tab[d])])
    print(f"year 1 / year 2 split at {mid}; every net column is per trade in R; net.05 / net.10 = after charges and 0.05% / 0.10% slippage a side")

    band = pd.cut(base.risk_pct, [0.75, 1, 1.5, 2], include_lowest=True, labels=["stop 0.75-1%", "stop 1-1.5%", "stop 1.5-2%"])
    show("1. The loss, split", {"ALL (enhanced)": base} | {b: base[band == b] for b in band.cat.categories}
         | {s: base[base.side == s] for s in ("long", "short")} | {k: base[base.how_be == k] for k in sorted(base.how_be.unique())}, mid)

    show("2. One condition removed at a time (same ranker, same caps)", {"all 6 conditions": base}
         | {f"without {c}": out.table([p for d in days for p in pick(tab[d], c)]) for c in CONDS}, mid)

    show("3a. Stop to entry at +1R (live)", {"move to entry": base}, mid)
    show("3b. The same trades, original stop kept", {"keep the stop": base}, mid, "keep")
    diff = (base.gross_be - base.chg_be - base.slip_be) - (base.gross_keep - base.chg_keep - base.slip_keep)
    dd = diff.groupby(base.day).mean()
    print(f"moving minus keeping: {diff.mean():+.4f}R a trade, t {dd.mean() / dd.std() * len(dd) ** 0.5:+.2f}; "
          f"it changed {(diff.abs() > 1e-9).sum()} trades: better in {(diff > 1e-9).sum()}, worse in {(diff < -1e-9).sum()}")

    fos, last = fo_files(days), {}
    prev = {}
    for d in days:
        prev[d], last = last, fos.get(d, last)
    vol = {}
    for s in base.sym.unique():
        v = B.daily(s + ".NS")
        v.index = [t.tz_convert(M.IST).date() for t in v.index]
        vol[s] = v["volume"]
    sc = []
    for r in base.to_dict("records"):
        v = vol[r["sym"]]
        sc.append(score_of(r, nifty[r["day"]], today_of(r["day"]), float(v[v.index < r["day"]].iloc[-20:].mean()), prev[r["day"]], r["n_sec"]))
    base["score"], base["gate"] = [x["score"] for x in sc], [bool(x["gate"]) for x in sc]
    for k in SC.WEIGHTS:
        base[f"p_{k}"] = [x["pillars"][k] for x in sc]
    show("4. Alert score (no news history: that pillar is left out)", {"score 70+": base[base.score >= 70], "score under 70": base[base.score < 70]}
         | {f"score {a}-{b}": base[base.score.between(a, b)] for a, b in ((0, 29), (30, 44), (45, 59), (60, 69))}, mid)
    net = base.gross_be - base.chg_be - base.slip_be
    print(f"correlation of score with net R {base.score.corr(net):+.3f}; would fail the live price / turnover gate: {base.gate.sum()}; F&O files for {len(fos)} of {len(days)} days")

    show("5. Rank", {"top pick (alert 1)": base[base.alert_no == 1], "all 5": base} | {f"alert {n}": base[base.alert_no == n] for n in range(2, 6)}, mid)
    rng, sims = np.random.default_rng(1), []
    for _ in range(N_RANDOM):
        d = out.table([p for x in days for p in pick(tab[x], rng=rng)])
        v = d.gross_be - d.chg_be - d.slip_be
        sims.append({"all 5": v.mean(), "first": v[d.alert_no == 1].mean(), "gross": d.gross_be.mean(), "yr1": v[d.day < mid].mean(), "yr2": v[d.day >= mid].mean(), "trades": len(d)})
    s = pd.DataFrame(sims)
    print(f"\nrandom picks from the same qualifiers, same caps, {N_RANDOM} runs (net.05):")
    print(s.describe(percentiles=[0.05, 0.5, 0.95]).loc[["mean", "5%", "50%", "95%"]].round(3).to_string())
    print(f"the ranker's 5 picks beat {(s['all 5'] < net.mean()).mean() * 100:.0f}% of random runs; its top pick beats {(s['first'] < net[base.alert_no == 1].mean()).mean() * 100:.0f}% of random first picks", flush=True)
    base.drop(columns=["k"]).to_csv(M.DATA / "intraday_signals_upstox_step1.csv", index=False)
    return base


def check():
    t = pd.date_range("2026-01-05 09:15", periods=75, freq="5min", tz=M.IST)
    def db(slope, d, low_off=1.0, **a):
        c = 100 + slope * np.arange(1, 76) / 10
        f = pd.DataFrame({"t": t, "open": c, "high": c + 0.1, "low": c - low_off, "close": c, "volume": 1e6})
        f["fo"] = f["pct"] = (c / 100 - 1) * 100
        f["disp"], f["dir"], f["rvol"], f["vwap"], f["hi_sofar"], f["lo_sofar"] = f["fo"] / 2, d, 1.5, 90.0, f.high.cummax(), f.low.cummin()
        f.attrs = {"opn": 100.0, "rng": 2.0, "orh": 90.0, "orl": 80.0, **a}
        return f
    today = {"A": db(1, 1), "B": db(1, -1), "C": db(1, 1, 0.1), "D": db(1, 1)}       # B: bearish structure; C: stop too near
    r = day_table("d", db(0.1, 0), today, {"A": "X", "B": "Y", "C": "Z", "D": "X"})
    at = {(x["sym"], x["i"], x["side"]): x["fail"] for x in r}
    # +0.6% at bar 5 = 0.3 x ADR, stop 1.5 below
    assert at[("A", 5, "long")] == -1 and at[("B", 5, "long")] == CONDS.index("structure") and at[("C", 5, "long")] == CONDS.index("stop"), at
    assert ("A", 5, "short") not in at and at.get(("A", 3, "long"), 99) == CONDS.index("structure")       # 09:30: too few bars for a break
    p = pick(r)
    assert [(x["sym"], x["i"]) for x in p] == [("A", 5)], p                            # D: same sector as A
    assert {x["sym"] for x in pick(r, "structure")} == {"A", "B"} and {x["sym"] for x in pick(r, "stop")} == {"A", "C"}
    assert {pick(r, rng=np.random.default_rng(k))[0]["sym"] for k in range(20)} == {"A", "D"}        # random order picks either
    g, c, s = costed(100.0, 99.0, "long", 102.0)
    assert g == 2 and round(s, 4) == 0.101 and 0.05 < c < 0.2, (g, c, s)
    assert costed(100.0, 101.0, "short", 101.0)[0] == -1
    print("ok: conditions one by one, caps, random order, costs")


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
