# Trial branch only: prints the messages, never sends (no Telegram keys here either).
import json, re, html
from hosting import telegram as T, news as N, tomorrow as W
got = {}
keep = W.lists
def lists(d):
    got["l"] = keep(d); return got["l"]
W.lists = lists
T.setup = lambda *a: ("dry", "dry")
T.api = lambda *a, **k: print("PARSED LENGTH", len(html.unescape(re.sub(r"<[^>]+>", "", k["text"]))), "\n" + k["text"])
N.main()
print("ROWS", json.dumps(got.get("l"), default=str))
