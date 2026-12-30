"""LONG or SHORT for the next session, for Telegram: both evening lists (hosting/tomorrow.py) with today's company filings
(NSE's public announcements feed) beside each stock, more stocks whose news gives a side, and the results and board
meetings due next. Covers F&O stocks and the high-volume stocks outside F&O. The kind of news is read from the filing's
subject and text by fixed words; 🟢 / 🔴 is how such news is usually read (side_of() turns it into a side; behind bad news the filing itself is read, and "no material impact" means no side). Not replayed on past data, and the message says so. Research, not advice.
    TELEGRAM_BOT_TOKEN=... python hosting/news.py       # about 21:30 IST: most filings come after the close
    python hosting/news.py --check                       # self-check, sends nothing
Limits: the feed holds the current day only, so a filing made later that night is not seen; many filings give no detail
beyond their subject."""
import html
import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from hosting import tomorrow as W          # noqa: E402
from sm import market as M                 # noqa: E402

FEED = W.NSE + "content/RSS/Online_announcements.xml"
EVENTS = "https://www.nseindia.com/api/event-calendar"
CLOSE, N_DUE = "15:30", 10
# routine filings; tax orders and court cases too: frequent, mostly small, and the amount is not in the feed
SKIP = re.compile(r"\bnav\b|trading window|newspaper|shareholders? meeting|investor meet|con\. call|esop|stock option|redemption|record date|allotment|"
                  r"commercial paper|non.?convertible|debenture|\besg\b|postal ballot|guarantee|reclassification|takeovers?\b|to be incorporated|"
                  r"board meeting (intimation|to be held)|litigation|court|tribunal|\bc?gst\b|\btax|penalty|orders? passed|reply to clarification|faqs?\b", re.I)
KINDS = [(k, mood, re.compile(rx, re.I)) for k, mood, rx in (        # first match wins; also the order of the list
    ("Fraud, cyber or fire", "🔴", r"^(?!.*NSE asked).*(cyber|fraud|\bfire\b|insolvency|disruption|shutdown|\braid)"),
    ("Order win", "🟢", r"bagging|(export|work|purchase|supply) order|letter of (award|acceptance)|orders? worth|(bags|secures|wins|receives)\b.*\b(order|contract)"),
    ("Results or business update", "⚪", r"financial results?|integrated filing|business update"),
    ("Buyback, bonus or split", "🟢", r"buy.?back|\bbonus\b|stock split|sub.?division"),
    ("Acquisition", "⚪", r"acquisition|acquire"),
    ("Sale, merger or demerger", "⚪", r"\bsale of|disposal|amalgamation|merger|scheme of arrangement"),
    ("Joint venture or tie-up", "⚪", r"joint venture|tie.?up|strategic|\bmou\b|agreements?\b"),
    ("Approval or licence", "⚪", r"usfda|licen[cs]e|regulatory approval|certificate of registration"),
    ("New capacity", "🟢", r"commencement of commercial|capacity addition|commission(ed|ing) of"),
    ("Fund raising", "⚪", r"\bqip\b|qualified institution|preferential|rights issue|fund rais"),
    ("Top management change", "⚪", r"\b(ceo|cfo|chief executive|chief financial|managing director|chairman)\b"),
    ("NSE asked the company", "⚪", r"NSE asked|news verification|spurt in volume"),
    ("Press release", "⚪", r"press release"))]

NO_SIDE = [k for k, _, _ in KINDS].index("Fund raising")      # from here on the news gives no side by itself

LEGAL = re.compile(r"^\W*(voluntary )?(intimation|disclosures?)( of event or information)? (pursuant to|under) reg.*?regulations?,? ?2015\W*(\(?the +listing regulations *\)?)?\W*", re.I)
PRESS = re.compile(r"^\W*(?:an? |the )?press release(?: dated [\w ]+, \d{4})?,? titled\W*(.*?)[\"'”’\s]*$", re.I | re.S)      # keep the title only
# the filing's own words that the matter is small; "the material impact is being assessed" must not match
MILD = re.compile(r"\b(no|without( any)?|not (have|had|having|expect(ed)?( to have)?|likely to have|anticipate|foresee|envisage)( any| a)?) (\w+ )?(material|significant)( \w+){0,3}? (impact|effect)\b|"
                  r"\bnot (materially|significantly) (impact|affect)|\b(impact|effect)\b[^.;]{0,60}\b(is|are|was|be) (not (material|significant)|immaterial|insignificant|negligible|nil)\b", re.I)
ASKED = re.compile(r"^The Exchange has sought clarification from .*?captioned\W*", re.I)


def key(name):
    """Company names of the feed and of EQUITY_L.csv, made comparable."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(limited|ltd)\b", "", name.lower()))


def filings(xml, names):
    """{SYM: [{"kind", "mood", "rank", "time" HH:MM, "text", "link"}]}, most important first, one per kind. names: {key: SYM}."""
    out = {}
    for it in ET.fromstring(xml).iter("item"):
        s = names.get(key(it.findtext("title") or ""))
        text, _, subj = (it.findtext("description") or "").partition("|SUBJECT:")
        subj = " ".join(subj.split())
        text = " ".join(re.sub(r"^.*?has (informed|submitted to) the Exchange,?\s*(about|regarding|that)?", "", text, flags=re.S).split()).strip(" .'\"")
        text = ASKED.sub("NSE asked about a news report: ", LEGAL.sub("", text))
        both = f"{subj} | {text}"
        hit = None if not s or SKIP.search(both) else next(((n, k, mood) for n, (k, mood, rx) in enumerate(KINDS) if rx.search(both)), None)
        if not hit:
            continue
        t = re.search(r"\d\d:\d\d", it.findtext("pubDate") or "")
        t, bare = t.group() if t else "", key(text) in key(subj) or key(subj) in key(text) and len(text) < len(subj) + 8
        x = {"rank": hit[0], "kind": hit[1], "mood": hit[2], "time": t, "text": "" if bare else text, "link": it.findtext("link") or ""}
        old = next((o for o in out.setdefault(s, []) if o["kind"] == x["kind"]), None)
        if old:                                         # a PDF and its XBRL copy: the first time, the fuller text
            old["time"] = min(old["time"], t)
            if len(x["text"]) > len(old["text"]):
                old.update(text=x["text"], link=x["link"])
        else:
            out[s].append(x)
    return {s: sorted(v, key=lambda x: x["rank"]) for s, v in out.items()}


def short(text, n):
    return text if len(text) <= n else text[:n].rsplit(" ", 1)[0] + "…"


def line(x, n=130):
    link = f'<a href="{html.escape(x["link"], quote=True)}">{html.escape(x["kind"])}</a>' if x["link"].startswith("https://") else html.escape(x["kind"])
    return f"{x['mood']} {x['time']} {link}" + (f": {html.escape(short(PRESS.sub(r'\1', x['text']), n))}" if x["text"] else "")


def names_of(companies):
    return {key(r["NAME OF COMPANY"]): r["SYMBOL"] for r in companies}


def notes(syms):
    """{SYM: news line} for the evening lists, from today's filings. No Google headlines: tried, mostly price pages and namesakes."""
    got = filings(M.get(FEED, 60), names_of(W.table(M.get(W.NSE + "content/equities/EQUITY_L.csv", 60).decode())))
    return {s: "📰 " + line(got[s][0], 110) for s in syms if s in got}


def mild(x):
    """Does the filing behind x say there is no material impact? None when it cannot be read (a scan, or NSE did not answer)."""
    text, link = "", x["link"]
    try:
        if link.startswith("https://nsearchives.nseindia."):
            raw = M.get(link, 40)
            if raw[:5] == b"%PDF-":
                from pypdf import PdfReader
                raw = " ".join(p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages[:8])
            else:                                       # XBRL
                raw = html.unescape(re.sub(r"<[^>]+>", " ", raw.decode("utf-8", "replace")))
            text = " ".join(raw.split())
    except Exception as ex:
        print(f"news: filing not read ({str(ex)[:100]})")
    return bool(MILD.search(text)) if len(text) > 200 else None


def side_of(x, pc):
    """("long" | "short" | None, reason) for a stock with news x and a change of pc % today: good or bad news gives the side
    unless the price already went the other way; other news takes the side of a 1% move, if it came before the close."""
    if x.get("mild"):
        return None, "bad news, but the filing says no material impact"
    early, good = x["time"] < CLOSE, x["mood"] == "🟢"
    if x["mood"] != "⚪":
        word = "good" if good else "bad"
        if early and (pc <= 0 if good else pc >= 0):
            return None, f"{word} news, but the price moved {pc:+.1f}%"
        return "long" if good else "short", (f"{word} news" + (f", price {pc:+.1f}% today" if early else " after the close")
                                             + (" (filing not readable here: open it first)" if x.get("mild", 0) is None else ""))
    if early and abs(pc) >= 1 and x["rank"] < NO_SIDE:
        return "long" if pc > 0 else "short", f"news, price {pc:+.1f}% today"
    return None, ""


def plan(lists, got, due, px, d, nxt):
    """The message. lists: tomorrow.lists(); got: filings(); due: {SYM: purpose} of the next session; px: {SYM: {"high", "low",
    "close", "pc", "cr", "fo"}} of the stocks covered. None when there is nothing to say."""
    e, side = html.escape, {"long": [], "short": [], None: []}
    news = lambda s: (got.get(s) or [None])[0]
    for r in [*lists[0], *lists[1]]:
        s, n = r["sym"], news(r["sym"])
        if s in px:
            against = n and n["mood"] == ("🔴" if r["side"] == "long" else "🟢") and not n.get("mild")
            side[None if against else r["side"]].append((s, n, f"{r['points']} pts: {r['why'][0]}" + (" · filing: no material impact" if n and n.get("mild") else "") if not against else
                                                         f"the list says {r['side'].upper()}, the news says the opposite"))
    listed = {r["sym"] for r in [*lists[0], *lists[1]]}
    picks = sorted(((s, v[0]) for s, v in got.items() if s in px and s not in listed and v[0]["text"]),      # no detail: nothing to act on
                   key=lambda p: (p[1]["mood"] == "⚪", p[1]["rank"], -px[p[0]]["cr"]))
    for s, n in picks:
        sd, why = side_of(n, px[s]["pc"])
        side[sd].append((s, n, why))
    due = {s: p for s, p in due.items() if s in px}
    if not any(side.values()) and not due:
        return None

    def rows(sd, n_max):
        out, sg = [], {"long": ("above", "high"), "short": ("below", "low")}.get(sd)
        for k, (s, n, why) in enumerate(side[sd][:n_max], 1):
            p, tag = px[s], "" if px[s]["fo"] else " (non-F&amp;O)" if sd != "short" else " (non-F&amp;O: check if you can short it)"
            out.append(f"{k}. <b>{e(s)}</b>" + (f" {sg[0]} <b>{p[sg[1]]:,.2f}</b>" if sg else "") + tag + (" ⚠️ board meeting that day" if s in due else ""))
            out += [f"   {e(why)}"] if why else []
            asked = [x for x in got.get(s, [])[1:] if x["text"].startswith("NSE asked about")][:1]       # a doubt about the company: never hidden
            out += ["   📰 " + line(x, 90).split(" ", 1)[1] for x in ([n] if n else []) + asked]
        return out

    def text(n_side, n_wait):
        out = [f"📋 <b>LONG or SHORT for {nxt:%a %d %b}</b>", f"Look at a LONG only above the price shown (the {d:%d %b} high), at a SHORT only below it (the {d:%d %b} low).",
               "<b>No proven edge:</b> over 2 years the F&amp;O list was right 51% of the time and lost after charges. The news and non-F&amp;O picks are not tested."]
        for sd, head, n in (("long", "🟢 LONG", n_side), ("short", "🔴 SHORT", n_side), (None, "⚪ WAIT: news, but no clear side", n_wait)):
            out += ["", f"<b>{head}</b>"] + rows(sd, n) if side[sd] else []
        if due:
            out += ["", f"📅 <b>Results or board meeting on {nxt:%d %b}</b> (can jump either way)", ", ".join(f"{e(s)} ({e(short(p, 40))})" for s, p in sorted(due.items(), key=lambda r: -px[r[0]]["cr"])[:N_DUE])]
        return "\n".join(out + ["\nResearch screen, not advice."])
    n_side, n_wait = 20, 12
    while len(html.unescape(re.sub(r"<[^>]+>", "", text(n_side, n_wait)))) > 4000 and n_side > 3:      # Telegram takes 4,096 characters
        n_side, n_wait = (n_side, n_wait - 1) if n_wait > 2 else (n_side - 1, n_wait)
    return text(n_side, n_wait)


def main():
    from hosting import telegram as T
    d = M.now_ist().date()
    if not M.is_trading_day(d):
        return print("news: no session today")
    nxt = d + timedelta(1)
    while not M.is_trading_day(nxt):
        nxt += timedelta(1)
    day = W.table(M.get(W.DELIV_URL % f"{d:%d%m%Y}", 60).decode())
    eq, bands, watch = W.nse_tables(d)
    fo = set(M.fno_symbols())
    ok, f = fo | set(W.movers(day, eq, bands, watch, fo, 0)), lambda r, k: float(r[k])
    px = {r["SYMBOL"]: {"high": f(r, "HIGH_PRICE"), "low": f(r, "LOW_PRICE"), "close": f(r, "CLOSE_PRICE"), "cr": f(r, "TURNOVER_LACS") / 100,
                        "pc": (f(r, "CLOSE_PRICE") / f(r, "PREV_CLOSE") - 1) * 100, "fo": r["SYMBOL"] in fo}
          for r in day if r["SERIES"] == "EQ" and r["SYMBOL"] in ok}
    got = filings(M.get(FEED, 60), names_of(eq))
    for s, v in got.items():
        if s in px and v[0]["mood"] == "🔴":            # bad news ranks first
            v[0]["mild"] = mild(v[0])
            print(f"news: {s} bad news, filing says no material impact: {v[0]['mild']}")
    try:
        due = {r["symbol"]: r["purpose"] for r in json.loads(M.get(EVENTS, 30)) if datetime.strptime(r["date"], "%d-%b-%Y").date() == nxt}
    except Exception as ex:                             # NSE's site may refuse a server: the rest still goes out
        print(f"news: no event calendar ({str(ex)[:100]})")
        due = {}
    lists = W.lists(d) or ([], [])
    text = plan(lists, got, due, px, d, nxt)
    print(f"news: {len(px)} stocks covered, {len(lists[0])} + {len(lists[1])} listed, {sum(s in px for s in got)} with news, {sum(s in px for s in due)} with a meeting on {nxt}")
    tc = T.setup()
    if tc and text:
        T.api(tc[0], "sendMessage", chat_id=tc[1], text=text, parse_mode="HTML", disable_web_page_preview="true")
        print("news: sent")


def check():
    item = lambda who, text, subj, t: f"<item><title>{who}</title><link>https://nsearchives.nseindia.com/a.pdf</link><description>{who} has informed the Exchange {text} |SUBJECT: {subj}</description><pubDate>29-Dec-2026 {t}</pubDate></item>"
    xml = "<rss><channel>" + "".join((
        item("Solar Industries India Limited", "about receipt of export order for Defence Products of INR 3400 Crores.", "Bagging/Receiving of orders/contracts", "14:41:00"),
        item("Solar Industries India Limited", "about Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)", "Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)", "15:52:10"),
        item("Dixon Technologies (India) Limited", "regarding Cessation of proposed joint venture arrangement", "Updates", "19:16"),
        item("Bosch Limited", "regarding 'Receipt of order of High court of Bombay'.", "Updates", "15:50:00"),
        item("Eternal Limited", "regarding the order received from Additional Commissioner, CGST Gurugram", "General Updates", "19:24:00"),
        item("Axis Bank Limited", "about Allotment of Securities", "Alteration Of Capital and Fund Raising-XBRL", "18:00:00"),
        item("Bank Limited", "about Disclosure under Regulation 30 of SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015 - Sale of 49% of X", "Updates", "20:00:00"),
        item("Tiny Limited", "about acquisition of A &amp; B", "Acquisition", "18:00:00"),
        item("Some Mutual Fund", "about acquisition", "Acquisition", "18:00:00"))) + "</channel></rss>"
    names = {key(n): s for n, s in (("Solar Industries India Limited", "SOLARINDS"), ("Dixon Technologies (India) Ltd.", "DIXON"), ("Bosch Limited", "BOSCHLTD"),
                                    ("Eternal Limited", "ETERNAL"), ("Axis Bank Limited", "AXISBANK"), ("Tiny Limited", "TINY"), ("Bank Limited", "BANK"))}
    g = filings(xml, names)
    assert g.pop("BANK")[0]["text"] == "Sale of 49% of X" and set(g) == {"SOLARINDS", "DIXON", "TINY"} and len(g["SOLARINDS"]) == 1, g
    x = g["SOLARINDS"][0]
    assert (x["kind"], x["mood"], x["time"]) == ("Order win", "🟢", "14:41") and "3400 Crores" in x["text"] and g["DIXON"][0]["kind"] == "Joint venture or tie-up", g
    d = datetime(2026, 12, 29).date()
    N = lambda mood, t, rank=1: {"mood": mood, "time": t, "rank": rank}
    assert [side_of(*a)[0] for a in ((N("🟢", "14:41"), 2.0), (N("🟢", "14:41"), -1.0), (N("🟢", "19:00"), -1.0), (N("🔴", "10:00"), -3.0), (N("🔴", "10:00"), 1.0),
                                     (N("⚪", "10:00"), 1.5), (N("⚪", "10:00"), 0.5), (N("⚪", "19:00"), 5.0), (N("⚪", "10:00", NO_SIDE), 5.0))] == [
        "long", None, "long", "short", None, "long", None, None, None]
    assert all(MILD.search(t) for t in ("There is no material impact on the financials", "will not have any material adverse impact on operations", "does not have a significant financial impact",
                                        "without any material impact", "operations were not materially affected", "the impact of the fire is not material", "the financial impact is negligible"))
    assert not any(MILD.search(t) for t in ("the material impact is being assessed", "not in a position to assess the material impact", "has a material impact on production",
                                            "no injuries were reported. There will be a material impact", "the impact is not known"))
    bad = lambda v: {**N("🔴", "10:00", 0), "mild": v}
    assert side_of(bad(True), -3.0)[0] is None and side_of(bad(False), -3.0)[0] == "short" and "open it first" in side_of(bad(None), -3.0)[1]
    P = lambda pc, fo=True: {"high": 110.0, "low": 90.0, "close": 100.0, "pc": pc, "cr": 50.0, "fo": fo}
    R = lambda s, sd: {"sym": s, "side": sd, "points": 4, "why": ["reason"]}
    px = {"SOLARINDS": P(3.0), "DIXON": P(1.0), "SBICARD": P(-1.0), "THIN": P(-2.0, False), "YES": P(0.0)}
    m = plan(([R("SBICARD", "short")], [R("THIN", "short")]), g, {"YES": "Fund Raising", "SBICARD": "Results", "NOBODY": "Bonus"}, px, d, d + timedelta(1))
    part = lambda a, b: m[m.index(a):m.index(b)]
    assert "SOLARINDS</b> above <b>110.00" in part("🟢 LONG", "🔴 SHORT") and "3400 Crores" in part("🟢 LONG", "🔴 SHORT"), m
    assert "SBICARD</b> below <b>90.00</b> ⚠️" in part("🔴 SHORT", "⚪ WAIT") and "check if you can short" in part("🔴 SHORT", "⚪ WAIT") and "DIXON" in part("⚪ WAIT", "📅"), m
    assert "TINY" not in m and "NOBODY" not in m and "No proven edge" in m, m
    m2 = plan(([R("SOLARINDS", "short")], []), g, {}, px, d, d + timedelta(1))           # good news against a short lean: no side
    assert "🔴 SHORT" not in m2 and "says the opposite" in m2, m2
    q = {**g["SOLARINDS"][0], "text": "NSE asked about a news report: fraud"}
    assert "news report: fraud" in plan(([], []), {"SOLARINDS": [g["SOLARINDS"][0], q]}, {}, px, d, d)
    hack = lambda v: {"SOLARINDS": [{**g["SOLARINDS"][0], "mood": "🔴", "rank": 0, "mild": v}]}
    assert "🟢 LONG" in plan(([R("SOLARINDS", "long")], []), hack(True), {}, px, d, d) and "says the opposite" in plan(([R("SOLARINDS", "long")], []), hack(False), {}, px, d, d)
    many = {f"S{k}": [{**g["SOLARINDS"][0], "text": "x" * 200}] for k in range(60)}
    assert len(re.sub(r"<[^>]+>", "", plan(([], []), many, {}, {s: P(2.0) for s in many}, d, d))) < 4096
    assert plan(([], []), {}, {}, {}, d, d) is None and "A &amp; B" in line(g["TINY"][0])
    assert line({**N("🟢", "08:10"), "kind": "Order win", "link": "", "text": 'a press release dated December 29, 2026, titled "SPML Infra secures Rs. 532 Crore order"'}).endswith(": SPML Infra secures Rs. 532 Crore order")
    print(m)


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
