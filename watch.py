#!/usr/bin/env python3
"""Watch official UP govt notice pages and send NEW links to Telegram.

Alerts only. It never publishes anything to the website.
Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID  (set as GitHub Actions secrets)
Flags: --dry-run  print instead of sending, do not save state
"""
import hashlib
import html
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin, urldefrag

import requests
from bs4 import BeautifulSoup

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "sources.json")
STATE = os.path.join(HERE, "seen.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
MAX_NEW_PER_SOURCE = 15      # flood guard
FAIL_ALERT_AFTER = 8         # consecutive failures (8 x 15 min = 2 h)
IST = timezone(timedelta(hours=5, minutes=30))
DRY = "--dry-run" in sys.argv


def load(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def extract(page_html, base_url, keywords):
    """Return {link_id: (text, url)} for links that look like notices."""
    soup = BeautifulSoup(page_html, "html.parser")
    found = {}
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        url, _ = urldefrag(urljoin(base_url, href))
        text = " ".join(a.get_text(" ", strip=True).split())
        hay = (text + " " + url).lower()
        is_pdf = url.lower().split("?")[0].endswith(".pdf")
        if not (is_pdf or any(k.lower() in hay for k in keywords)):
            continue
        if len(text) < 4 and not is_pdf:
            continue
        lid = hashlib.sha1(url.encode()).hexdigest()[:16]
        found[lid] = (text or url.rsplit("/", 1)[-1], url)
    return found


def send(token, chat_id, text):
    if DRY:
        print("--- TELEGRAM (dry run) ---\n" + text + "\n")
        return True
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=30,
    )
    if r.status_code != 200:
        print(f"telegram error {r.status_code}: {r.text[:200]}", file=sys.stderr)
        return False
    return True


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "")
    if not DRY and not (token and chat_id):
        sys.exit("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")

    cfg = load(CONFIG, {})
    keywords = cfg.get("keywords", [])
    state = load(STATE, {})
    now = datetime.now(IST).strftime("%d %b %H:%M IST")
    sess = requests.Session()
    sess.headers["User-Agent"] = UA

    if os.environ.get("TEST_PING") == "1":
        ok = send(token, chat_id, f"✅ UP notice watcher test ({now}). Telegram works.")
        print("test ping sent" if ok else "test ping FAILED")
        probe = []
        for u in ("https://upsssc.gov.in/", "https://upessc.up.nic.in/"):
            for ver in (True, False):
                try:
                    rr = sess.get(u, timeout=25, verify=ver)
                    probe.append(f"{u} verify={ver}: HTTP {rr.status_code}, {len(rr.text)} bytes")
                    break
                except Exception as e:  # noqa: BLE001
                    probe.append(f"{u} verify={ver}: {type(e).__name__}: {str(e)[:120]}")
        send(token, chat_id, "Probe:\n" + html.escape("\n".join(probe)))

    for src in cfg.get("sources", []):
        name, url = src["name"], src["url"]
        st = state.setdefault(url, {"seen": {}, "fails": 0, "alerted": False})
        try:
            r = sess.get(url, timeout=40, verify=src.get("verify", True))
            r.raise_for_status()
            r.encoding = r.apparent_encoding if r.encoding in (None, "ISO-8859-1") else r.encoding
            links = extract(r.text, url, keywords)
            if not links:
                raise ValueError("no notice links found (layout change or block?)")
        except Exception as e:  # noqa: BLE001
            st["fails"] += 1
            print(f"[{name}] fetch failed ({st['fails']}): {e}", file=sys.stderr)
            if st["fails"] >= FAIL_ALERT_AFTER and not st["alerted"]:
                send(token, chat_id,
                     f"⚠️ <b>{html.escape(name)}</b> not readable for "
                     f"{st['fails']} runs.\n{html.escape(str(e)[:150])}\n"
                     f"Check manually: {html.escape(url)}")
                st["alerted"] = True
            continue

        st["fails"], st["alerted"] = 0, False
        first_run = not st["seen"]
        new = {k: v for k, v in links.items() if k not in st["seen"]}
        for k, v in links.items():
            st["seen"].setdefault(k, int(time.time()))

        if first_run:
            print(f"[{name}] seeded {len(links)} links, no alert")
            continue
        if not new:
            print(f"[{name}] nothing new")
            continue

        items = list(new.values())[:MAX_NEW_PER_SOURCE]
        lines = [f"🆕 <b>{html.escape(name)}</b>: {len(new)} new on official site ({now})"]
        for text, link in items:
            lines.append(f"• {html.escape(text[:140])}\n  {html.escape(link)}")
        if len(new) > len(items):
            lines.append(f"…and {len(new) - len(items)} more: {html.escape(url)}")
        lines.append("\nUnverified link alert. Verify before posting.")
        send(token, chat_id, "\n".join(lines))

    if not DRY:
        with open(STATE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)


if __name__ == "__main__":
    main()
