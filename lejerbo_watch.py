#!/usr/bin/env python3
"""Notify (via ntfy.sh push) when new listings appear on dab-lejerbo.dk.

Setup:
  pip install requests
  export NTFY_TOPIC=some-long-random-topic-name   # install the ntfy app, subscribe to it
  python lejerbo_watch.py                         # first run just records current listings
"""
import hashlib, json, os, re, sys
from html.parser import HTMLParser
from pathlib import Path

import requests

URL = "https://dab-lejerbo.dk/boligsoegende/tidsbegraensede-boliger/"
STATE = Path(os.environ.get("STATE_FILE", Path(__file__).with_name("seen.json")))
TOPIC = os.environ.get("NTFY_TOPIC", "")
# Optional: only notify if the listing text contains one of these (case-insensitive).
# Example: ["Hillerød", "Glostrup", "Virum"]. Empty = notify for everything.
FILTER = [s.strip().lower() for s in os.environ.get("FILTER", "").split(",") if s.strip()]


PERIOD = re.compile(r"udlejningsperiode|periode\s*:|^udlejes\s*\d|^udlejes\s+nu")


class Lines(HTMLParser):
    """Flatten HTML into text lines; headings are prefixed with '#'."""
    def __init__(self):
        super().__init__()
        self.lines, self.buf, self.head, self.skip = [], "", False, 0

    def flush(self):
        t = re.sub(r"\s+", " ", self.buf).strip()
        if t:
            self.lines.append(("# " if self.head else "") + t)
        self.buf = ""

    def handle_starttag(self, tag, a):
        if tag in ("script", "style"):
            self.skip += 1
        self.flush()
        if tag in ("h1", "h2", "h3", "h4"):
            self.head = True

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
        self.flush()
        if tag in ("h1", "h2", "h3", "h4"):
            self.head = False

    def handle_data(self, d):
        if not self.skip:
            self.buf += d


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


def notify(title, body):
    if not TOPIC:
        print(title, body, sep="\n")
        return
    requests.post(f"https://ntfy.sh/{TOPIC}", data=body.encode("utf-8"),
                  headers={"Title": title, "Click": URL, "Priority": "high"}, timeout=20)


def main():
    r = requests.get(URL, timeout=30, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
        "Accept-Language": "da-DK,da;q=0.9,en;q=0.5",
    })
    r.encoding = "utf-8"
    print("HTTP", r.status_code, "bytes:", len(r.text))
    r.raise_for_status()
    current = parse(r.text)
    print("listings found:", len(current))
    if not current:  # page layout changed or fetch broken: don't wipe state
        snippet = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))[:300]
        print("page text starts:", snippet)
        notify("Lejerbo watcher: parse failed",
               f"0 listings. HTTP {r.status_code}, {len(r.text)} bytes. Page starts: {snippet}")
        sys.exit(1)

    first = not STATE.exists()
    seen = set(json.loads(STATE.read_text())) if not first else set()
    new = {k: v for k, v in current.items() if k not in seen}
    STATE.write_text(json.dumps(sorted(current)))

    if first:
        notify("Lejerbo watcher started", f"Tracking {len(current)} current listings.")
        return
    new = {k: v for k, v in new.items() if not FILTER or any(f in v.lower() for f in FILTER)}
    for text in new.values():
        notify("New Lejerbo listing", text[:900])


if __name__ == "__main__":
    main()
