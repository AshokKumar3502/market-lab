"""Send the Intraday Watchlist's new long and short setups to Telegram, once per stock and side per day.
In market hours hosting/live.py sends within seconds; after each site build this sends only if the live job is not
running (a fallback). What was sent is kept in alerts.json on the repo's "alerts" branch, shared by both
(data/telegram_sent.json and telegram_log.json on a local run).
    TELEGRAM_BOT_TOKEN=... TELEGRAM_CHAT_ID=... python hosting/telegram.py
Without TELEGRAM_CHAT_ID it uses the chat that last sent /start to the bot, and saves it in data/telegram_chat.json.
Nothing is sent without TELEGRAM_BOT_TOKEN, or when the market is not open.
    python hosting/telegram.py --check     # self-check of the message text, sends nothing"""
import base64
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path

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
    """One setup as a Telegram (HTML) message."""
    e = lambda s: html.escape(str(s if s is not None else ""))
    f2 = lambda v: f"{v:,.2f}" if isinstance(v, (int, float)) else "–"
    head = "🟢 LONG setup" if side == "long" else "🔴 SHORT setup"
    lines = [f"<b>{head}: {e(p['sym'])}</b>" + (f"  ⭐ today's trade #{trade_no}" if trade_no else ""),
             f"{e(p.get('name'))} · {e(p.get('sector'))}",
             f"Price {f2(p.get('ltp'))} ({(p.get('pct') or 0):+.2f}% today)",
             f"Entry <b>{f2(p.get('entry'))}</b> · Stop <b>{f2(p.get('stop'))}</b> · Target <b>{f2(p.get('target'))}</b> · Risk {f2(p.get('risk_pct'))}%",
             e(" · ".join(p.get("why") or []))]
    if p.get("sector_rank"):
        k, n, word = p["sector_rank"], p.get("sectors_n"), "strongest" if side == "long" else "weakest"
        lines.append(f"🏆 <b>Sector leader</b>: {e(p.get('sector'))} is the {word} of {n} sectors today" if k == 1 else
                     f"Sector: {e(p.get('sector'))} is #{k} {word} of {n} today, not the leader")
    if p.get("entry") and p.get("stop") and p.get("target"):
        lines += plan(p["entry"], p["stop"], p["target"], side)
    cf = [("✅ " if c["pts"] > 0 else "❌ ") + c["text"] for c in p.get("confirm") or []]
    if cf:
        lines.append(e("\n".join(cf)))
    lines.append(f'<a href="{SITE}">Open the watchlist</a> · screening rules, not advice')
    return "\n".join(lines)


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
    head = {"target": "✅ TARGET hit", "stop": "🛑 STOP hit"}.get(how, "⏰ 15:10 exit")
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


def new_setups(w, sent):
    """[(pick, side, trade_no)] not yet sent today; marks them in sent ({date: [sym:side]})."""
    day = (w.get("time") or "")[:10]
    done = set(sent.setdefault(day, []))
    trades = {(t["sym"], t["side"]): i + 1 for i, t in enumerate(w.get("trades") or [])}
    out = []
    for side in ("long", "short"):
        for p in w.get(side) or []:
            k = f"{p['sym']}:{side}"
            if k not in done:
                out.append((p, side, trades.get((p["sym"], side))))
                done.add(k)
                sent[day].append(k)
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
    picks = new_setups(w, sent) if w.get("market") == "open" else []
    for p, side, n in picks:
        api(token, "sendMessage", chat_id=chat, text=message(p, side, n), parse_mode="HTML", disable_web_page_preview="true")
        log.append({"time": w.get("time"), "sym": p["sym"], "side": side, "entry": p.get("entry"), "stop": p.get("stop"),
                    "target": p.get("target"), "risk_pct": p.get("risk_pct"), "trade_no": n})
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
        p = {"sym": "PETRONET", "name": "Petronet LNG <Ltd>", "sector": "OIL & GAS", "sector_rank": 1, "sectors_n": 14,
             "ltp": 337.1, "pct": 1.2, "entry": 337.1,
             "stop": 335.15, "target": 341.0, "risk_pct": 0.58, "why": ["1.2x normal range from open", "BOS bull 11:40"],
             "confirm": [{"pts": 0.5, "text": "price above its 50-day average"}, {"pts": -0.4, "text": "IT sector -1.0% this week"}]}
        w = {"time": "2026-12-15T05:30:00+00:00", "long": [p], "short": [], "trades": [{"sym": "PETRONET", "side": "long"}]}
        sent = {}
        first = new_setups(w, sent)
        assert [(x[0]["sym"], x[1], x[2]) for x in first] == [("PETRONET", "long", 1)] and new_setups(w, sent) == [], sent
        m = message(*first[0])
        assert "Sector leader</b>: OIL &amp; GAS is the strongest of 14" in m, m
        assert "#3 weakest of 14 today, not the leader" in message({**p, "sector_rank": 3}, "short", None)
        assert "&lt;Ltd&gt;" in m and "Stop <b>335.15</b>" in m and "today's trade #1" in m and "❌ IT sector" in m, m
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
    else:
        main("--publish-only" in sys.argv)
