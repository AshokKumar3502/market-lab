"""Live Telegram alerts for the hosted site: one GitHub Actions job runs the app from 09:16 IST, reads its intraday
watchlist every few seconds and sends each new setup straight away (the site runs, ~2 min apart, only publish).
Prices from Upstox when UPSTOX_ANALYTICS_TOKEN is set (sm/upstox.py), else Yahoo. Ends at 14:01 IST: the
watchlist takes no new entries from 14:00.
    TELEGRAM_BOT_TOKEN=... [UPSTOX_ANALYTICS_TOKEN=...] python hosting/live.py"""
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hosting import build as B           # noqa: E402  the app runner the site build uses
from hosting import telegram as T        # noqa: E402
from sm import intraday as ID            # noqa: E402
from sm import market as M               # noqa: E402

EVERY = 5          # seconds between watchlist reads


def main():
    if not M.is_trading_day(M.now_ist().date()) or M.minute_now() > ID.LAST_ENTRY_MIN:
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
        while M.minute_now() <= ID.LAST_ENTRY_MIN:
            try:
                w = B.get("intraday", timeout=60)
                if w.get("time") != last:
                    last = w.get("time")
                    n = T.send(*tc, w, sent, log)
                    if n:
                        sent, log = T.save_state(sent, log)
                        sent_n += n
                        print(f"live: {M.now_ist():%H:%M:%S} sent {n} (prices {w.get('time')})", flush=True)
            except Exception as e:
                print(f"live: {str(e)[:200]}", flush=True)
            time.sleep(EVERY)
        print(f"live: 14:00 IST, done; {sent_n} alert(s) sent")
    finally:
        app.terminate()


if __name__ == "__main__":
    main()
