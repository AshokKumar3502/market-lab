"""Evening "Top 5-8 Tomorrow" research list for Telegram, from end-of-day data only: today's NSE F&O bhavcopy
(futures OI build-up, PCR, call/put walls), NSE's delivery file (delivery %), and daily bars (NR7, inside day, close
near the day's high/low, near the 52-week high/low). Each point is a fixed, visible rule. Replayed on two years
(sm/watchlist_backtest.py) the list had no edge after charges, and the message says so. Research, not advice.
A second message lists the high-volume stocks outside F&O by the same points. They have no futures, so the lean is the
day's move when it came on heavy volume; that rule has not been replayed, and the message says so.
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
# Outside F&O: average turnover (60 days, Rs crore), price, average daily range (20 days, %), volume against its 20-day mean
MIN_CR, MIN_PRICE_X, ADR, VOL_X = 25, 100, (2, 6), 1.5
NSE = "https://nsearchives.nseindia.com/"
DELIV_URL = NSE + "products/content/sec_bhavdata_full_%s.csv"


def table(text):
    """Rows of an NSE CSV; its headers and values carry spaces."""
    return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(io.StringIO(text))]


def parse_deliv(text):
    """{SYM: delivery %} for EQ series from sec_bhavdata_full."""
    out = {}
    for r in table(text):
        if r.get("SERIES") == "EQ" and r.get("DELIV_PER") not in (None, "", "-"):
            out[r["SYMBOL"]] = float(r["DELIV_PER"])
    return out


def nse_tables(d):
    """NSE's company list, price bands and ASM / GSM list (of day d, or of the last session before it)."""
    from datetime import timedelta
    get = lambda path: table(M.get(NSE + path, 60).decode())
    for k in range(6):
        try:
            watch = get(f"content/cm/REG1_IND{d - timedelta(k):%d%m%y}.csv")
            break
        except Exception:
            if k == 5:
                raise
    return get("content/equities/EQUITY_L.csv"), get("content/equities/sec_list.csv"), watch


def movers(day, companies, bands, watch, fo, least=1):
    """{SYM: (price change %, shares traded)} of companies outside F&O that moved `least` % or more on a turnover of MIN_CR or
    more, from NSE's tables. Left out: trade-to-trade series, ASM / GSM, 2% and 5% price bands, a close within 2% of the limit."""
    names, band = {r["SYMBOL"] for r in companies}, {r["Symbol"]: r["Band"] for r in bands if r["Series"] == "EQ"}
    clear = {r["Symbol"] for r in watch if all(v == "100" for k, v in r.items() if k == "GSM" or "ASM" in k)}      # 100 = not under it
    out = {}
    for r in day:
        s = r["SYMBOL"]
        if r["SERIES"] != "EQ" or s in fo or s not in names or s not in clear or s not in band:
            continue
        close, limit = float(r["CLOSE_PRICE"]), float("inf") if band[s] == "No Band" else float(band[s])
        pc = (close / float(r["PREV_CLOSE"]) - 1) * 100
        if close >= MIN_PRICE_X and float(r["TURNOVER_LACS"]) >= MIN_CR * 100 and limit > 5 and least <= abs(pc) < limit - 2:
            out[s] = (round(pc, 1), float(r["TTL_TRD_QNTY"]))
    return out


def volume_lean(pc, qty, bars):
    """Stands in for the F&O row of a stock without futures: the day's move, if on VOL_X times the usual volume; else None."""
    if bars is None or len(bars) < 60:
        return None
    cr = (bars["close"] * bars["volume"]).iloc[-60:].mean() / 1e7
    adr = ((bars["high"] - bars["low"]) / bars["close"] * 100).iloc[-20:].mean()
    x = qty / bars["volume"].iloc[-21:-1].mean()
    if cr < MIN_CR or not ADR[0] <= adr <= ADR[1] or x < VOL_X:
        return None
    return {"buildup": "up on volume" if pc > 0 else "down on volume", "price_chg": pc, "vol_x": round(x, 1), "cr": cr}


def points(f, deliv, bars):
    """(side, points, reasons) for one stock, or None. f: its F&O row or volume_lean(); bars: daily frame, today last."""
    b = f.get("buildup")
    side = {"long buildup": "long", "short covering": "long", "short buildup": "short", "long unwinding": "short",
            "up on volume": "long", "down on volume": "short"}.get(b)
    if not side or bars is None or len(bars) < 60:
        return None
    t, prev, sg = bars.iloc[-1], bars.iloc[-2], 1 if side == "long" else -1
    if t["close"] < MIN_PRICE:
        return None
    if "vol_x" in f:
        pts, why = 2, [f"{f['price_chg']:+.1f}% on {f['vol_x']:.1f}x the usual volume"]
    else:
        pts, why = (2 if b in ("long buildup", "short buildup") else 1), [f"{b} (OI {f['oi_chg']:+.1f}%)"]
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
    """The list: MIN_POINTS or more, best first (points, then the size of the OI change or volume), 1 per sector, N_MAX at most."""
    rows = []
    for s, f in fo.items():
        r = points(f, deliv.get(s), daily.get(s))
        if r and r[1] >= MIN_POINTS:
            bars = daily[s]
            rows.append({"sym": s, "sector": sector.get(s, "OTHER"), "side": r[0], "points": r[1], "why": r[2], "fo": f,
                         "close": float(bars["close"].iloc[-1]), "high": float(bars["high"].iloc[-1]), "low": float(bars["low"].iloc[-1])})
    rows.sort(key=lambda x: (-x["points"], -abs(x["fo"].get("oi_chg") or x["fo"].get("vol_x") or 0)))
    out, seen = [], set()
    for x in rows:
        if x["sector"] not in seen:
            seen.add(x["sector"])
            out.append(x)
        if len(out) >= N_MAX:
            break
    return out


def message(rows, date, outside=False, news=None):       # news: {SYM: line in HTML}
    e = html.escape
    f2 = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "–"
    lines = [f"🌙 <b>Top {len(rows)} outside F&amp;O for the next session</b> (after the {date} close)",
             f"High-volume NSE stocks without futures: ₹{MIN_CR} crore or more traded a day, price ₹{MIN_PRICE_X} or more, daily range "
             f"{ADR[0]}–{ADR[1]}%, not under ASM / GSM. The lean is today's move when it came on {VOL_X}x the usual volume or more. "
             "<b>Not tested:</b> this list has no track record, and the F&amp;O list it is modelled on showed no edge over 2 years. "
             "Many of these cannot be shorted intraday; check with your broker.", ""] if outside else [f"🌙 <b>Top {len(rows)} watchlist for the next session</b> (after the {date} close)",
             "End-of-day research list: F&amp;O build-up, delivery, NR7 / inside day, closes near highs / lows. "
             "<b>No proven edge:</b> over 2 years (Dec 2024 to Dec 2026) 51% of picks moved the way they leaned the next day, "
             "averaging −0.02% after charges. Use it to see where positions built up, not as a reason to trade; "
             "the live rules still decide intraday alerts.", ""]
    for i, x in enumerate(rows, 1):
        f = x["fo"]
        lv = (f"levels: today's high {f2(x['high'])} · low {f2(x['low'])}"
              + (f" · call wall {f2(f.get('call_wall'))}" if f.get("call_wall") else "")
              + (f" · put wall {f2(f.get('put_wall'))}" if f.get("put_wall") else "")
              + (f" · PCR {f['pcr']}" if f.get("pcr") else "")
              + (f" · ₹{f['cr']:,.0f} crore a day" if f.get("cr") else ""))
        lines += [f"{i}. {'🟢 LONG' if x['side'] == 'long' else '🔴 SHORT'} <b>{e(x['sym'])}</b> · {e(x['sector'])} · {f2(x['close'])} · "
                  f"<b>{x['points']} pts</b>", "   " + e(" · ".join(x["why"])), "   " + lv]
        if (news or {}).get(x["sym"]):
            lines.append("   " + news[x["sym"]])
    lines.append("\nResearch screen, not advice.")
    return "\n".join(lines)


def lists(d):
    """(the F&O list, the list outside F&O) after session d, or None while NSE's F&O file is not out."""
    try:
        fo = SC.parse_fo(M.get(SC.FO_URL % f"{d:%Y%m%d}", 60), str(d))
    except Exception as ex:
        print(f"tomorrow: F&O file for {d} not out yet ({str(ex)[:120]})")
        return None
    day = ""
    try:
        day = M.get(DELIV_URL % f"{d:%d%m%Y}", 60).decode()
        deliv = parse_deliv(day)
    except Exception as ex:
        print(f"tomorrow: no delivery file ({str(ex)[:120]}); delivery and the stocks outside F&O left out")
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

    def load(syms):
        with ThreadPoolExecutor(8) as ex:
            return dict(ex.map(bars, sorted(syms)))
    daily = load(fo)
    rows = rank_tomorrow(fo, deliv, daily, sector)
    print(f"tomorrow: {len(fo)} F&O stocks, {sum(v is not None for v in daily.values())} with today's bar, {len(rows)} listed")
    if len(rows) < N_MIN:
        print(f"tomorrow: fewer than {N_MIN} with {MIN_POINTS}+ points; sending what there is")
    try:
        return rows, outside_fo(day, d, fo, deliv, load) if day else []
    except Exception as ex:
        print(f"tomorrow: no list outside F&O ({str(ex)[:120]})")
        return rows, []


def main(d=None):                                       # d: the session to list after (default today)
    from hosting import telegram as T
    d = d or M.now_ist().date()
    if not M.is_trading_day(d):
        print("tomorrow: no session today")
        return
    got = lists(d)
    if got is None:
        return 1                                        # the workflow tries again later
    rows, more = got
    tc = T.setup()

    def send(text):
        if tc:
            T.api(tc[0], "sendMessage", chat_id=tc[1], text=text, parse_mode="HTML", disable_web_page_preview="true")
            print("tomorrow: sent")

    def news(rows):                                     # today's filing for each stock; a list goes out without it too
        try:
            from hosting import news as N
            return N.notes([x["sym"] for x in rows])
        except Exception as ex:
            print(f"tomorrow: no news lines ({str(ex)[:120]})")
    if rows:
        send(message(rows, d, news=news(rows)))
    try:                                                # must not fail the run: the retry would send the F&O list again
        if more:
            send(message(more, d, True, news(more)))
    except Exception as ex:
        print(f"tomorrow: list outside F&O not sent ({str(ex)[:120]})")


def outside_fo(day, d, fo, deliv, load):
    """The list for high-volume stocks outside F&O."""
    mv = movers(table(day), *nse_tables(d), fo)
    ind = {r["Symbol"]: r["Industry"] for r in table(M.get(NSE + "content/indices/ind_niftytotalmarket_list.csv", 60).decode())}
    daily = load(mv)
    lean = {s: f for s, (pc, qty) in mv.items() if (f := volume_lean(pc, qty, daily[s]))}
    rows = rank_tomorrow(lean, deliv, daily, {s: F.sector_of(s, ind.get(s, "")) for s in lean})
    print(f"tomorrow: outside F&O {len(mv)} movers, {sum(v is not None for v in daily.values())} with today's bar, {len(lean)} on heavy volume, {len(rows)} listed")
    return rows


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
        assert "Top 2 watchlist" in m and "🟢 LONG <b>A</b>" in m and "🔴 SHORT <b>C</b>" in m and "<b>7 pts</b>" in m and "call wall 105.00" in m and "No proven edge" in m, m
        print(m)
        row = {"SERIES": "EQ", "PREV_CLOSE": "200", "CLOSE_PRICE": "208", "TURNOVER_LACS": "9000", "TTL_TRD_QNTY": "3e6"}
        no = {"BE": {"SERIES": "BE"}, "THIN": {"TURNOVER_LACS": "2400"}, "CHEAP": {"PREV_CLOSE": "90", "CLOSE_PRICE": "93"}, "FLAT": {"CLOSE_PRICE": "201"},
              "CIRCUIT": {"CLOSE_PRICE": "217"}, "ASM": {}, "BAND5": {}, "ETF": {}, "FO": {}, "NOLIST": {}}
        day = [{"SYMBOL": "OK", **row}] + [{"SYMBOL": s, **row, **x} for s, x in no.items()]
        mv = movers(day, [{"SYMBOL": r["SYMBOL"]} for r in day if r["SYMBOL"] != "ETF"],
                    [{"Symbol": r["SYMBOL"], "Series": "EQ", "Band": "5" if r["SYMBOL"] == "BAND5" else "10"} for r in day],
                    [{"Symbol": r["SYMBOL"], "GSM": "100", "Long Term ASM": "1" if r["SYMBOL"] == "ASM" else "100"} for r in day if r["SYMBOL"] != "NOLIST"], {"FO"})
        assert mv == {"OK": (4.0, 3e6)}, mv
        vb = pd.DataFrame({"open": 200.0, "high": 208.0, "low": 200.0, "close": 208.0, "volume": 1.5e6}, index=idx)      # Rs 31 crore a day, range 3.8%
        v = volume_lean(4.0, 3e6, vb)
        assert (v["buildup"], v["vol_x"]) == ("up on volume", 2.0) and volume_lean(-4.0, 3e6, vb)["buildup"] == "down on volume", v
        assert volume_lean(4.0, 2e6, vb) is None and volume_lean(4.0, 3e6, vb.assign(volume=1e6)) is None and volume_lean(4.0, 3e6, vb.assign(low=207.0)) is None
        side, pts, why = points(v, 60.0, vb)
        assert (side, pts, why[0]) == ("long", 5, "+4.0% on 2.0x the usual volume"), (side, pts, why)       # + near the high, 52-week high, delivery
        m = message(rank_tomorrow({"OK": v}, {}, {"OK": vb}, {}), "2026-12-17", True)
        assert message(rows, "2026-12-17", news={"A": "📰 x"}).count("📰 x") == 1
        assert "Top 1 outside F&amp;O" in m and "Not tested" in m and "crore a day" in m and "OI" not in m, m
        print(m)
    else:
        import datetime as dt
        a, d = sys.argv, None
        if "--date" in a:
            d = dt.date.fromisoformat(a[a.index("--date") + 1])
        elif "--morning" in a:                                 # on demand: the last session whose files are out (~19:00 IST)
            d = M.now_ist().date() - dt.timedelta(M.now_ist().hour < 19)
            while not M.is_trading_day(d):
                d -= dt.timedelta(1)
        sys.exit(main(d) or 0)
