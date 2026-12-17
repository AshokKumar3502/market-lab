"""Before vs After and single-factor tests on the replay's picks (sm/intraday_backtest.py), net of Zerodha MIS
charges at the alerts' fixed rupee risk (hosting/telegram.py: size, charges).
    python -m sm.intraday_ablation data/intraday_signals_upstox_baseline.csv data/intraday_signals_upstox_enhanced.csv
        one line per file: trades, net / gross R, charges in R, win rate, worst day, quarters positive, the two halves
    python -m sm.intraday_ablation --factors data/intraday_signals_upstox_loose.csv
        each factor alone on the loose net: net R with it, without it, and the difference
    python -m sm.intraday_ablation --check
Research on past data, not a forecast or advice."""
import sys

import pandas as pd

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent.parent))
from hosting.telegram import charges, size     # noqa: E402


def load(path):
    d = pd.read_csv(path)
    for col in d.columns:
        if d[col].astype(str).str.lower().isin(["true", "false"]).all():
            d[col] = d[col].astype(str).str.lower().eq("true")
    return add_costs(d)


def add_costs(d, col="R"):
    """Adds c (charges in R at the fixed rupee risk) and net (col - c); drops picks where one share is over the risk."""
    def cost(r):
        sg, q = (1 if r.side == "long" else -1), size(r.entry, r.stop, r.side)
        if q < 1:
            return None
        ex = r.entry + sg * r[col] * abs(r.entry - r.stop)
        b, s = (r.entry, ex) if sg > 0 else (ex, r.entry)
        return charges(b * q, s * q) / (q * abs(r.entry - r.stop))
    d = d.copy()
    d["c"] = d.apply(cost, axis=1) if len(d) else []
    d = d[d.c.notna()].copy()
    d["net"] = d[col] - d.c
    return d


def summary(d, sessions=None):
    """One row of the Before vs After table."""
    if not len(d):
        return {"trades": 0}
    days = sorted(d.day.unique())
    q = d.groupby(pd.to_datetime(d.day).dt.to_period("Q")).net.mean()
    mid = (sessions or days)[len(sessions or days) // 2]
    dd = d.groupby("day").net.sum()
    return {"trades": len(d), "per_day": round(len(d) / len(sessions or days), 2), "net_R": round(d.net.mean(), 3),
            "gross_R": round(d.R.mean(), 3), "cost_R": round(d.c.mean(), 3), "win": round((d.net > 0).mean(), 2),
            "total_R": round(d.net.sum(), 1), "worst_day": round(dd.min(), 1), "q_pos": f"{(q > 0).sum()}/{len(q)}",
            "half1": round(d[d.day < mid].net.mean(), 3), "half2": round(d[d.day >= mid].net.mean(), 3)}


def ablate(d, factors):
    """{name: boolean mask} -> table of net R with / without each factor and the difference, biggest first."""
    out = []
    for name, f in factors.items():
        f = f.fillna(False).astype(bool)
        on, off = d[f], d[~f]
        out.append({"factor": name, "with": round(on.net.mean(), 3), "n_with": len(on), "without": round(off.net.mean(), 3),
                    "n_without": len(off), "delta": round(on.net.mean() - off.net.mean(), 3)})
    return pd.DataFrame(out).sort_values("delta", ascending=False, na_position="last").reset_index(drop=True)


def factors_of(d):
    """The 7 score parts the replay can see (news and F&O open interest have no history here), and the new rules."""
    sg = d.side.eq("long").map({True: 1, False: -1})
    m = d.time.str[:2].astype(int) * 60 + d.time.str[3:].astype(int) - 555
    return {"regime: NIFTY move >= 0.5%": d.nifty_abs >= 0.5, "regime: NIFTY vs 200-day with side": d.nifty_200 == (sg > 0),
            "sector: #1 in direction": d.sec_rank == 1, "sector: week with side": d.with_sec_w1,
            "gap: with side": d.gap * sg > 0, "volume: RVOL >= 1.5": d.rvol >= 1.5,
            "structure: VWAP with side": d.with_vwap, "structure: beyond PDH/PDL": d.beyond, "structure: opening-range break": d.orb,
            "trend: 50-day with side": d.with_dma50, "RS vs NIFTY >= 1%": d.rs >= 1,
            "new: move 0.2-0.6x ADR": d.disp.abs().between(0.2, 0.6), "new: pullback entry": d.kind.eq("pullback"),
            "new: entry before 11:30": m < 135, "new: stop >= 0.75%": d.risk_pct >= 0.75, "new: stop >= 1%": d.risk_pct >= 1}


def main(args):
    if args[:1] == ["--factors"]:
        d = load(args[1])
        d = d[d.nifty_fo * d.side.eq("long").map({True: 1, False: -1}) > 0]    # NIFTY's side only, as every profile trades
        print(f"{len(d)} picks on NIFTY's side, {d.day.nunique()} sessions; net R per pick {d.net.mean():+.3f}\n")
        print(ablate(d, factors_of(d)).to_string(index=False))
        be = add_costs(d, "R_be") if "R_be" in d else None
        if be is not None:
            print(f"\nexit with stop to entry at +1R (2R target): net {be.net.mean():+.3f}R vs flat 2R {d.net.mean():+.3f}R")
        return
    tables = {p.rsplit("_", 1)[-1].removesuffix(".csv"): load(p) for p in args}
    sessions = sorted(set().union(*[set(d.day) for d in tables.values()]))
    print(pd.DataFrame({k: summary(d, sessions) for k, d in tables.items()}).to_string())
    print("\nnet_R / gross_R / cost_R: average per trade in R after / before Zerodha MIS charges; q_pos: quarters with a "
          "positive average; half1 / half2: the two halves of the period (an edge should hold in both).")


if __name__ == "__main__":
    if "--check" in sys.argv:
        d = pd.DataFrame({"day": ["2025-01-01", "2025-01-01", "2025-04-02", "2025-07-03"], "side": ["long", "short", "long", "long"],
                          "entry": [100.0, 100.0, 100.0, 100.0], "stop": [99.0, 101.0, 99.0, 99.0], "R": [2.0, -1.0, -1.0, 2.0],
                          "f": [True, False, False, True]})
        d = add_costs(d)
        assert len(d) == 4 and d.c.between(0.05, 0.4).all() and (d.net < d.R).all(), d     # charges cost every trade
        t = ablate(d, {"f": d.f, "none": d.f & False})
        assert t.factor[0] == "f" and t["with"][0] == round(d.net[d.f].mean(), 3) and t.delta[0] > 2.5, t
        assert pd.isna(t["with"][1]) and t.n_with[1] == 0                                    # an empty side is NaN, sorted last
        s = summary(d)
        assert s["trades"] == 4 and s["q_pos"] == "2/3" and s["win"] == 0.5, s
        print("ok:", s)
    else:
        main(sys.argv[1:])
