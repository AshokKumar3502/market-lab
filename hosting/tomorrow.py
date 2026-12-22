"""Evening "Top 5-8 Tomorrow" research list for Telegram, from end-of-day data only: today's NSE F&O bhavcopy
(futures OI build-up, PCR, call/put walls), NSE's delivery file (delivery %), and daily bars (NR7, inside day, close
near the day's high/low, near the 52-week high/low). Each point is a fixed, visible rule. Replayed on two years
(sm/watchlist_backtest.py) the list had no edge after charges, and the message says so. Research, not advice.
    TELEGRAM_BOT_TOKEN=... python hosting/tomorrow.py         # after the F&O and delivery files are out (~19:00 IST)
    python hosting/tomorrow.py --check                         # self-check, sends nothing"""
import csv
import html
import io
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sm import feed as F                   # noqa: E402
from sm import intraday_scorer as SC       # noqa: E402
from sm import market as M                 # noqa: E402

N_MAX, N_MIN, MIN_PRICE, MIN_POINTS = 8, 5, 50.0, 3
DELIV_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_%s.csv"


def parse_deliv(text):
    """{SYM: delivery %} for EQ series from sec_bhavdata_full (headers carry spaces)."""
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        r = {k.strip(): (v or "").strip() for k, v in r.items()}
        if r.get("SERIES") == "EQ" and r.get("DELIV_PER") not in (None, "", "-"):
            out[r["SYMBOL"]] = float(r["DELIV_PER"])
    return out


def points(f, deliv, bars):
    """(side, points, reasons) for one stock, or None. f: its F&O row; bars: daily frame, today last."""
    b = f.get("buildup")
    side = {"long buildup": "long", "short covering": "long", "short buildup": "short", "long unwinding": "short"}.get(b)
    if not side or bars is None or len(bars) < 60:
        return None
    t, prev, sg = bars.iloc[-1], bars.iloc[-2], 1 if side == "long" else -1
    if t["close"] < MIN_PRICE:
        return None
    pts, why = (2, [f"{b} (OI {f['oi_chg']:+.1f}%)"]) if b in ("long buildup", "short buildup") else (1, [f"{b} (OI {f['oi_chg']:+.1f}%)"])
    rng = (bars["high"] - bars["low"]).iloc[-7:]
    if rng.iloc[-1] < rng.iloc[:-1].min():
        pts, why = pts + 1, why + ["NR7 (narrowest range of 7 days)"]
    if t["high"] < prev["high"] and t["low"] > prev["low"]:
        pts, why = pts + 1, why + ["inside day"]
    day = t["high"] - t["low"]
    if day and ((t["high"] - t["close"]) if sg > 0 else (t["close"] - t["low"])) <= 0.2 * day:
        pts, why = pts + 1, why + ["closed near the day's " + ("high" if sg > 0 else "low")]
    yr = bars.iloc[-250:]
    if (t["close"] >= 0.97 * yr["high"].max()) if sg > 0 else (t["close"] <= 1.03 * yr["low"].min()):
        pts, why = pts + 1, why + ["within 3% of the 52-week " + ("high" if sg > 0 else "low")]
    if deliv is not None and deliv >= 50:
        pts, why = pts + 1, why + [f"delivery {deliv:.0f}%"]
    return side, pts, why


def rank_tomorrow(fo, deliv, daily, sector):
    """The list: MIN_POINTS or more, best first (points, then the size of the OI change), 1 per sector, N_MAX at most."""
    rows = []
    for s, f in fo.items():
        r = points(f, deliv.get(s), daily.get(s))
        if r and r[1] >= MIN_POINTS:
            bars = daily[s]
            rows.append({"sym": s, "sector": sector.get(s, "OTHER"), "side": r[0], "points": r[1], "why": r[2], "fo": f,
                         "close": float(bars["close"].iloc[-1]), "high": float(bars["high"].iloc[-1]), "low": float(bars["low"].iloc[-1])})
    rows.sort(key=lambda x: (-x["points"], -abs(x["fo"].get("oi_chg") or 0)))
    out, seen = [], set()
    for x in rows:
        if x["sector"] not in seen:
            seen.add(x["sector"])
            out.append(x)
        if len(out) >= N_MAX:
            break
    return out


def message(rows, date):
    e = html.escape
    f2 = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "–"
    lines = [f"🌙 <b>Top {len(rows)} watchlist for the next session</b> (after the {date} close)",
             "End-of-day research list: F&amp;O build-up, delivery, NR7 / inside day, closes near highs / lows. "
             "<b>No proven edge:</b> over 2 years (Dec 2024 to Dec 2026) 51% of picks moved the way they leaned the next day, "
             "averaging −0.02% after charges. Use it to see where positions built up, not as a reason to trade; "
             "the live rules still decide intraday alerts.", ""]
    for i, x in enumerate(rows, 1):
        f = x["fo"]
        lv = (f"levels: today's high {f2(x['high'])} · low {f2(x['low'])}"
              + (f" · call wall {f2(f.get('call_wall'))}" if f.get("call_wall") else "")
              + (f" · put wall {f2(f.get('put_wall'))}" if f.get("put_wall") else "")
              + (f" · PCR {f['pcr']}" if f.get("pcr") else ""))
        lines += [f"{i}. {'🟢' if x['side'] == 'long' else '🔴'} <b>{e(x['sym'])}</b> · {e(x['sector'])} · {f2(x['close'])} · "
                  f"<b>{x['points']} pts</b> ({x['side']} bias)", "   " + e(" · ".join(x["why"])), "   " + lv]
    lines.append("\nResearch screen, not advice.")
    return "\n".join(lines)


def main(d=None):                                       # d: the session to list after (default today)
    from hosting import telegram as T
    d = d or M.now_ist().date()
    if not M.is_trading_day(d):
        print("tomorrow: no session today")
        return
    try:
        fo = SC.parse_fo(M.get(SC.FO_URL % f"{d:%Y%m%d}", 60), str(d))
    except Exception as ex:
        print(f"tomorrow: F&O file for {d} not out yet ({str(ex)[:120]})")
        return 1                                        # the workflow tries again later
    try:
        deliv = parse_deliv(M.get(DELIV_URL % f"{d:%d%m%Y}", 60).decode())
    except Exception as ex:
        print(f"tomorrow: no delivery file ({str(ex)[:120]}); delivery left out")
        deliv = {}
    ind = F.industries()
    sector = {s: F.sector_of(s, ind.get(s, "")) for s in fo}

    def bars(s):
        try:
            b = F.daily_bars(s + ".NS", "1y")
            b = b[[t.date() <= d for t in b.index.tz_convert(M.IST)]]    # a morning rerun drops today's bar
            return s, b if b.index[-1].tz_convert(M.IST).date() == d else None      # today's bar must be in
        except Exception:
            return s, None
    with ThreadPoolExecutor(8) as ex:
        daily = dict(ex.map(bars, sorted(fo)))
    rows = rank_tomorrow(fo, deliv, daily, sector)
    print(f"tomorrow: {len(fo)} F&O stocks, {sum(v is not None for v in daily.values())} with today's bar, {len(rows)} listed")
    if len(rows) < N_MIN:
        print(f"tomorrow: fewer than {N_MIN} with {MIN_POINTS}+ points; sending what there is")
    tc = T.setup()
    if tc and rows:
        T.api(tc[0], "sendMessage", chat_id=tc[1], text=message(rows, d), parse_mode="HTML", disable_web_page_preview="true")
        print("tomorrow: sent")


if __name__ == "__main__":
    if "--check" in sys.argv:
        import pandas as pd
        assert parse_deliv(" SYMBOL, SERIES, DELIV_PER\nAAA, EQ, 61.5\nBBB, BE, 90\nCCC, EQ, -\n") == {"AAA": 61.5}
        idx = pd.date_range("2026-01-01", periods=80, freq="B")
        base = pd.DataFrame({"open": 100.0, "high": 104.0, "low": 96.0, "close": 100.0}, index=idx)
        nr7 = base.copy()
        nr7.iloc[-1] = [100.5, 101.5, 99.5, 101.4]          # inside day, narrowest of 7, closed at the high
        nr7.iloc[-30, nr7.columns.get_loc("high")] = 102.0   # 52-week high stays 104 -> 101.4 is within 3%
        f = {"buildup": "long buildup", "oi_chg": 7.0, "pcr": 1.1, "call_wall": 105.0, "put_wall": 95.0}
        side, pts, why = points(f, 55.0, nr7)
        assert (side, pts) == ("long", 7) and "NR7 (narrowest range of 7 days)" in why and "delivery 55%" in why, (pts, why)
        assert points({"buildup": None}, 60, nr7) is None and points(f, 60, nr7.iloc[:30]) is None
        sh = base.copy()
        sh.iloc[-1] = [100, 104, 96, 96.5]                   # short buildup, closed at the low, not NR7 or inside
        fs = {"buildup": "short buildup", "oi_chg": 9.0}
        assert points(fs, None, sh)[:2] == ("short", 4), points(fs, None, sh)   # + near the low, + 52-week low
        fo = {"A": f, "B": {**f, "oi_chg": 12.0}, "C": fs, "D": {"buildup": "long unwinding", "oi_chg": -6.0}}
        rows = rank_tomorrow(fo, {"A": 55.0}, {"A": nr7, "B": nr7, "C": sh, "D": base}, {"A": "IT", "B": "IT", "C": "BANK", "D": "AUTO"})
        assert [x["sym"] for x in rows] == ["A", "C"], rows    # B: second IT; D: 1 pt + not enough
        m = message(rows, "2026-12-17")
        assert "Top 2 watchlist" in m and "<b>7 pts</b> (long bias)" in m and "call wall 105.00" in m and "No proven edge" in m, m
        print(m)
    else:
        import datetime as dt
        a, d = sys.argv, None
        if "--date" in a:
            d = dt.date.fromisoformat(a[a.index("--date") + 1])
        elif "--morning" in a:                                 # the list for today, from the last session's close
            d = M.now_ist().date() - dt.timedelta(1)
            while not M.is_trading_day(d):
                d -= dt.timedelta(1)
        sys.exit(main(d) or 0)
