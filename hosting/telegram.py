"""Send the Intraday Watchlist's new long and short setups to Telegram, once per stock and side per day.
In market hours hosting/live.py sends within seconds; after each site build this sends only if the live job is not
running (a fallback). What was sent is kept in alerts.json on the repo's "alerts" branch, shared by both
(data/telegram_sent.json and telegram_log.json on a local run).
    TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python hosting/telegram.py
Without TELEGRAM_CHAT_ID it uses the chat that last sent /start to the bot, and saves it in data/telegram_chat.json.
Nothing is sent without TELEGRAM_BOT_TOKEN, or when the market is not open.
    python hosting/telegram.py --check     # self-check of the message text, sends nothing"""
import base64
from datetime import datetime, timedelta, timezone
import html
import re
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from sm import intraday as ID                     # noqa: E402  the active profile's Top-5 cap and ranking

DATA = Path(__file__).resolve().parent.parent / "data"
SITE = "https://ashokkumar3502.github.io/market-lab/"
STATE = {}


def api(token, method, **params):
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/{method}", data=urllib.parse.urlencode(params).encode())
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def chat_id(token):
    if os.environ.get("TELEGRAM_CHAT_ID"):
        return os.environ["TELEGRAM_CHAT_ID"]
    f = DATA / "telegram_chat.json"
    if f.exists():
        return json.loads(f.read_text())["chat"]
    starts = [u["message"]["chat"]["id"] for u in api(token, "getUpdates").get("result", [])
              if (u.get("message") or {}).get("text", "").startswith("/start") and u["message"]["chat"]["type"] == "private"]
    if not starts:
        return None
    f.write_text(json.dumps({"chat": starts[-1]}))
    return starts[-1]


def message(p, side, trade_no):
    """One setup as a Telegram (HTML) message: header with the setup and its 0-100 score, the market regime and
    sector, the key metrics, the catalyst, reference levels, the trade levels and size, the score's pillars."""
    e = lambda s: html.escape(str(s if s is not None else ""))
    f2 = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "–"
    c = p.get("conf") or {}
    m, rg = c.get("metrics") or {}, c.get("regime") or {}
    dot = "🟢" if side == "long" else "🔴"
    head = (f"{dot} <b>{e(p['sym'])}</b> · {e(c.get('setup'))} · <b>{c['score']}/100</b>" if c.get("score") is not None
            else f"{dot} <b>{'LONG' if side == 'long' else 'SHORT'} setup: {e(p['sym'])}</b>")
    lines = [head + (f"  ⭐ today's trade #{trade_no}" if trade_no else ""), *quick(p, side, c),
             f"{e(p.get('name'))} · {e(p.get('sector'))} · {f2(p.get('ltp'))} ({(p.get('pct') or 0):+.2f}% today)"]
    sec = ""
    if p.get("sector_rank"):
        k, n, word = p["sector_rank"], p.get("sectors_n"), "strongest" if side == "long" else "weakest"
        sec = f"🏆 Sector leader: {e(p.get('sector'))} {word} of {n}" if k == 1 else f"Sector {e(p.get('sector'))} #{k} {word} of {n}"
    if rg:
        vix = f" · VIX {rg['vix']:.1f}" if rg.get("vix") else ""
        ad = f" · A/D {rg['ad']}" if rg.get("ad") else ""
        lines.append(f"🧭 {rg['name']} (NIFTY {rg.get('nifty_fo', 0):+.2f}% from open{ad}{vix})" + (f" · {sec}" if sec else ""))
    elif sec:
        lines.append(sec)
    if c:
        oi = m.get("oi") or {}
        vw = m.get("vwap")
        bits = [f"RVOL {m['rvol']:.1f}x" if m.get("rvol") is not None else "RVOL n/a",
                f"{abs(p['ltp'] / vw - 1) * 100:.2f}% {'above' if p['ltp'] > vw else 'below'} VWAP {f2(vw)}" if vw else "VWAP n/a",
                (f"OI {oi.get('buildup') or 'no clear buildup'} ({oi.get('oi_chg', 0):+.1f}%) · PCR {oi.get('pcr') or '–'} · "
                 f"walls C {f2(oi.get('call_wall'))} / P {f2(oi.get('put_wall'))} ({e(oi.get('date'))} close)") if oi else "OI n/a (check live feed)"]
        lines.append("📊 " + " · ".join(bits))
        if m.get("news"):
            lines.append(f"📰 {e(m['news'])}")
        lv = c.get("levels") or {}
        fmt = lambda xs: ", ".join(f"{f2(v)} ({e(n)})" for n, v in xs) or "–"
        if lv:
            cf = lv.get("confirmation")
            lines.append(f"🎯 Confirmation {f2(cf[1]) + ' (' + e(cf[0]) + ')' if cf else '–'} · Support {fmt(lv.get('support') or [])}"
                         f" · Resistance {fmt(lv.get('resistance') or [])}")
    lines += ["<i>Details</i> · " + e(" · ".join(p.get("why") or []))]
    cs = sorted(p.get("confirm") or [], key=lambda x: x["pts"] <= 0)      # the trend checks on one line, ✅ first
    if cs:
        lines.append("📈 " + " · ".join(("✅ " if x["pts"] > 0 else "❌ ") + e(re.sub(r" \((Swing Lab|Sector Map)\)$", "", x["text"])) for x in cs))
    if p.get("entry") and p.get("stop") and p.get("target"):
        lines += plan(p["entry"], p["stop"], p["target"], side)
    if c.get("pillars"):
        w = {"regime": 15, "sector": 10, "news": 10, "gap": 15, "volume": 15, "structure": 15, "oi": 15}
        lines.append("🧩 " + " · ".join(f"{k} {'–' if v is None else f'{v:g}'}/{w.get(k, '?')}" for k, v in c["pillars"].items()))
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    lines.append(f'🕒 {now:%H:%M:%S} IST · <a href="{SITE}">Open the watchlist</a> · research screen, not advice')
    return "\n".join(lines)


VERDICT_SCORE = 70    # ✅ needs this score (when scored), no ❌ trend check and a size within RISK


def quick(p, side, c):
    """The top of the alert, for a decision at a glance: ✅ when every check agrees, else ❌ with what is
    against it, then entry, stop and target in bold with the ₹ result at each. A summary, not a prediction."""
    against = [x["text"] for x in p.get("confirm") or [] if x["pts"] <= 0]
    if c.get("gate"):
        against.insert(0, c["gate"])
    elif c.get("score") is not None and c["score"] < VERDICT_SCORE:
        against.insert(0, f"score {c['score']:g} under {VERDICT_SCORE}")
    en, st, tg = p.get("entry"), p.get("stop"), p.get("target")
    qty = size(en, st, side) if en and st else 0
    if en and st and qty < 1:
        against.insert(0, f"stop too far for ₹{RISK:,.0f} risk")
    head = ("✅ <b>ALL CHECKS AGREE</b>" if not against else
            f"❌ <b>{len(against)} AGAINST</b>: " + html.escape(" · ".join(a.replace(" (Swing Lab)", "").replace(" (Sector Map)", "") for a in against)))
    if not (en and st and tg):
        return [head]
    rs = lambda px: f"  ({net(en, px, qty, side):+,.0f} ₹)" if qty else ""
    cap, rv, d = ID.C["MAX_DAILY_ALERTS"], ((c.get("metrics") or {}).get("rvol")), p.get("disp")
    sg = 1 if side == "long" else -1
    ch = (lambda b, s_: charges(b * qty, s_ * qty))(*((en, st) if sg > 0 else (st, en))) if qty else None
    stats = [f"🏅 Rank #{p['alert_no']}" + (f" of {cap} today" if cap else " today") if p.get("alert_no") else None,
             f"ADR used {abs(d):.2f}x" + (f" (room {1 - abs(d):.2f}x)" if abs(d) < 1 else " (beyond the normal range)") if d is not None else None,
             f"RVOL {rv:.1f}x" if rv is not None else "RVOL n/a",
             f"charges {ch / RISK * 100:.0f}% of ₹{RISK:,.0f} risk" if ch else None,
             "pullback entry" if p.get("kind") == "pullback" else None]
    return [head, " · ".join(x for x in stats if x), "━━━━━━━━━━━━",
            f"▶️ <b>ENTRY  {en:,.2f}</b>" + (f"  · qty <b>{qty}</b>" if qty else ""),
            f"🛑 <b>STOP   {st:,.2f}</b>{rs(st)}",
            f"🎯 <b>TARGET {tg:,.2f}</b>{rs(tg)}",
            "━━━━━━━━━━━━"]


RISK = float(os.environ.get("RISK_RUPEES") or 500)     # ₹ lost at the stop per trade: 1% of a ₹50,000 account


def charges(buy, sell):
    """Zerodha intraday (MIS) equity charges for one round trip, ₹: brokerage 0.03% capped at ₹20 an order,
    STT 0.025% of the sell, NSE 0.00297% and SEBI 0.0001% of both, GST 18% on those three, stamp 0.003% of the buy."""
    brk = min(20, 0.0003 * buy) + min(20, 0.0003 * sell)
    exch, sebi = 0.0000297 * (buy + sell), 0.000001 * (buy + sell)
    return brk + 0.00025 * sell + exch + sebi + 0.18 * (brk + exch + sebi) + 0.00003 * buy


def net(entry, px, qty, side):
    """₹ result of qty shares from entry to px, after charges."""
    sg = 1 if side == "long" else -1
    buy, sell = (entry, px) if sg > 0 else (px, entry)
    return sg * (px - entry) * qty - charges(buy * qty, sell * qty)


def size(entry, stop, side):
    """The most shares whose loss at the stop, charges included, stays within RISK."""
    per = abs(entry - stop)
    qty = int(RISK // per) if per else 0
    while qty > 0 and -net(entry, stop, qty, side) > RISK:
        qty -= 1
    return qty


def outcome(a, how, px, at):
    """Follow-up for a sent alert: its stop or target hit, or the 15:10 exit."""
    sg, e = (1 if a["side"] == "long" else -1), a["entry"]
    R, qty = sg * (px - e) / abs(e - a["stop"]), size(e, a["stop"], a["side"])
    head = {"target": "✅ TARGET hit", "stop": "🛑 STOP hit", "breakeven": "⚖️ BREAKEVEN stop hit"}.get(how, "⏰ 15:10 exit")
    return (f"{head}: <b>{html.escape(a['sym'])}</b> {a['side']} at {at} · {px:,.2f} (entry {e:,.2f}) · <b>{R:+.2f}R</b>"
            + (f" · {qty} sh: <b>{'+' if (v := net(e, px, qty, a['side'])) >= 0 else '−'}₹{abs(v):,.0f}</b> after charges" if qty else ""))


def plan(entry, stop, target, side):
    """The alert's stop, size and ₹ result lines, with the working shown."""
    sg, per = (1 if side == "long" else -1), abs(entry - stop)
    qty = size(entry, stop, side)
    rs = lambda v: f"₹{v:,.0f}"
    src = "lowest low" if sg > 0 else "highest high"
    out = [f"📐 Stop = {src} of the last 30 min (6 five-min bars) = {stop:,.2f} → {per:,.2f} a share ({per / entry * 100:.2f}%)"]
    if qty < 1:
        return out + [f"🧮 One share risks {rs(per)}, more than the {rs(RISK)} limit: skip"]
    res = []
    for name, px in (("stop", stop), ("target", target)):
        gross = sg * (px - entry) * qty
        res.append(f"{name} {gross:+,.0f} − {gross - net(entry, px, qty, side):,.0f} charges = <b>{net(entry, px, qty, side):+,.0f}</b>")
    return out + [f"🧮 Qty <b>{qty}</b>: most shares whose loss at the stop, charges included, stays within {rs(RISK)} "
                  f"({rs(RISK)} ÷ {per:,.2f} = {int(RISK // per)}, less the charges) · order value {rs(qty * entry)}",
                  "💰 At " + " · at ".join(res), "⏰ Exit by 15:10 (Zerodha squares off MIS at 15:12)"]


MIN_ALERT_SCORE = float(os.environ.get("MIN_ALERT_SCORE") or 0)   # 0: every setup is sent, with its score
COOLDOWN_MIN, REALERT_JUMP = 30, 15


def new_setups(w, sent, log=None):
    """[(pick, side, trade_no)] to send now; marks them in sent ({date: [sym:side]}).
    A setup is sent once per stock and side a day, when it passes the quality gate and scores MIN_ALERT_SCORE or more.
    It is sent again only when 30 minutes have passed since its last alert and its score rose 15 or more or its
    setup type changed (e.g. BREAKOUT to GAP-AND-GO). A flip to the other side is a new setup."""
    day = (w.get("time") or "")[:10]
    done = set(sent.setdefault(day, []))
    last = {f"{a['sym']}:{a['side']}": a for a in log or [] if (a.get("time") or "")[:10] == day}
    trades = {(t["sym"], t["side"]): i + 1 for i, t in enumerate(w.get("trades") or [])}
    out, fresh = [], []
    for side in ("long", "short"):
        for p in w.get(side) or []:
            c, k = p.get("conf") or {}, f"{p['sym']}:{side}"
            if c.get("gate") or (c.get("score") is not None and c["score"] < MIN_ALERT_SCORE):
                continue
            if k in done:
                a = last.get(k)
                if not a or not w.get("time") or not a.get("time"):
                    continue
                mins = (datetime.fromisoformat(w["time"]) - datetime.fromisoformat(a["time"])).total_seconds() / 60
                jump = c.get("score") is not None and a.get("score") is not None and c["score"] >= a["score"] + REALERT_JUMP
                if mins < COOLDOWN_MIN or not (jump or (c.get("setup") and a.get("setup") and c["setup"] != a["setup"])):
                    continue
                a["result"] = a.get("result") or {"how": "re-alerted"}       # its follow-up moves to the new alert
            else:
                fresh.append({"sector": p.get("sector"), "rs": p.get("rs"), "disp": p.get("disp"), "beyond": p.get("beyond"),
                              "rvol": ((p.get("conf") or {}).get("metrics") or {}).get("rvol"), "ref": (p, side, k)})
                continue
            out.append((p, side, trades.get((p["sym"], side))))
    # new setups: the profile's daily cap and per-sector limit, best rank first (baseline: no cap)
    taken = {}
    for a in log or []:
        if (a.get("time") or "")[:10] == day and a.get("sector") and not a.get("realert"):
            taken[a["sector"]] = taken.get(a["sector"], 0) + 1
    n0 = len(sent[day])
    for i, x in enumerate(ID.rank_top_5(fresh, taken, n0)):
        p, side, k = x["ref"]
        done.add(k)
        sent[day].append(k)
        p["alert_no"] = n0 + i + 1
        out.append((p, side, trades.get((p["sym"], side))))
    return out


def state():
    """(sent, log) shared by the live job and the site runs: alerts.json on the repo's "alerts" branch, so neither
    sends what the other already sent. Without GITHUB_TOKEN (a local run): the files in data/."""
    repo, gh = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if repo and gh:
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/alerts.json?ref=alerts",
                                     headers={"Authorization": f"Bearer {gh}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
        STATE["sha"] = d["sha"]
        s = json.loads(base64.b64decode(d["content"]))
        return s.get("sent", {}), s.get("log", [])
    f, lf = DATA / "telegram_sent.json", DATA / "telegram_log.json"
    return (json.loads(f.read_text()) if f.exists() else {}), (json.loads(lf.read_text()) if lf.exists() else [])


def save_state(sent, log):
    sent = {d: sent[d] for d in sorted(sent)[-5:]}                     # keep the last few days only
    log = [a for a in log if (a["time"] or "")[:10] >= min(sent, default="")][-500:]
    repo, gh = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if repo and gh:
        body = json.dumps({"message": "alerts", "branch": "alerts", "sha": STATE["sha"],
                           "content": base64.b64encode(json.dumps({"sent": sent, "log": log}).encode()).decode()}).encode()
        req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/alerts.json", data=body, method="PUT",
                                     headers={"Authorization": f"Bearer {gh}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            STATE["sha"] = json.loads(r.read())["content"]["sha"]
    else:
        (DATA / "telegram_sent.json").write_text(json.dumps(sent))
        (DATA / "telegram_log.json").write_text(json.dumps(log))
    return sent, log


def send(token, chat, w, sent, log):
    """Send w's setups not sent yet today; record them. Returns how many were sent."""
    picks = new_setups(w, sent, log) if w.get("market") == "open" else []
    for p, side, n in picks:
        api(token, "sendMessage", chat_id=chat, text=message(p, side, n), parse_mode="HTML", disable_web_page_preview="true")
        log.append({"time": w.get("time"), "sym": p["sym"], "side": side, "entry": p.get("entry"), "stop": p.get("stop"),
                    "target": p.get("target"), "risk_pct": p.get("risk_pct"), "trade_no": n, "sector": p.get("sector"),
                    "realert": not p.get("alert_no"), "kind": p.get("kind"),
                    "score": (p.get("conf") or {}).get("score"), "setup": (p.get("conf") or {}).get("setup")})
    return len(picks)


def setup():
    """(token, chat) or None, after the one-time hello message."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        print("telegram: no TELEGRAM_BOT_TOKEN secret, nothing sent")
        return None
    chat = chat_id(token)
    if not chat:
        print("telegram: no chat yet - open your bot in Telegram and send /start")
        return None
    hello = DATA / "telegram_hello.json"
    if not hello.exists():                     # once, so the setup can be confirmed outside market hours
        api(token, "sendMessage", chat_id=chat, parse_mode="HTML", disable_web_page_preview="true",
            text=f"✅ <b>Market Lab alerts connected.</b>\nNew long and short setups from the Intraday Watchlist will arrive "
                 f"here during market hours, once per stock per day.\n<a href=\"{SITE}\">Open the watchlist</a>")
        hello.write_text("{}")
    return token, chat


def main(publish_only=False):
    """After a site build. publish_only: the live job is sending today (hosting/live.py), only publish its alerts."""
    sent, log = state()
    print("telegram: sent so far:", json.dumps({d: sent[d] for d in sorted(sent)[-2:]}))
    w = json.loads((DATA / "site" / "api" / "intraday.json").read_text())
    tc = None if publish_only else setup()
    if publish_only:
        print("telegram: the live job is sending alerts; publishing them only")
    elif tc and w.get("market") == "open":
        n = send(*tc, w, sent, log)
        if n:
            sent, log = save_state(sent, log)
        print(f"telegram: {n} new setup(s) sent")
    elif tc:
        print("telegram: market not open, nothing sent")
    (DATA / "site" / "api" / "alerts.json").write_text(json.dumps(log))


if __name__ == "__main__":
    if "--check" in sys.argv:
        from sm.intraday_config import PROFILES
        ID.C.update(PROFILES["baseline"])
        p = {"sym": "PETRONET", "name": "Petronet LNG <Ltd>", "sector": "OIL & GAS", "sector_rank": 1, "sectors_n": 14,
             "ltp": 337.1, "pct": 1.2, "entry": 337.1,
             "stop": 335.15, "target": 341.0, "risk_pct": 0.58, "why": ["1.2x normal range from open", "BOS bull 11:40"],
             "confirm": [{"pts": 0.5, "text": "price above its 50-day average"}, {"pts": -0.4, "text": "IT sector -1.0% this week"}]}
        w = {"time": "2026-12-15T05:30:00+00:00", "long": [p], "short": [], "trades": [{"sym": "PETRONET", "side": "long"}]}
        sent = {}
        first = new_setups(w, sent)
        assert [(x[0]["sym"], x[1], x[2]) for x in first] == [("PETRONET", "long", 1)] and new_setups(w, sent) == [], sent
        m = message(*first[0])
        assert "Sector leader: OIL &amp; GAS strongest of 14" in m and "LONG setup: PETRONET" in m, m   # no score: old header
        assert "Sector OIL &amp; GAS #3 weakest of 14" in message({**p, "sector_rank": 3}, "short", None)
        assert "&lt;Ltd&gt;" in m and "STOP   335.15" in m and "today's trade #1" in m and "IST" in m, m
        assert "📈 ✅ price above its 50-day average · ❌ IT sector -1.0% this week" in m, m
        assert "🏅 Rank #1 today" in m and "RVOL n/a" in m and "charges 15% of ₹500 risk" in m, m     # 73 / 500
        assert "ADR used 1.20x (beyond the normal range)" in message({**p, "disp": 1.2}, "long", None)
        assert "ADR used 0.42x (room 0.58x)" in message({**p, "disp": 0.42}, "long", None)
        # Top-5 cap: with the enhanced profile only 5 new setups a day, 1 per sector, re-alerts outside the cap
        ID.C.update(PROFILES["enhanced"])
        many = {"time": "2026-12-16T05:00:00+00:00", "short": [], "long": [
            {**p, "sym": f"S{i}", "sector": sec, "rs": 5 - i, "disp": 0.4} for i, sec in enumerate(["IT", "IT", "BANK", "AUTO", "METAL", "PHARMA", "FMCG"])]}
        st, lg = {}, []
        got = new_setups(many, st, lg)
        assert [x[0]["sym"] for x in got] == ["S0", "S2", "S3", "S4", "S5"] and [x[0]["alert_no"] for x in got] == [1, 2, 3, 4, 5], got
        lg = [{"time": many["time"], "sym": x[0]["sym"], "side": "long", "sector": x[0]["sector"]} for x in got]
        assert new_setups({**many, "time": "2026-12-16T05:05:00+00:00"}, st, lg) == []                 # the day is full
        ID.C.update(PROFILES["baseline"])
        assert "❌ <b>1 AGAINST</b>: IT sector -1.0% this week" in m and "▶️ <b>ENTRY  337.10</b>  · qty <b>218</b>" in m, m
        assert "🛑 <b>STOP   335.15</b>  (-498 ₹)" in m and "🎯 <b>TARGET 341.00</b>  (+777 ₹)" in m, m
        ok = message({**p, "confirm": p["confirm"][:1], "conf": {"score": 82}}, "long", None)
        assert "✅ <b>ALL CHECKS AGREE</b>" in ok, ok
        lo = message({**p, "confirm": p["confirm"][:1], "conf": {"score": 60}}, "long", None)
        assert "❌ <b>1 AGAINST</b>: score 60 under 70" in lo, lo
        # with the confluence score: header, regime, metrics, levels, pillars; missing OI and RVOL say so
        conf = {"score": 82, "setup": "BREAKOUT", "gate": None,
                "regime": {"name": "TRENDING BULL", "dir": 1, "nifty_fo": 0.45, "ad": 1.8, "vix": 14.16},
                "metrics": {"rvol": None, "vwap": 335.0, "news": "Petronet <wins> order"},
                "levels": {"confirmation": ("PDH", 336.0), "support": [("VWAP", 335.0)], "resistance": [("target", 341.0)]},
                "pillars": {"regime": 15, "sector": 10, "news": 10, "gap": 0, "volume": None, "structure": 12.5, "oi": None}}
        ms = message({**p, "conf": conf}, "long", 1)
        assert "<b>PETRONET</b> · BREAKOUT · <b>82/100</b>" in ms and "TRENDING BULL (NIFTY +0.45% from open · A/D 1.8 · VIX 14.2)" in ms, ms
        assert "RVOL n/a" in ms and "0.63% above VWAP 335.00" in ms and "OI n/a (check live feed)" in ms, ms
        assert "📰 Petronet &lt;wins&gt; order" in ms and "Confirmation 336.00 (PDH)" in ms and "volume –/15" in ms, ms
        # gate and threshold hold a setup back, without marking it sent
        MIN_ALERT_SCORE = 70
        q = {"time": "2026-12-15T06:00:00+00:00", "long": [{**p, "sym": "LOW", "conf": {**conf, "score": 60}},
                                                         {**p, "sym": "GATED", "conf": {**conf, "gate": "price under ₹20"}}], "short": []}
        st = {}
        assert new_setups(q, st) == [] and st == {"2026-12-15": []}
        # cooldown: the same setup again 20 min later with +20 is held; 40 min later with +20 it is re-sent
        lg = [{"time": "2026-12-15T06:00:00+00:00", "sym": "PETRONET", "side": "long", "score": 72, "setup": "BREAKOUT"}]
        st = {"2026-12-15": ["PETRONET:long"]}
        hi = lambda t: {"time": t, "long": [{**p, "conf": {**conf, "score": 92}}], "short": []}
        assert new_setups(hi("2026-12-15T06:20:00+00:00"), st, lg) == []
        assert len(new_setups(hi("2026-12-15T06:40:00+00:00"), st, lg)) == 1 and lg[0]["result"] == {"how": "re-alerted"}
        assert new_setups({**hi("2026-12-15T07:20:00+00:00"), "long": [{**p, "conf": {**conf, "score": 80}}]}, st,
                          [{**lg[0], "result": None}]) == []          # +8 only, same setup: held
        MIN_ALERT_SCORE = 0
        print(ms)
        # GLENMARK 17 Dec: 500 // 20.80 = 24 shares. ₹1 lakh each way: brokerage 40 + STT 25 + NSE 5.94 + SEBI 0.20
        # + GST 8.31 + stamp 3 = ₹82.45 (Zerodha's calculator agrees)
        g = "\n".join(plan(3235.0, 3214.2, 3276.6, "long"))
        # 24 shares would lose 499 + 74 charges = 573; 21 lose 437 + 71 = 508; 20 lose 416 + 68 = 484, within 500
        assert "Qty <b>20</b>" in g and "= 24, less" in g and "<b>-484</b>" in g and "lowest low" in g, g
        assert round(charges(100000, 100000), 2) == 82.45, charges(100000, 100000)
        assert "highest high" in "\n".join(plan(100, 101, 98, "short")) and "skip" in plan(20000, 19400, 21200, "long")[-1]
        gl = {"sym": "GLENMARK", "side": "long", "entry": 3235.0, "stop": 3214.2, "target": 3276.6}
        o = outcome(gl, "target", 3276.6, "12:55")
        assert "TARGET hit" in o and "+2.00R" in o and "20 sh: <b>+₹763</b>" in o, o
        s = outcome({**gl, "sym": "X", "side": "short", "entry": 100.0, "stop": 101.0}, "stop", 101.0, "12:00")
        assert "STOP hit" in s and "-1.00R" in s and "<b>−₹4" in s, s
        print(m)
        print(g)
        print(o)
        print(s)
        if "--send" in sys.argv:            # workflow test: the sample alert to the real chat, marked as a test
            tc = setup()
            assert tc, "no Telegram token or chat"
            for t in (message({**p, "confirm": p["confirm"][:1], "conf": conf}, "long", 1), ms):    # a ✅ one, then a ❌ one
                r = api(*tc[:1], "sendMessage", chat_id=tc[1], parse_mode="HTML", disable_web_page_preview="true",
                        text="🧪 <b>TEST alert, sample data, not a real setup</b>\n\n" + t)
                print("telegram: test sent" if r.get("ok") else f"telegram: test failed {r}")
    else:
        main("--publish-only" in sys.argv)
