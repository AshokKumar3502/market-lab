"""Build the hosted (GitHub Pages) copy of the dashboard: start app.py, save every answer the pages ask its
/api for as a JSON file (named the way hosting/static.js looks them up), then copy the pages next to them.
    python hosting/build.py           # live views: Smart Money, sector map, stocks (every ~5 min in market hours)
    python hosting/build.py --full    # also every stock's daily chart and swing trades (evening, or first run)"""
import json
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "site"        # inside data/ so the Actions cache keeps the evening-only files between runs
BASE = "http://127.0.0.1:8810"
INDICES = ["NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"]
RANGES = ["today", "w1", "m1", "m3"]
log = lambda m: print(m, flush=True)


def key(name, params):
    """File for an /api answer. Must match keyOf() in static.js."""
    parts = [f"{k}-{re.sub(r'[^A-Za-z0-9.-]', '_', str(v))}" for k, v in sorted(params.items()) if v not in (None, "")]
    return f"api/{name}" + ("/" + "__".join(parts) if parts else "") + ".json"


def get(name, params=None, timeout=120):
    url = f"{BASE}/api/{name}" + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read())


def write(path, obj):
    p = OUT / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, separators=(",", ":"), default=str))


def save(name, params=None, pause=0.0):
    """Ask the app and save its answer; a failed answer is skipped (static.js falls back where it can)."""
    params = params or {}
    try:
        obj = get(name, params)
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        log(f"  skip {name} {params}: {str(e)[:80]}")
        return None
    if isinstance(obj, dict) and obj.get("error"):
        return None
    write(key(name, params), obj)
    time.sleep(pause)
    return obj


def wait_ready(limit=900):
    """Until the app has prices, the sector data and the Smart Money daily levels (or the time limit)."""
    t0 = time.time()
    while time.time() - t0 < limit:
        try:
            st, sm = get("status", timeout=20), get("sm/live", timeout=60)
            stocks = sm.get("stocks") or []
            if st.get("ready") and st.get("history", 0) >= 400 and stocks and any("pdh" in s for s in stocks):
                log(f"app ready after {round(time.time() - t0)}s")
                return
            log(f"  waiting: classified {st.get('classified')}, history {st.get('history')}, smart money {len(stocks)} stocks")
        except Exception as e:
            log(f"  waiting for the app: {str(e)[:60]}")
        time.sleep(3)
    log("time limit reached: building with what the app has")


def build(full):
    t0 = time.time()
    cls = json.loads((ROOT / "data" / "classification.json").read_text())
    sm = save("sm/live")
    save("intraday")
    fno = [s["sym"] for s in sm["stocks"]] if sm else []
    save("status")
    hz = [save("horizon", {"range": r}) for r in RANGES]
    sectors = [s["name"] for s in (hz[0] or {}).get("sectors", [])]
    for name in sectors:
        for r in RANGES:
            save("sector", {"name": name, "range": r})
    log(f"sector map: {len(sectors)} sectors")

    syms = sorted(set(cls) | set(fno))
    t = {"stocks": {}}
    for i in range(0, len(syms), 150):              # the app answers at most 150 symbols a call
        part = get("tick", {"syms": ",".join(syms[i:i + 150])})
        t = {**part, "stocks": {**t["stocks"], **part["stocks"]}}
    write("api/tick.json", t)
    write("api/search.json", [{"type": "sector", "name": n} for n in sectors] +
          [{"type": "stock", "sym": s, "name": c.get("name")} for s, c in sorted(cls.items())])
    write("api/research.json", {"error": "Company reports are not available on the hosted site."})

    with ThreadPoolExecutor(8) as ex:               # ~1 s each: the app's per-stock view
        list(ex.map(lambda s: save("stock", {"sym": s}), sorted(cls)))
    log(f"stock views: {len(cls)}")

    save("lab/swing")
    save("lab/summary")
    for s in INDICES:
        for tf in ("5m", "1d"):
            save("lab/trades", {"sym": s, "tf": tf})
            if s in ("NIFTY", "BANKNIFTY", "SENSEX"):       # the indices Smart Money charts (Yahoo has no FINNIFTY / MIDCPNIFTY)
                save("sm/chart", {"sym": s, "tf": tf}, 0.2)
        if s in ("NIFTY", "BANKNIFTY", "SENSEX"):
            save("sm/quote", {"sym": s})
    if full:
        log("full build: daily charts and swing trades for every stock")
        for s in fno:
            save("sm/chart", {"sym": s, "tf": "1d"}, 0.25)
        for s in syms:
            save("chart", {"sym": s, "tf": "1d"}, 0.25)
            save("lab/trades", {"sym": s})
    write("api/built.json", {"time": time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime()), "full": full})
    log(f"api files built in {round(time.time() - t0)}s")


def pages():
    """The dashboard's pages, each loading static.js first so their /api calls read the saved files."""
    for f in (ROOT / "web").iterdir():
        if f.suffix == ".html":
            html = f.read_text(encoding="utf-8")
            assert "<head>" in html, f.name
            (OUT / f.name).write_text(html.replace("<head>", '<head>\n<script src="static.js"></script>', 1), encoding="utf-8")
        elif f.is_file():
            shutil.copy2(f, OUT / f.name)
    shutil.copy2(ROOT / "hosting" / "static.js", OUT / "static.js")
    (OUT / ".nojekyll").write_text("")


def main():
    full = "--full" in sys.argv or not (OUT / "api" / "chart").exists()
    OUT.mkdir(parents=True, exist_ok=True)
    app = subprocess.Popen([sys.executable, "-u", "ipv4_run.py", "app.py"], cwd=ROOT)   # IPv4: harmless where IPv6 works
    try:
        wait_ready()
        build(full)
    finally:
        app.terminate()
    pages()
    assert (OUT / "api" / "sm" / "live.json").exists() and (OUT / "api" / "tick.json").exists(), "core files missing"
    log(f"site ready in {OUT}")


if __name__ == "__main__":
    main()
