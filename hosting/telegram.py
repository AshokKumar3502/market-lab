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
    cf = [("✅ " if c["pts"] > 0 else "❌ ") + c["text"] for c in p.get("confirm") or []]
    if cf:
        lines.append(e("\n".join(cf)))
    lines.append(f'<a href="{SITE}">Open the watchlist</a> · screening rules, not advice')
    return "\n".join(lines)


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
        p = {"sym": "PETRONET", "name": "Petronet LNG <Ltd>", "sector": "OIL & GAS", "ltp": 337.1, "pct": 1.2, "entry": 337.1,
             "stop": 335.15, "target": 341.0, "risk_pct": 0.58, "why": ["1.2x normal range from open", "BOS bull 11:40"],
             "confirm": [{"pts": 0.5, "text": "price above its 50-day average"}, {"pts": -0.4, "text": "IT sector -1.0% this week"}]}
        w = {"time": "2026-12-15T05:30:00+00:00", "long": [p], "short": [], "trades": [{"sym": "PETRONET", "side": "long"}]}
        sent = {}
        first = new_setups(w, sent)
        assert [(x[0]["sym"], x[1], x[2]) for x in first] == [("PETRONET", "long", 1)] and new_setups(w, sent) == [], sent
        m = message(*first[0])
        assert "&lt;Ltd&gt;" in m and "Stop <b>335.15</b>" in m and "today's trade #1" in m and "❌ IT sector" in m, m
        print(m)
    else:
        main("--publish-only" in sys.argv)
