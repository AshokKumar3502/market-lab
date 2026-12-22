"""Step 2 of the screener review: four fixed changes to the enhanced intraday rules. Research only, changes no live rule.
Written down before any of them was run; nothing here is tuned after a result.

  A  skip a trade when its cost is over 10% of its rupee risk. Cost = Zerodha MIS charges, slippage not included (with
     slippage no trade of Step 1 passes), worked out at the entry as if it exits at the stop, so nothing later is used
  B  relative volume at 09:30 of 2 or more: volume of the first 15 minutes over its mean in the last 10 sessions
  C  stop (6-bar swing) between 1.5% and 3% away instead of 0.75% to 2%, target 2R, stop never moved to entry
  D  A and B together
A skipped stock takes no alert slot. Everything else is the enhanced profile; A, B and D keep the stop to entry at +1R.

  Year 1: the sessions before 2025-12-19 (Step 1's split). Choose the change with the highest net R a trade at 0.10%
          slippage a side, among those with 100 trades or more.
  Year 2: the chosen change only, once. PASS needs all of these at 0.10% slippage a side, else REJECTED:
          net above 0, above the baseline and above the mean of 200 random picks from its own qualifiers;
          t above 2.24 (5% one-sided shared by 4 tests; each day is one bet); profit factor above 1.15;
          total still above 0 without its best 5 days.
Not fully unseen: earlier tests, Step 1 included, already looked at year 2 of the baseline and of its stop bands.

Result, 2026-12-23: REJECTED. Net R a trade at 0.10% slippage, year 1: baseline -0.205, A -0.142, B -0.232, C -0.097, D -0.220,
so C was chosen. Year 2, C: 666 trades, -0.143 (baseline -0.245, random picks -0.142), t -3.22, profit factor 0.66.

    python ipv4_run.py sm.intraday_step2 --upstox 730 --step2 develop      # year 1, all four
    python ipv4_run.py sm.intraday_step2 --upstox 730 --step2 C            # year 2, the chosen one
    python -m sm.intraday_step2 --check"""
import sys
from datetime import date

import numpy as np
import pandas as pd

from hosting.telegram import charges, size
from . import intraday_diagnose as D

SPLIT = date(2025, 12, 19)
MAX_COST, MIN_RVOL, STOP_C, T_HURDLE, MIN_PF, MIN_TRADES = 0.10, 2.0, (1.5, 3.0), 2.24, 1.15, 100
EXIT = {"BASE": "be", "A": "be", "B": "be", "C": "keep", "D": "be"}


def cost_frac(r):
    """Charges over rupee risk, known at the entry: a round trip out at the stop."""
    q = size(r["entry"], r["stop"], r["side"])
    b, s = (r["entry"], r["stop"]) if r["side"] == "long" else (r["stop"], r["entry"])
    return charges(b * q, s * q) / (q * abs(b - s)) if q else np.inf


def qualify(rows, name):
    """The rows of one day's table that meet the rules of one change."""
    if name == "C":
        stop = D.CONDS.index("stop")
        return [{**r, "fail": -1} for r in rows if r["fail"] in (-1, stop) and STOP_C[0] <= r["risk_pct"] <= STOP_C[1]]
    return [r for r in rows if r["fail"] == -1 and (name not in "AD" or cost_frac(r) <= MAX_COST)
            and (name not in "BD" or r["rvol930"] >= MIN_RVOL)]


def rvol930(db):
    """Relative volume of the 09:15, 09:20 and 09:25 bars; nan (does not pass) when a bar or the history is missing."""
    t = db["t"].iloc[2]
    return float(db["rvol"].iloc[2]) if (t.hour, t.minute) == (9, 25) else np.nan


def line(d, name):
    """One row of the report, net at 0.10% slippage a side unless named otherwise."""
    if not len(d):
        return {"trades": 0}
    x = EXIT[name]
    g, c, s = d[f"gross_{x}"], d[f"chg_{x}"], d[f"slip_{x}"]
    n = g - c - 2 * s
    day, tot = n.groupby(d.day).mean(), n.groupby(d.day).sum().sort_values()
    return {"trades": len(d), "days": len(day), "gross": g.mean(), "charges": c.mean(), "slip.10": 2 * s.mean(), "after chg": (g - c).mean(),
            "net.05": (g - c - s).mean(), "net.10": n.mean(), "win%": (n > 0).mean() * 100, "PF": n[n > 0].sum() / max(-n[n < 0].sum(), 1e-9),
            "t": day.mean() / day.std() * len(day) ** 0.5 if len(day) > 2 else np.nan, "total": n.sum(), "less best 5 days": tot.iloc[:-5].sum()}


def random_net(rows, out, name, runs=D.N_RANDOM):
    """Mean net.10 of each random run: same qualifiers, same caps, no ranking."""
    rng, res = np.random.default_rng(1), []
    for _ in range(runs):
        res.append(line(out.table([p for r in rows for p in D.pick(r, rng=rng)]), name).get("net.10", np.nan))
    return np.array(res)


def gate(v, base, rnd):
    return {"net above 0": v["net.10"] > 0, "beats the baseline": v["net.10"] > base["net.10"], "beats random picks": v["net.10"] > rnd.mean(),
            f"t above {T_HURDLE}": v["t"] > T_HURDLE, f"profit factor above {MIN_PF}": v["PF"] > MIN_PF, "above 0 without best 5 days": v["less best 5 days"] > 0}


def choose(res):
    ok = {k: v["net.10"] for k, v in res.items() if k != "BASE" and v["trades"] >= MIN_TRADES}
    return max(ok, key=ok.get) if ok else None


def run(tab, data, days, names, final):
    out, res, rnd, saved = D.Outcomes(data), {}, {}, []
    for n in names:
        rows = [qualify(tab[d], n) for d in days]
        t = out.table([p for r in rows for p in D.pick(r)])
        res[n], rnd[n] = line(t, n), random_net(rows, out, n)
        saved.append(t.assign(change=n))
    print(pd.DataFrame(res).T.assign(**{"random net.10": {k: v.mean() for k, v in rnd.items()}, "beats % of random": {k: (v < res[k].get("net.10", np.nan)).mean() * 100 for k, v in rnd.items()}})
          .to_string(float_format=lambda v: f"{v:.3f}"), flush=True)
    if final:
        g = gate(res[names[-1]], res["BASE"], rnd[names[-1]])
        print(f"\n{names[-1]}: " + "; ".join(f"{k} {'yes' if v else 'NO'}" for k, v in g.items()) + f"\n{names[-1]} is {'PASS' if all(g.values()) else 'REJECTED'}")
    else:
        print(f"\nchosen on year 1 by the rule above: {choose(res)}")
    return pd.concat(saved)


def main(phase):
    assert phase in ("develop", "A", "B", "C", "D"), phase
    data, nifty, days, sector = D.load()
    days = [d for d in days if (d < SPLIT) == (phase == "develop")]
    print(f"{'YEAR 1' if phase == 'develop' else 'YEAR 2'}: {len(days)} sessions {days[0]} to {days[-1]}", flush=True)
    tab = {}
    for d in days:
        today = {s: v[d] for s, v in data.items() if d in v}
        rv = {s: rvol930(db) for s, db in today.items()}
        tab[d] = [{**r, "rvol930": rv[r["sym"]]} for r in D.day_table(d, nifty[d], today, sector)]
    t = run(tab, data, days, ["BASE", "A", "B", "C", "D"] if phase == "develop" else ["BASE", phase], phase != "develop")
    t.drop(columns=["k"]).to_csv(D.M.DATA / f"intraday_signals_upstox_step2_{phase}.csv", index=False)


def check():
    r = {"entry": 100.0, "side": "long", "fail": -1, "rvol930": 2.0}
    near, far = {**r, "stop": 99.2, "risk_pct": 0.8}, {**r, "stop": 98.2, "risk_pct": 1.8}
    wide = {**r, "stop": 97.5, "risk_pct": 2.5, "fail": D.CONDS.index("stop")}
    late = {**wide, "fail": D.CONDS.index("time")}
    assert cost_frac(near) > MAX_COST > cost_frac(far) > 0.03, (cost_frac(near), cost_frac(far))
    assert abs(cost_frac({**far, "side": "short", "stop": 101.8}) - cost_frac(far)) < 0.005
    risks = lambda n, rows=(near, far, wide, late): [x["risk_pct"] for x in qualify(rows, n)]
    assert (risks("BASE"), risks("A"), risks("C")) == ([0.8, 1.8], [1.8], [1.8, 2.5]), (risks("BASE"), risks("A"), risks("C"))
    quiet = [{**far, "rvol930": v} for v in (1.99, np.nan)]
    assert risks("B") == [0.8, 1.8] and risks("D") == [1.8] and not qualify(quiet, "B") and not qualify(quiet, "D") and len(qualify(quiet, "A")) == 2
    assert all(x["fail"] == -1 for x in qualify([wide], "C"))
    f = pd.DataFrame({"t": pd.date_range("2026-01-05 09:15", periods=4, freq="5min", tz=D.M.IST), "rvol": [1.0, 2.0, 3.0, 4.0]})
    assert rvol930(f) == 3.0 and np.isnan(rvol930(f.iloc[1:]))
    n = 40
    t = pd.DataFrame({"day": np.repeat(range(n), 2), "gross_be": [2.0, 0.0] * n, "chg_be": 0.1, "slip_be": 0.05})
    v = line(t, "A")
    assert np.isclose(v["net.10"], 0.8) and np.isclose(v["PF"], 1.8 / 0.2) and np.isclose(v["less best 5 days"], 1.6 * 35), v
    g = gate({**v, "t": 2.0}, {"net.10": -0.2}, np.array([0.0, 0.1]))
    assert [k for k, ok in g.items() if not ok] == ["t above 2.24"], g
    assert choose({"BASE": v, "A": {"net.10": -0.1, "trades": 500}, "B": {"net.10": 0.4, "trades": 99}, "C": {"net.10": -0.05, "trades": 100}}) == "C"
    print("ok: the four changes, 09:30 relative volume, day-weighted t, gate, choice")


if __name__ == "__main__":
    check() if "--check" in sys.argv else main(sys.argv[sys.argv.index("--step2") + 1])
