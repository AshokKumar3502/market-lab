"""Live Telegram alerts for the hosted site: one GitHub Actions job runs the app from 09:16 IST, reads its intraday
watchlist every few seconds and sends each new setup straight away (the site runs, ~2 min apart, only publish).
Then follows each alert: a message when its stop or target is hit, and the result of those still open at 15:10
(the exit time the alerts give). Prices from Upstox when UPSTOX_ANALYTICS_TOKEN is set (sm/upstox.py), else Yahoo.
New setups stop at 14:00 IST (the watchlist's rule); the job ends at 15:10.
    TELEGRAM_BOT_TOKEN=... [UPSTOX_ANALYTICS_TOKEN=...] python hosting/live.py"""
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hosting import build as B           # noqa: E402  the app runner the site build uses
from hosting import telegram as T        # noqa: E402
from sm import intraday as ID            # noqa: E402
from sm import market as M               # noqa: E402

EVERY = 5          # seconds between watchlist reads
EXIT_MIN = 355     # 15:10 IST in minutes since 09:15: the alerts' exit time, before Zerodha's 15:12 MIS square-off


def check(a, row, minute):
    """(how, price) once a sent alert is decided, else None. Stop first when both are reached (the replay's rule).
    row: the feed's stock row; its 5-minute bars are built from 1-minute closes, the live price fills the gap.
    shortcut: bars from closes can miss a wick that touched a level between closes; true 1-minute highs/lows would not."""
    sg, k0 = (1 if a["side"] == "long" else -1), alert_min(a) // 5
    seen = [(h, lo) for k, (_, h, lo, _) in enumerate(row.get("bars") or []) if k > k0]
    if row.get("ltp"):
        seen.append((row["ltp"], row["ltp"]))
    hit = ID.decide(sg, a["entry"], a["stop"], a["target"], seen, ID.C["BREAKEVEN_R"])   # breakeven trail per profile
    if hit:
        return hit
    return ("exit", row["ltp"]) if minute >= EXIT_MIN and row.get("ltp") else None


def alert_min(a):
    t = datetime.fromisoformat(a["time"]).astimezone(M.IST)
    return t.hour * 60 + t.minute - 555


def follow(tc, log, rows, minute):
    """Send the follow-up of each of today's open alerts that is now decided; returns how many."""
    today, n = str(M.now_ist().date()), 0
    for a in log:
        row = rows.get(a["sym"])
        if a.get("result") or not (a.get("time") or "").startswith(today) or not row:
            continue
        hit = check(a, row, minute)
        if hit:
            at = M.now_ist().strftime("%H:%M")
            T.api(tc[0], "sendMessage", chat_id=tc[1], text=T.outcome(a, hit[0], hit[1], at), parse_mode="HTML")
            a["result"] = {"how": hit[0], "px": hit[1], "at": at}
            n += 1
    return n


def main():
    if not M.is_trading_day(M.now_ist().date()) or M.minute_now() >= EXIT_MIN:
        print("live: no session to watch now")
        return
    tc = T.setup()
    if not tc:
        return
    app = subprocess.Popen([sys.executable, "-u", "ipv4_run.py", "app.py"], cwd=B.ROOT)
    try:
        B.wait_ready(600)
        sent, log = T.state()
        last, sent_n = None, 0
        while True:
            minute = M.minute_now()
            try:
                n = 0
                if minute <= ID.LAST_ENTRY_MIN:
                    w = B.get("intraday", timeout=60)
                    if w.get("time") != last:
                        last = w.get("time")
                        n = T.send(*tc, w, sent, log)
                        sent_n += n
                        if n:
                            print(f"live: {M.now_ist():%H:%M:%S} sent {n} (prices {w.get('time')})", flush=True)
                rows = {r["sym"]: r for r in B.get("sm/live", {"paths": "0"}, timeout=60).get("stocks") or []}
                f = follow(tc, log, rows, minute)
                if f:
                    print(f"live: {M.now_ist():%H:%M:%S} {f} follow-up(s)", flush=True)
                if n or f:
                    sent, log = T.save_state(sent, log)
            except Exception as e:
                print(f"live: {str(e)[:200]}", flush=True)
            if minute >= EXIT_MIN:
                break
            time.sleep(EVERY)
        print(f"live: 15:10 IST, done; {sent_n} alert(s) sent")
    finally:
        app.terminate()


if __name__ == "__main__":
    if "--check" in sys.argv:                  # the hit rules, sends nothing
        a = {"sym": "G", "side": "long", "entry": 100.0, "stop": 99.0, "target": 102.0, "time": "2026-12-17T06:11:03+00:00"}
        assert alert_min(a) == 146                                   # 11:41 IST -> bar 29
        bar = lambda lo, h: [lo, h, lo, h]                           # [open, high, low, close]
        early = [bar(95, 110)] * 30                                  # before and in the alert's bar: ignored
        assert check(a, {"bars": early, "ltp": 100.5}, 200) is None
        assert check(a, {"bars": early + [bar(100, 102.5)], "ltp": 101}, 200) == ("target", 102.0)
        assert check(a, {"bars": early + [bar(98.5, 102.5)], "ltp": 101}, 200) == ("stop", 99.0)   # both: stop first
        assert check(a, {"bars": early, "ltp": 98.9}, 200) == ("stop", 99.0)                       # live price
        assert check(a, {"bars": early, "ltp": 100.7}, EXIT_MIN) == ("exit", 100.7)
        s = {**a, "side": "short", "stop": 101.0, "target": 98.0}
        assert check(s, {"bars": early + [bar(97.5, 100.5)], "ltp": 99}, 200) == ("target", 98.0)
        ID.C["BREAKEVEN_R"] = 1.0
        assert check(a, {"bars": early + [bar(100.2, 101.1), bar(99.9, 100.4)], "ltp": 100.3}, 200) == ("breakeven", 100.0)
        print("ok: stop first, target, live price, 15:10 exit, short side, breakeven")
    else:
        main()
