"""News for the next session, for Telegram: today's company filings with NSE (its public announcements feed) and the
results and board meetings due next, for F&O stocks and the high-volume stocks outside F&O. Also one news line per stock
of the evening lists (hosting/tomorrow.py). The kind of news is read from the filing's subject and text by fixed words;
its colour is how such news is usually read. Not replayed on past data, and the message says so. Research, not advice.
    TELEGRAM_BOT_TOKEN=... python hosting/news.py       # about 21:30 IST: most filings come after the close
    python hosting/news.py --check                       # self-check, sends nothing
Limits: the feed holds the current day only, so a filing made later that night is not seen; many filings give no detail
beyond their subject."""
import html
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
N_NEWS, CLOSE = 15, "15:30"
# routine filings; tax orders and court cases too: frequent, mostly small, and the amount is not in the feed
SKIP = re.compile(r"\bnav\b|trading window|newspaper|shareholders? meeting|investor meet|con\. call|esop|stock option|redemption|record date|allotment|"
                  r"commercial paper|non.?convertible|debenture|\besg\b|postal ballot|guarantee|reclassification|takeovers?\b|to be incorporated|"
                  r"board meeting (intimation|to be held)|litigation|court|tribunal|\bc?gst\b|\btax|penalty|orders? passed|reply to clarification|faqs?\b", re.I)
KINDS = [(k, mood, re.compile(rx, re.I)) for k, mood, rx in (        # first match wins; also the order of the list
    ("Fraud, cyber or fire", "🔴", r"cyber|fraud|\bfire\b|insolvency|disruption|shutdown|\braid"),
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
    ("NSE asked the company", "⚪", r"news verification|sought clarification|spurt in volume"),
    ("Press release", "⚪", r"press release"))]


LEGAL = re.compile(r"^\W*(voluntary )?(intimation|disclosures?)( of event or information)? (pursuant to|under) reg.*?regulations?,? ?2015\W*(\(?the +listing regulations *\)?)?\W*", re.I)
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
    return f"{x['mood']} {x['time']} {link}" + (f": {html.escape(short(x['text'], n))}" if x["text"] else "")


def names_of(companies):
    return {key(r["NAME OF COMPANY"]): r["SYMBOL"] for r in companies}


def notes(syms):
    """{SYM: news line} for the evening lists, from today's filings. No Google headlines: tried, mostly price pages and namesakes."""
    got = filings(M.get(FEED, 60), names_of(W.table(M.get(W.NSE + "content/equities/EQUITY_L.csv", 60).decode())))
    return {s: "📰 " + line(got[s][0], 110) for s in syms if s in got}


def message(got, due, liquid, d, nxt):
    """got: filings(); due: {SYM: purpose} of the next session; liquid: {SYM: today's turnover}, the stocks to cover."""
    # filings with detail first, then the kinds that usually point one way, then those after the close
    rows = sorted(((s, x) for s, v in got.items() if s in liquid for x in v[:2]),
                  key=lambda r: (not r[1]["text"], r[1]["mood"] == "⚪", r[1]["time"] < CLOSE, r[1]["rank"], -liquid[r[0]]))[:N_NEWS]
    due = {s: p for s, p in due.items() if s in liquid}
    if not rows and not due:
        return None
    out = [f"📰 <b>News for the next session</b> ({nxt:%a %d %b})",
           "Company filings with NSE today, for F&amp;O and high-volume stocks. 🟢 🔴 = how such news is usually read, ⚪ = either way. "
           "<b>Not tested:</b> news often moves a stock at the open, before a trade is possible. Tax orders and court cases are left out."]
    if due:
        out += ["", f"<b>Results or board meeting on {nxt:%d %b}</b>"] + [f"• <b>{html.escape(s)}</b>: {html.escape(short(p, 80))}" for s, p in sorted(due.items(), key=lambda r: -liquid[r[0]])[:N_NEWS]]
    for title, late in ((f"After the {d:%d %b} close", True), ("Earlier today", False)):
        part = [f"• <b>{html.escape(s)}</b> {line(x)}" for s, x in rows if (x["time"] >= CLOSE) == late]
        out += ["", f"<b>{title}</b>"] + part if part else []
    return "\n".join(out + ["\nResearch screen, not advice."])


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
    ok = fo | set(W.movers(day, eq, bands, watch, fo, 0))
    liquid = {r["SYMBOL"]: float(r["TURNOVER_LACS"]) for r in day if r["SERIES"] == "EQ" and r["SYMBOL"] in ok}
    got = filings(M.get(FEED, 60), names_of(eq))
    try:
        due = {r["symbol"]: r["purpose"] for r in json.loads(M.get(EVENTS, 30)) if datetime.strptime(r["date"], "%d-%b-%Y").date() == nxt}
    except Exception as ex:                             # NSE's site may refuse a server: the filings still go out
        print(f"news: no event calendar ({str(ex)[:100]})")
        due = {}
    text = message(got, due, liquid, d, nxt)
    print(f"news: {len(liquid)} stocks covered, {sum(s in liquid for s in got)} with news, {sum(s in liquid for s in due)} with a meeting on {nxt}")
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
    m = message(g, {"DIXON": "Financial Results", "NOBODY": "Bonus"}, {"SOLARINDS": 9.0, "DIXON": 5.0}, d, d + timedelta(1))
    assert m.index("Results or board meeting on 30 Dec") < m.index("After the 29 Dec close") < m.index("Earlier today") < m.index("Order win"), m
    assert "TINY" not in m and "NOBODY" not in m and "Not tested" in m, m
    bare = {f"S{k}": [{**g["DIXON"][0], "text": ""}] for k in range(N_NEWS)}            # late filings without detail do not push it out
    assert "3400 Crores" in message({**bare, **g}, {}, {s: 1.0 for s in (*bare, *g)}, d, d + timedelta(1))
    assert message({}, {}, {}, d, d) is None and "A &amp; B" in line(g["TINY"][0])
    print(m)


if __name__ == "__main__":
    check() if "--check" in sys.argv else main()
