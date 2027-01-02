#!/usr/bin/env python3
"""Fetch the latest Saudi Arabia advisory data from GOV.UK and travel.state.gov
and merge it into data.json. A failed source never overwrites good data."""
import hashlib
import html
import json
import re
from html.parser import HTMLParser
import os
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data.json"
UA = {"User-Agent": "Mozilla/5.0 (saudi-advisory-watch; +github-actions)"}

UK_API = "https://www.gov.uk/api/content/foreign-travel-advice/saudi-arabia"
US_RSS = "https://travel.state.gov/_res/rss/TAsTWs.xml"

UK_LABELS = {
    "avoid_all_travel_to_whole_country": "Against all travel to the whole country",
    "avoid_all_but_essential_travel_to_whole_country": "Against all but essential travel to the whole country",
    "avoid_all_travel_to_parts": "Against all travel to parts of the country",
    "avoid_all_but_essential_travel_to_parts": "Against all but essential travel to parts of the country",
}


def get(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def country(d, cid):
    for c in d["countries"]:
        if c["id"] == cid:
            return c
    raise KeyError(cid)


REF_RE = re.compile(r"\s*\((?:[Ss]ee\s+)?(?:the\s+)?[‘'\"“]?[^()]{0,60}?[’'\"”]?\s+page\)")
BOILER_RE = re.compile(r"\s*(?:Detected automatically from .*?\.(?=\s|$)|Open the official page[^.]*\.|Read the full text there\.|Copied automatically from the official page\.)")


def tidy(text):
    """Drop 'see the ... page' references and boilerplate; the entry itself links to the source."""
    text = REF_RE.sub("", text or "")
    text = BOILER_RE.sub("", text)
    return re.sub(r"\s{2,}", " ", text).strip(" .") + ("." if text.strip().endswith(".") else "")


def add_entry(side, entry):
    entry["title"] = tidy(entry.get("title", ""))
    entry["text"] = tidy(entry.get("text", ""))
    entry.setdefault("url", side.get("url"))
    stamps = {h.get("stamp") for h in side["history"] if h.get("stamp")}
    if entry["stamp"] in stamps:
        return False
    side["history"].append(entry)
    side["history"].sort(key=lambda h: h["date"], reverse=True)
    return True


def update_uk(d):
    j = json.loads(get(UK_API))
    det = j.get("details", {})
    uk = country(d, "uk")
    uk["last_ok"] = now_iso()
    alerts = [UK_LABELS.get(a, a.replace("_", " ")) for a in det.get("alert_status", [])]
    if alerts:
        uk["headline"] = alerts[0] if len(alerts) == 1 else "; ".join(alerts)
    body = json.dumps(det).lower()
    if "all but essential travel to the rest of saudi arabia" in body:  # "parts" really means nearly everywhere
        near = " near the Yemen border" if "border with yemen" in body else " to some areas"
        uk["headline"] = "Against all but essential travel; against all travel" + near
    stamp = j.get("public_updated_at")
    if stamp:
        uk["public_updated_at"] = stamp
        change = (det.get("change_description") or "").strip() or "Travel advice updated"
        add_entry(uk, {
            "stamp": stamp, "date": stamp[:10], "kind": "info", "tag": "New update",
            "title": change[:160], "text": "", "url": uk["url"],
        })


def update_us(d):
    root = ET.fromstring(get(US_RSS))
    us = country(d, "us")
    us["last_ok"] = now_iso()
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        if "saudi arabia" not in title.lower():
            continue
        pub = item.findtext("pubDate")
        if not pub:
            continue
        try:
            when = parsedate_to_datetime(pub)
        except (TypeError, ValueError):
            # Some feeds omit the time, e.g. "Fri, 23 Oct 2026"
            when = datetime.strptime(pub.strip()[:16], "%a, %d %b %Y").replace(tzinfo=timezone.utc)
        when = when.astimezone(timezone.utc) if when.tzinfo else when.replace(tzinfo=timezone.utc)
        m = re.search(r"Level\s*(\d)", title)
        level = int(m.group(1)) if m else us.get("level")
        headline = title.split(" - ", 1)[-1]
        us["headline"] = headline
        if level and us.get("scale"):
            us["scale"]["value"] = level
        # Keep a later date set by hand (e.g. a US Embassy security alert) instead of going back to the feed date.
        prev = us.get("public_updated_at")
        if not prev or prev < when.isoformat():
            us["public_updated_at"] = when.isoformat()
        add_entry(us, {
            "stamp": when.isoformat(), "date": when.date().isoformat(),
            "kind": "crit" if level and level >= 4 else "warn" if level == 3 else "info",
            "tag": "New update", "title": title, "text": "",
            "url": (item.findtext("link") or "").strip() or us["url"],
        })



SNAP = Path(__file__).resolve().parent.parent / "snapshots"
FR_URL = "https://www.diplomatie.gouv.fr/fr/information-par-pays/arabie-saoudite/conseils-aux-voyageurs-securite"
IT_URL = "https://www.viaggiaresicuri.it/find-country/country/SAU"
DE_URL = "https://www.auswaertiges-amt.de/de/service/laender/saudiarabien-node/saudiarabiensicherheit-202298"
RU_URL = "https://www.kdmid.ru/docs/saudi-arabia/information-about-the-country/"
ES_URL = "https://www.exteriores.gob.es/es/ServiciosAlCiudadano/Paginas/Detalle-recomendaciones-de-viaje.aspx?trc=arabia-saudi"


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "header"}
    BREAK = {"br", "p", "li", "div", "h1", "h2", "h3", "h4", "tr"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        if tag in self.BREAK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def clean_text(raw_html):
    p = _Text()
    p.feed(raw_html)
    text = html.unescape("".join(p.out))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.split("\n")]
    return [ln for ln in lines if len(ln) >= 3]


def render(url):
    """Render a JavaScript page in headless Chromium (only used when plain fetching fails)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:  # pages that redirect (e.g. the German short link) keep navigating for a moment
            page.wait_for_load_state("networkidle", timeout=30000)
        except Exception:
            pass
        page.wait_for_timeout(2000)
        content = ""
        for _ in range(4):
            try:
                content = page.content()
                break
            except Exception:
                page.wait_for_timeout(1500)
        browser.close()
    if not content:
        raise ValueError("page kept navigating; no content")
    return content


def fetch_lines(url):
    lines = []
    try:
        lines = clean_text(get(url).decode("utf-8", "replace"))
    except Exception:
        lines = []
    if sum(len(ln) for ln in lines) < 400:  # blocked, or a JavaScript-only page
        lines = clean_text(render(url))
    if sum(len(ln) for ln in lines) < 400:
        raise ValueError("page returned too little text")
    return lines


# Only read the advice itself: drop news teasers and menus that change without the advice changing.
PAGE_SCOPE = {
    "de": (r"^Aktuelles$", r"^(Weitere Hinweise|Länderinformationen|Newsletter|Kontakt)"),
}


def watch(d, cid, url, date_re=None, notice_re=None):
    """Fetch an official page, record success, and log new wording since the last run."""
    c = country(d, cid)
    lines = fetch_lines(url)
    if any(re.search(r"origin server|web server .* isn't available|checking your browser|cloudflare ray id", ln, re.I) for ln in lines[:60]):
        raise ValueError("error page served instead of the advice")
    if cid in PAGE_SCOPE:
        start, stop = PAGE_SCOPE[cid]
        idx = [i for i, ln in enumerate(lines) if re.match(start, ln)]
        if idx:
            lines = lines[idx[-1]:]  # the last "Aktuelles" heading starts the advice text
        cut = next((i for i, ln in enumerate(lines[1:], 1) if re.match(stop, ln)), None)
        if cut:
            lines = lines[:cut]
        lines = [ln for ln in lines if not re.search(r"Außenminister|Außenministerin|Wadephul|EU-Außenrat", ln)]
    c["last_ok"] = now_iso()
    joined = "\n".join(lines)
    if date_re:
        m = re.search(date_re, joined)
        if m:
            c["page_date"] = m.group(1)
    if notice_re:
        # Official banner: copy its date and wording as the headline, in the original language.
        m = re.search(notice_re, joined)
        if m:
            # Named groups: "text" is the wording to show, "date" is its date as printed on the page.
            notice_text, notice_date = m.group("text").strip(), m.group("date").strip()
            title_text = notice_text.title() if notice_text.isupper() else notice_text
            c["headline"] = title_text
            c["detail"] = f"Official notice dated {notice_date}, copied automatically from the official page."
            c["page_date"] = notice_date
            iso = None
            for fmt in ("%d.%m.%Y", "%d/%m/%Y", "%d %B %Y"):
                try:
                    iso = datetime.strptime(notice_date, fmt).date().isoformat()
                    break
                except ValueError:
                    pass
            add_entry(c, {
                "stamp": hashlib.sha1(((re.sub(r"\d{1,2} de \w+ de 20\d\d", "", notice_text) if cid == "es" else notice_text + "|" + notice_date)).encode()).hexdigest()[:12],
                "date": iso or datetime.now(timezone.utc).date().isoformat(),
                "kind": "warn", "tag": "Official notice",
                "title": title_text,
                "text": f"Official notice dated {notice_date}.", "url": url,
            })
    SNAP.mkdir(exist_ok=True)
    snap = SNAP / f"{cid}.txt"
    if snap.exists():
        old = set(snap.read_text(encoding="utf-8").split("\n"))
        added = [ln for ln in lines if ln not in old and len(ln) >= 25
                 and not re.search(r"^Recomendaciones vigentes a|isn't available at the moment|web server|cloudflare", ln, re.I)]
        if 0 < len(added) <= 40:
            stamp = hashlib.sha1("\n".join(added).encode()).hexdigest()[:12]
            text = "New wording (original language): " + " / ".join(a[:200] for a in added[:3])
            if len(added) > 3:
                text += f" (+{len(added) - 3} more lines)"
            add_entry(c, {
                "stamp": stamp, "date": datetime.now(timezone.utc).date().isoformat(),
                "kind": "info", "tag": "Page changed",
                "title": "Official page wording changed",
                "text": text + ".", "url": url,
            })
    snap.write_text(joined, encoding="utf-8")

# --- Spanish to English for the Spain card -------------------------------
# 1) Fixed phrases for the standard wording (no key needed).
# 2) If DEEPL_API_KEY is set in the workflow, DeepL translates any remaining Spanish.
ES_PHRASES = [
    ("Recomendaciones vigentes a", "Current recommendations as of"),
    ("Detalle recomendaciones de viaje", "Travel recommendations detail"),
    ("Aviso general sobre las Recomendaciones de Viaje", "General notice on travel recommendations"),
]
ES_MONTHS = {"enero": "January", "febrero": "February", "marzo": "March", "abril": "April", "mayo": "May",
             "junio": "June", "julio": "July", "agosto": "August", "septiembre": "September",
             "octubre": "October", "noviembre": "November", "diciembre": "December"}
ES_MARKERS = re.compile(r"\b(de|vigentes|recomendaciones|Recomendaciones|viaje|Arabia|Saudí)\b")


def translate_es(text):
    """Return English for a Spanish snippet, or the text unchanged if it isn't Spanish."""
    if not text or not ES_MARKERS.search(text):
        return text
    out = text
    for es, en in ES_PHRASES:
        out = out.replace(es, en)
    out = re.sub(r"\b([0-9]{1,2}) de (" + "|".join(ES_MONTHS) + r") de ([0-9]{4})",
                 lambda m: f"{m.group(1)} {ES_MONTHS[m.group(2)]} {m.group(3)}", out)
    if ES_MARKERS.search(out) and os.environ.get("DEEPL_API_KEY"):
        try:
            key = os.environ["DEEPL_API_KEY"]
            host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
            body = urllib.parse.urlencode({"text": out, "source_lang": "ES", "target_lang": "EN-GB"}).encode()
            req = urllib.request.Request(f"https://{host}/v2/translate", data=body, headers={
                "Authorization": f"DeepL-Auth-Key {key}", "Content-Type": "application/x-www-form-urlencoded"})
            with urllib.request.urlopen(req, timeout=30) as r:
                out = json.loads(r.read())["translations"][0]["text"]
        except Exception:
            pass  # keep the phrase-translated text if DeepL is unavailable
    return out


def label_es_country(d):
    """Show the English headline; keep the Spanish original and say it was machine-translated."""
    c = country(d, "es")
    original = c.get("headline", "")
    if not ES_MARKERS.search(original):
        return
    c["headline_es"] = original
    c["headline"] = translate_es(original)
    c["detail"] = ("Automatic translation from Spanish. Official notice copied from the official page; "
                   "read the original Spanish text there.")


DE_API = "https://www.auswaertiges-amt.de/opendata/travelwarning"
DE_ID = "202298"  # Saudi Arabia content id


def update_de(d):
    """Best effort: the Auswaertiges Amt open-data feed lists every country warning."""
    try:
        j = json.loads(get(DE_API))
    except Exception:
        return  # optional extra; the page watcher below is the main German source
    item = (j.get("response") or {}).get(DE_ID)
    if not item:
        return
    de = country(d, "de")
    stamp = datetime.fromtimestamp(int(item["lastModified"]), tz=timezone.utc)
    de["public_updated_at"] = stamp.isoformat()
    add_entry(de, {
        "stamp": stamp.isoformat(), "date": stamp.date().isoformat(), "kind": "info",
        "tag": "New update", "title": (item.get("title") or "Travel advice updated")[:160],
        "text": "", "url": de["url"],
    })


# --- Embassy watchers: US Embassy alerts, China and India embassy notices ----
US_EMB_FEEDS = ["https://sa.usembassy.gov/category/alert/feed/", "https://sa.usembassy.gov/feed/"]
CN_PAGES = ["http://sa.china-embassy.gov.cn/", "http://sa.china-embassy.gov.cn/lsfw/",
            "http://sa.china-embassy.gov.cn/sgxw/", "http://sa.china-embassy.gov.cn/lsfw/lstx/"]
IN_PAGES = ["https://www.eoiriyadh.gov.in/", "https://www.eoiriyadh.gov.in/news.php",
            "https://www.eoiriyadh.gov.in/press-releases.php"]


class _Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links, self._href, self._buf = [], None, []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", html.unescape("".join(self._buf))).strip()
            self.links.append((self._href, text))
            self._href = None


def page_links(url):
    raw = ""
    try:
        raw = get(url).decode("utf-8", "replace")
    except Exception:
        raw = ""
    p = _Links()
    p.feed(raw)
    if len(raw) < 2000 or len(p.links) < 5:
        try:
            p = _Links()
            p.feed(render(url))  # page builds its list with JavaScript
        except Exception:
            pass
    return [(urllib.parse.urljoin(url, h), t) for h, t in p.links if h and t]


def translate(text, source_lang):
    """DeepL when a key is set; otherwise None."""
    key = os.environ.get("DEEPL_API_KEY")
    if not key or not text:
        return None
    try:
        host = "api-free.deepl.com" if key.endswith(":fx") else "api.deepl.com"
        body = urllib.parse.urlencode({"text": text, "source_lang": source_lang, "target_lang": "EN-GB"}).encode()
        req = urllib.request.Request(f"https://{host}/v2/translate", data=body, headers={
            "Authorization": f"DeepL-Auth-Key {key}", "Content-Type": "application/x-www-form-urlencoded"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())["translations"][0]["text"]
    except Exception:
        return None


def bump(c, iso_date):
    prev = c.get("public_updated_at") or ""
    stamp = iso_date + "T00:00:00+00:00"
    if stamp > prev:
        c["public_updated_at"] = stamp


def update_us_embassy(d):
    us = country(d, "us")
    last_err = None
    for feed in US_EMB_FEEDS:
        try:
            root = ET.fromstring(get(feed))
        except Exception as exc:
            last_err = exc
            continue
        found = 0
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if "alert" not in title.lower():
                continue
            try:
                when = parsedate_to_datetime(item.findtext("pubDate"))
            except Exception:
                continue
            day = when.astimezone(timezone.utc).date().isoformat()
            desc = clean_text(item.findtext("description") or "")
            summary = " ".join(desc)[:260]
            if add_entry(us, {"stamp": "emb-" + (link or title), "date": day, "kind": "warn",
                              "tag": "Embassy alert", "title": title, "text": summary, "url": link or feed}):
                bump(us, day)
            found += 1
        if found:
            newest = sorted([h for h in us["history"] if h.get("tag") == "Embassy alert"], key=lambda h: h["date"])[-1]
            day = datetime.strptime(newest["date"], "%Y-%m-%d").strftime("%-d %b %Y")
            us["detail"] = f"Latest embassy alert, {day}: " + (newest.get("text") or newest["title"])
            us["last_ok"] = now_iso()
            return
    raise ValueError(f"no US Embassy alert feed readable: {last_err}")


CN_DATE = re.compile(r"/t(20\d{2})(\d{2})(\d{2})_")
def update_cn(d):
    cn = country(d, "cn")
    items = {}
    for page in CN_PAGES:
        for href, text in page_links(page):
            if "提醒" not in text and "注意" not in text:
                continue
            m = CN_DATE.search(href)
            if not m:
                continue
            day = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            items.setdefault((day, text), href)  # the same notice can be linked from several pages
    items = {href: key for key, href in items.items()}
    if not items:
        raise ValueError("no embassy notices found")
    cn["last_ok"] = now_iso()
    for href, (day, text) in sorted(items.items(), key=lambda kv: kv[1][0])[-8:]:
        en = translate(text, "ZH")
        if add_entry(cn, {"stamp": "cn-" + day + text, "date": day, "kind": "warn", "tag": "Embassy reminder",
                          "title": en or "Embassy safety reminder for Chinese citizens", "text": text, "url": href}):
            bump(cn, day)
    latest = max(cn["history"], key=lambda h: h["date"])
    day = datetime.strptime(latest["date"], "%Y-%m-%d").strftime("%-d %b %Y")
    cn["detail"] = f"Latest embassy reminder, {day}: " + (latest.get("title") or "") + "."


IN_DATE_TXT = re.compile(r"(\d{1,2})(?:st|nd|rd|th)?[\s.-]+([A-Za-z]{3,9})[\s.,-]+(20\d{2})")
IN_DATE_NUM = re.compile(r"(\d{2})[-./](\d{2})[-./](20\d{2})")
def in_date(s):
    m = IN_DATE_NUM.search(s)
    if m:
        return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
    m = IN_DATE_TXT.search(s)
    if m:
        for fmt in ("%d %B %Y", "%d %b %Y"):
            try:
                return datetime.strptime(f"{m.group(1)} {m.group(2)} {m.group(3)}", fmt).date().isoformat()
            except ValueError:
                pass
    return None


def update_in(d):
    ind = country(d, "in")
    items = {}
    for page in IN_PAGES:
        try:
            links = page_links(page)
        except Exception:
            continue
        for href, text in links:
            blob = f"{text} {urllib.parse.unquote(href)}"
            if "advisory" not in blob.lower():
                continue
            day = in_date(blob)
            if day:
                items[href] = (day, text)
    if not items:
        raise ValueError("no embassy advisories found")
    ind["last_ok"] = now_iso()
    for href, (day, text) in sorted(items.items(), key=lambda kv: kv[1][0])[-8:]:
        if add_entry(ind, {"stamp": "in-" + href, "date": day, "kind": "warn", "tag": "Embassy advisory",
                           "title": text[:160] if len(text) > 12 else f"Embassy advisory for Indian nationals, {day}",
                           "text": "", "url": href}):
            bump(ind, day)


# --- Every country: show the advice itself in English, not a page title or date ---
# Each entry: (phrase on the official page, English headline) and (phrase, English key point).
# Matching is case-insensitive. The first headline phrase found wins.
ADVICE = {
    "it": ([("rinviare tutti i viaggi", "Postpone all travel to Saudi Arabia"),
            ("sconsigliati tutti i viaggi", "Advises against all travel to Saudi Arabia"),
            ("sconsigliati i viaggi non essenziali", "Advises against non-essential travel to Saudi Arabia")],
           [("non utilizzare gli aeroporti", "do not use Saudi airports; use those in neighbouring countries"),
            ("altre modalità di trasporto", "use transport other than flights"),
            ("kafd", "in Riyadh, avoid the KAFD financial district and other sensitive areas"),
            ("jazan, najran e aseer", "never travel to Jazan, Najran, Aseer or the Yemen border")]),
    "fr": ([("reste du territoire est déconseillé sauf raison impérative", "Travel advised against except for compelling reasons (whole country, orange)"),
            ("formellement déconseillé", "Travel formally advised against (red)")],
           [("aéroport international king khalid", "formally advised against: Riyadh King Khalid and Dammam King Fahd airports, including transit"),
            ("vigilance maximale", "maximum vigilance against the terrorist risk")]),
    "es": ([("aplazar su viaje a arabia saudí", "Postpone travel to Saudi Arabia unless necessary"),
            ("no viajar", "Advises against travel to Saudi Arabia")],
           [("aeropuerto de riad mantiene una actividad muy limitada", "Riyadh airport is barely operating; most airports have delays and cancellations"),
            ("principalmente desde el aeropuerto de jeddah", "commercial flights leave mainly from Jeddah"),
            ("fronteras terrestres del país permanecen abiertas", "land borders remain open")]),
    "ca": ([("saudi arabia - avoid all travel", "Avoid all travel (whole country)"),
            ("saudi arabia - avoid non-essential travel", "Avoid non-essential travel, with no-go areas"),
            ("saudi arabia - exercise a high degree of caution", "Exercise a high degree of caution, with no-go areas"),
            ("avoid all travel to saudi arabia", "Avoid all travel (whole country)"),
            ("avoid non-essential travel to saudi arabia", "Avoid non-essential travel (whole country)"),
            ("exercise a high degree of caution", "Exercise a high degree of caution")],
           [("king abdullah financial district", "avoid all travel to Riyadh's King Abdullah Financial District"),
            ("asir, jazan and najran", "avoid all travel to Asir, Jazan and Najran provinces"),
            ("border with yemen - avoid all travel", "avoid all travel to the Yemen border")]),
    "de": ([("vor reisen nach saudi-arabien wird gewarnt", "Travel warning: do not travel to Saudi Arabia (whole country)")],
           []),
}
GENERIC_RE = re.compile(r"(aggiornamento|vigentes a|current recommendations as of|mise à jour|actualisation|^\s*[0-9./ -]+\s*$)", re.I)


def label_advice(d):
    """Run after the page watchers: replace titles and dates with the advice in plain English."""
    for cid, (heads, pts) in ADVICE.items():
        snap = SNAP / f"{cid}.txt"
        if not snap.exists():
            continue
        c = country(d, cid)
        text = snap.read_text(encoding="utf-8").lower()
        head = next((en for k, en in heads if k in text), None)
        if cid == "ca" and head and c.get("scale"):
            c["scale"]["value"] = 4 if head.startswith("Avoid all") else 3 if head.startswith("Avoid non") else 2
        if cid == "ca" and not head and c.get("headline_seed"):
            c["headline"] = c["headline_seed"]  # never show the "Latest updates" line as the advice
        if head:
            if c.get("headline") != head and c.get("headline"):
                c["headline_original"] = c["headline"]
            c["headline"] = head
        points = [en for k, en in pts if k in text]
        when = c.get("page_date") or ""
        if points:
            c["detail"] = (f"Notice dated {when}: " if when else "") + "; ".join(points) + ". Automatic summary of the official text."
        if head:
            # Give official notices with no wording of their own the advice in full, e.g. "Postpone all travel ...".
            full = head + (": " + "; ".join(points) if points else "") + "."
            for h in c.get("history", []):
                if h.get("tag") == "Official notice" and re.fullmatch(r"(Official notice dated [^.]*\.)?", h.get("text", "") or ""):
                    h["text"] = "Advice now: " + full
        for h in c.get("history", []):
            if h.get("tag") == "Official notice" and GENERIC_RE.search(h.get("title", "")) and head:
                h["title"] = head + (": " + "; ".join(points[:2]) if points else "")


def headline_check(d):
    """A headline that is still a title or a date means the advice was not found: report it."""
    return [f"{c['name']}: headline shows a page title or date, not the advice; check the official page"
            for c in d["countries"] if GENERIC_RE.search(c.get("headline", ""))]


# --- New markets: Canada (page watch) and six ministries/embassies (news-list watch) ----
CA_URL = "https://travel.gc.ca/destinations/saudi-arabia"

LIST_SOURCES = {
    # cid: (pages to read, keyword that marks a relevant notice, DeepL source language)
    "my": (["https://www.kln.gov.my/web/guest/press-releases", "https://www.kln.gov.my/web/guest/mfa-news"],
           r"saudi|middle east|travel advisory|umrah", "MS"),
    "id": (["https://kemlu.go.id/riyadh/berita", "https://kemlu.go.id/berita"],
           r"imbau|waspada|keamanan|perjalanan ke arab|umrah|evakuasi", "ID"),
    # Only statements about Saudi Arabia itself; joint statements merely co-signed by Saudi Arabia are skipped.
    "tr": (["https://www.mfa.gov.tr/sub.en.mfa?ad9093da-8e71-4678-a1b6-05f297baadc4"], r"(?<!, )(?<!and )\bsaudi arabia\b(?!,)|travel warning|seyahat uyar", None),
    "kz": (["https://www.gov.kz/memleket/entities/mfa/press/news?lang=ru",
            "https://www.gov.kz/memleket/entities/mfa-riyadh/press/news?lang=ru"], r"саудов|эр-рияд|саудиялық", "RU"),
    "bd": (["https://riyadh.mofa.gov.bd/en/site/notices", "https://www.bssnews.net/national"],
           r"saudi|riyadh", None),
    "uz": (["https://gov.uz/en/mfa/news/news", "https://dunyo.info/en/sootechestvenniki"], r"saudi", None),
}
MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"], 1)}
MONTHS.update({m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)})


def any_date(s):
    """Find a date in a link's text or address; None if there is none."""
    for rx, order in ((r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", "ymd"), (r"/t(20\d{2})(\d{2})(\d{2})", "ymd"),
                      (r"(\d{1,2})[./](\d{1,2})[./](20\d{2})", "dmy")):
        m = re.search(rx, s)
        if m:
            a, b, c = (int(x) for x in m.groups())
            y, mo, dd = (a, b, c) if order == "ymd" else (c, b, a)
            if 1 <= mo <= 12 and 1 <= dd <= 31:
                return f"{y:04d}-{mo:02d}-{dd:02d}"
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(20\d{2})", s) or re.search(r"([A-Za-z]{3,9})\s+(\d{1,2}),?\s+(20\d{2})", s)
    if m:
        g = m.groups()
        day, mon = (g[0], g[1]) if g[0].isdigit() else (g[1], g[0])
        mo = MONTHS.get(mon.lower()) or MONTHS.get(mon.lower()[:3])
        if mo:
            return f"{int(g[2]):04d}-{mo:02d}-{int(day):02d}"
    return None


ADVICE_WORDS = re.compile(
    r"advis|urge|recommend|avoid|postpone|defer|refrain|caution|vigilan|alert|stay away|do not|should|"
    r"imbau|hindari|tunda|waspada|batasi|воздерж|рекоменд|избега|отлож|tavsiye|kaçın|uyar|dikkat|"
    r"nasihat|elak|tangguh|berwaspada", re.I)


def notice_wording(url, lang):
    """Open a notice and return its advice sentences in English (up to ~600 characters)."""
    try:
        lines = fetch_lines(url)
    except Exception:
        return ""
    picked, size = [], 0
    for ln in lines:
        if 40 <= len(ln) <= 600 and ADVICE_WORDS.search(ln) and ln not in picked:
            picked.append(ln)
            size += len(ln)
            if size > 600:
                break
    text = " ".join(picked)[:700]
    if text and lang:
        text = translate(text, lang) or text
    return text


def watch_list(d, cid):
    """Read a ministry's or embassy's news list and log each new Saudi-related notice with its own link."""
    pages, kw, lang = LIST_SOURCES[cid]
    c = country(d, cid)
    found, ok_pages = {}, 0
    for page in pages:
        try:
            links = page_links(page)
        except Exception:
            continue
        if links:
            ok_pages += 1
        for href, text in links:
            path = urllib.parse.unquote(urllib.parse.urlparse(href).path)  # not the host: "mfa-riyadh.gov" is not news
            if len(text) < 12 or "#" in href or not re.search(kw, f"{text} {path}", re.I):
                continue
            if re.match(r"joint (statement|communiqu)", text, re.I):
                continue
            if not re.search(r"advis|warn|alert|caution|safety|security|travel|notice|urgent|imbau|waspada|hindari|tunda|рекоменд|воздерж|предупрежд|безопасн|избега|отлож|uyar|dikkat|güvenlik", text, re.I):
                continue  # general news (visits, cooperation, culture) is not travel advice
            found.setdefault(href, (any_date(f"{text} {href}"), text))
    if not ok_pages:
        raise ValueError("no page could be read")
    c["last_ok"] = now_iso()
    today = datetime.now(timezone.utc).date().isoformat()
    SNAP.mkdir(exist_ok=True)
    snap = SNAP / f"{cid}.txt"
    first = not snap.exists()
    seen = set() if first else set(snap.read_text(encoding="utf-8").split("\n"))
    snap.write_text("\n".join(sorted(seen | set(found))), encoding="utf-8")
    if first:
        return  # first run: remember what is already published, report only what appears after this
    for href, (day, text) in [(h, v) for h, v in found.items() if h not in seen][:10]:
        en = translate(text, lang) if lang else None
        wording = notice_wording(href, lang)  # the advice itself, so the card says what to do, not just a title
        if add_entry(c, {"stamp": f"{cid}-" + href, "date": day or today, "kind": "warn",
                         "tag": "Official statement" if cid == "tr" else "Official notice",
                         "title": (en or text)[:160], "text": wording or (text[:200] if en else ""), "url": href}):
            bump(c, day or today)
            c["detail"] = f"Latest notice, {datetime.fromisoformat(day or today):%d %b %Y}: {(en or text)[:160]}"


def main():
    d = json.loads(DATA.read_text(encoding="utf-8"))
    errors = []
    sources = (
        ("GOV.UK", update_uk),
        ("travel.state.gov", update_us),
        ("France Diplomatie", lambda x: watch(x, "fr", FR_URL, r"[Dd]ernière (?:mise à jour|actualisation) le\s*:?\s*([0-9]{1,2} \S+ [0-9]{4}|[0-9]{2}/[0-9]{2}/[0-9]{4})",
                                             notice_re=r"(?P<text>Date de mise à jour le : (?P<date>[0-9]{1,2} \S+ [0-9]{4}))")),
        ("Viaggiare Sicuri", lambda x: watch(x, "it", IT_URL, r"[Aa]ggiornat[oa] (?:il|al)\s*:?\s*([0-9]{1,2}[ /.]\S+[ /.][0-9]{2,4})",
                                             notice_re=r"(?P<date>[0-9]{2}\.[0-9]{2}\.[0-9]{4})\n(?P<text>ARABIA SAUDITA:[^\n]*)")),
        ("Exteriores Spain", lambda x: watch(x, "es", ES_URL, r"Vigentes a\s+([0-9]{1,2} de \S+ de [0-9]{4})",
                                             notice_re=r"(?P<text>Recomendaciones vigentes a (?P<date>[0-9]{1,2} de [^\n]+?))\n")),
        ("Spain translation", label_es_country),
        ("Russian Embassy", lambda x: watch(x, "ru", RU_URL)),
        ("Auswaertiges Amt", lambda x: (update_de(x), watch(x, "de", DE_URL, r"Stand\s*-\s*([0-9]{2}\.[0-9]{2}\.[0-9]{4})"))),
        ("US Embassy alerts", update_us_embassy),
        ("China Embassy", update_cn),
        ("India Embassy", update_in),
        ("Canada travel.gc.ca", lambda x: watch(x, "ca", CA_URL, r"Last updated:\s*([0-9]{1,2} \w+ 20\d\d)",
                                                notice_re=r"Latest updates:\s*(?P<text>[^\n]+)\n(?:[^\n]*\n){0,4}?Last updated:\s*(?P<date>[0-9]{1,2} \w+ 20\d\d)")),
        ("Malaysia Wisma Putra", lambda x: watch_list(x, "my")),
        ("Indonesia Kemlu", lambda x: watch_list(x, "id")),
        ("Turkey Embassy Riyadh", lambda x: watch_list(x, "tr")),
        ("Kazakhstan MFA", lambda x: watch_list(x, "kz")),
        ("Bangladesh Embassy Riyadh", lambda x: watch_list(x, "bd")),
        ("Uzbekistan MFA", lambda x: watch_list(x, "uz")),
        ("Advice in English", label_advice),
    )
    for name, fn in sources:
        try:
            fn(d)
        except Exception as exc:  # keep previous data if a source fails
            errors.append(f"{name}: {type(exc).__name__}: {exc}")
    errors += headline_check(d)
    d["errors"] = errors
    d["checked_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    DATA.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print("errors:", errors or "none")


if __name__ == "__main__":
    main()
