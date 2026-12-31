#!/usr/bin/env python3
"""Notify (via ntfy.sh push) when new listings appear on dab-lejerbo.dk.

Setup:
  pip install requests playwright && playwright install --with-deps chromium
  export NTFY_TOPIC=some-long-random-topic-name   # install the ntfy app, subscribe to it
  python lejerbo_watch.py                         # first run just records current listings
"""
import hashlib, json, os, re, sys
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

import requests

URL = "https://dab-lejerbo.dk/boligsoegende/tidsbegraensede-boliger/"
STATE = Path(os.environ.get("STATE_FILE", Path(__file__).with_name("seen.json")))
TOPIC = os.environ.get("NTFY_TOPIC", "")
# Only notify for Greater Copenhagen by default. Override with env FILTER (comma-separated
# place names; FILTER="" means notify for everything) and FILTER_ZIPS (e.g. "1000-2999,3400-3520,4100-4100").
DEFAULT_PLACES = (
    "København,Frederiksberg,Valby,Vanløse,Brønshøj,Husum,Amager,Nordvest,Nørrebro,Østerbro,Vesterbro,"
    "Ishøj,Brøndby,Albertslund,Glostrup,Herlev,Ballerup,Måløv,Rødovre,Hvidovre,Avedøre,Vallensbæk,"
    "Taastrup,Hedehusene,Greve,Lyngby,Virum,Bagsværd,Søborg,Gladsaxe,Buddinge,Værløse,Farum,Birkerød,"
    "Holte,Hørsholm,Allerød,Hillerød,Rungsted,Nærum,Charlottenlund,Gentofte,Hellerup,Klampenborg,"
    "Skovlunde,Dragør,Tårnby,Kastrup,Humlebæk,Fredensborg,Kokkedal,Nivå,Bagsvaerd,Ringsted"
)
FILTER = [x.strip().lower() for x in os.environ.get("FILTER", DEFAULT_PLACES).split(",") if x.strip()]
ZIPS = []
for part in os.environ.get("FILTER_ZIPS", "1000-2999,3400-3520,4100-4100").split(","):
    if "-" in part:
        a, b = part.split("-", 1)
        ZIPS.append((int(a), int(b)))


def wanted(text):
    """True if the listing is in the wanted area (by place name or by a postcode like '2635 Ishøj')."""
    if not FILTER:
        return True
    low = text.lower()
    if any(f in low for f in FILTER):
        return True
    for m in re.finditer(r"\b(\d{4}) [A-ZÆØÅ][a-zæøå]", text):
        z = int(m.group(1))
        if any(a <= z <= b for a, b in ZIPS):
            return True
    return False


PERIOD = re.compile(r"udlejningsperiode|periode\s*:|^udlejes\s*\d|^udlejes\s+nu")


class Lines(HTMLParser):
    """Flatten HTML into text lines (tags AND newlines split lines); headings get '# '."""
    def __init__(self):
        super().__init__()
        self.lines, self.buf, self.head, self.skip = [], "", False, 0

    def flush(self):
        t = re.sub(r"\s+", " ", self.buf).strip()
        if t:
            self.lines.append(("# " if self.head else "") + t)
        self.buf = ""

    def handle_starttag(self, tag, a):
        if tag in ("script", "style", "template"):
            self.skip += 1
        self.flush()
        if tag in ("h1", "h2", "h3", "h4"):
            self.head = True

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template"):
            self.skip -= 1
        self.flush()
        if tag in ("h1", "h2", "h3", "h4"):
            self.head = False

    def handle_data(self, d):
        if self.skip:
            return
        parts = d.split("\n")
        for i, part in enumerate(parts):
            self.buf += part
            if i < len(parts) - 1:
                self.flush()


def parse(html):
    html = html.replace("\xa0", " ").replace("&nbsp;", " ")
    p = Lines()
    p.feed(html)
    p.flush()
    listings, dept, block = {}, "", []
    for ln in p.lines:
        low = ln.lower()
        if ln.startswith("# "):
            dept, block = ln[2:], []
        elif low.startswith("læs mere"):
            block = []
        elif PERIOD.search(low):
            if any("husleje" in b.lower() for b in block):
                text = " | ".join(block + [ln])
                key = hashlib.sha1(f"{dept}|{text}".encode()).hexdigest()
                listings[key] = f"{dept}: {text}"
            block = []
        else:
            block.append(ln)
    return listings


def flat_text(html):
    html = re.sub(r"(?is)<(script|style|template)\b.*?</\1>", " ", html)
    text = unescape(re.sub(r"<[^>]+>", " ", html)).replace("\xa0", " ")
    return re.sub(r"\s+", " ", text).strip()


def parse_fallback(html):
    """Structure-free backup: one listing per 'Husleje' (rent) occurrence."""
    text = flat_text(html)
    hits = [m.start() for m in re.finditer(r"Husleje", text)]
    out = {}
    for n, s in enumerate(hits):
        end = hits[n + 1] if n + 1 < len(hits) else len(text)
        after = text[s:min(end, s + 250)]
        m = re.search(r"(?i)udlejningsperiode|periode|udlejes", after)
        if m:
            after = after[:m.end() + 60]
        before = text[max(0, s - 45):s]
        key = hashlib.sha1(re.sub(r"\W+", "", before + after).encode()).hexdigest()
        out[key] = f"{before}{after}"
    return out


def diagnose(html):
    low = html.lower()
    counts = (f"raw html: husleje={low.count('husleje')}, "
              f"udlejningsperiode={low.count('udlejningsperiode')}, h3={low.count('<h3')}")
    print(counts)
    i = low.find("husleje")
    if i >= 0:
        print("around first Husleje:", repr(html[max(0, i - 300):i + 300]))
    return counts


def notify(title, body):
    if not TOPIC:
        print(title, body, sep="\n")
        return
    requests.post(f"https://ntfy.sh/{TOPIC}", data=body.encode("utf-8"),
                  headers={"Title": title, "Click": URL, "Priority": "high"}, timeout=20)


def render(url):
    """Load the page in a real headless browser so JavaScript-loaded listings appear."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(locale="da-DK")
        seen_urls = []
        page.on("response", lambda resp: seen_urls.append(
            f"{resp.status} {resp.request.resource_type} {resp.url[:140]}")
            if resp.request.resource_type in ("xhr", "fetch", "document") else None)
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_function("document.body.innerText.includes('Husleje')", timeout=40000)
        except Exception:
            print("no 'Husleje' text appeared within 30s")
        html = "\n".join(f.content() for f in page.frames)
        browser.close()
    print("network calls seen:")
    for u in seen_urls[:15]:
        print("  ", u)
    return html


def with_retries(fn, what, attempts=3):
    """Run fn(); on a temporary error wait a few seconds and try again."""
    import time
    for i in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            print(f"{what}: attempt {i}/{attempts} failed: {type(e).__name__}: {str(e)[:200]}")
            if i == attempts:
                raise
            time.sleep(5)


def fetch_plain():
    r = requests.get(URL, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept-Language": "da-DK,da;q=0.9,en;q=0.5",
    })
    r.encoding = "utf-8"
    r.raise_for_status()
    return r


def main():
    r = with_retries(fetch_plain, "plain download")
    print("HTTP", r.status_code, "bytes:", len(r.text))

    html = r.text
    current = parse(html)
    print("listings found (plain download):", len(current))
    if not current and "husleje" not in html.lower():
        print("listings are not in the plain download -> rendering with a browser")
        html = with_retries(lambda: render(URL), "browser render")
        print("rendered bytes:", len(html))
        current = parse(html)
        print("listings found (rendered, line parser):", len(current))
    if not current:
        current = parse_fallback(html)
        print("listings found (fallback parser):", len(current))
    if not current:  # page layout changed or fetch broken: don't wipe state
        counts = diagnose(html)
        notify("Lejerbo watcher: parse failed",
               f"0 listings. HTTP {r.status_code}, {len(html)} bytes. {counts}")
        sys.exit(1)

    first = not STATE.exists()
    seen = set(json.loads(STATE.read_text())) if not first else set()
    new = {k: v for k, v in current.items() if k not in seen}
    STATE.write_text(json.dumps(sorted(current)))

    if first:
        notify("Lejerbo watcher started", f"Tracking {len(current)} current listings.")
        return
    new = {k: v for k, v in new.items() if wanted(v)}
    for text in new.values():
        notify("New Lejerbo listing", text[:900])


if __name__ == "__main__":
    main()
