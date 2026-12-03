"""News headlines from open RSS/Atom feeds (no key needed): national + local.

Each slot lists feeds in order of preference; the first one that answers is used.
SVT refuses some cloud servers (403), so Sveriges Radio (Ekot / P4 Göteborg),
whose open feeds are meant for apps, is the fallback.
"""
import html
import logging
import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from email.utils import parsedate_to_datetime

import requests

from . import config

log = logging.getLogger(__name__)

HEADERS = {"User-Agent": "home-dash-kindle/1.0 (personal e-ink dashboard)"}
CACHE_SECONDS = 10 * 60
ATOM = "{http://www.w3.org/2005/Atom}"
_cache = {}  # url -> (items, fetched_at)
status = {}  # url -> "ok" / error text, shown on /status

# Round-ups and live pages that make poor headlines on their own.
SKIP_TITLES = ("nyheter från dagen", "just nu:", "live:", "senaste nytt")


@dataclass
class Headline:
    title: str
    summary: str
    published: datetime
    source: str  # "Sverige" / "Väst"


def _text(s):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", s or "")).split())


def _time(s):
    if not s:
        return datetime.now(config.TZ)
    try:
        return parsedate_to_datetime(s).astimezone(config.TZ)  # RSS
    except (TypeError, ValueError):
        return datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(config.TZ)  # Atom


def _parse(content, source):
    root = ET.fromstring(content)
    raw = []
    for it in root.iter("item"):  # RSS
        raw.append((it.findtext("title"), it.findtext("description"), it.findtext("pubDate")))
    for it in root.iter(ATOM + "entry"):  # Atom (Sveriges Radio)
        raw.append((it.findtext(ATOM + "title"), it.findtext(ATOM + "summary"),
                    it.findtext(ATOM + "published") or it.findtext(ATOM + "updated")))
    out = []
    for title, summary, when in raw:
        title = _text(title)
        if not title or title.lower().startswith(SKIP_TITLES):
            continue
        try:
            pub = _time(when)
        except Exception:
            pub = datetime.now(config.TZ)
        out.append(Headline(title, _text(summary), pub, source))
    return out


def _feed(url, source):
    hit = _cache.get(url)
    if hit and time.time() - hit[1] < CACHE_SECONDS:
        return hit[0]
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        items = _parse(r.content, source)
        status[url] = "ok"
    except Exception as e:
        status[url] = str(e)[:150]
        raise
    _cache[url] = (items, time.time())
    return items


def _first_working(urls, source):
    """Headlines from the first feed that answers: (items, url or None, last error)."""
    err = None
    for url in urls:
        try:
            return _feed(url, source), url, None
        except Exception as e:
            err = e
            log.warning("news feed %s failed: %s", url, e)
    for url in urls:  # all down: keep showing the last headlines we had
        hit = _cache.get(url)
        if hit:
            return hit[0], url, None
    return [], None, err


def _name(url):
    if not url:
        return ""
    if "svt.se" in url:
        return "SVT"
    if "sr.se" in url:
        return "Sveriges Radio"
    host = url.split("/")[2]
    return host[4:] if host.startswith("www.") else host


def fetch():
    """([Headline], source names): newest national ones, then local ones. Raises if every feed fails."""
    national, n_url, n_err = _first_working(config.NEWS_URLS, "Sverige")
    local, l_url, l_err = _first_working(config.NEWS_LOCAL_URLS, config.NEWS_LOCAL_NAME)
    if not national and not local and (n_err or l_err):
        raise n_err or l_err
    national = sorted(national, key=lambda h: h.published, reverse=True)[: config.NEWS_COUNT]
    local = sorted(local, key=lambda h: h.published, reverse=True)[: config.NEWS_LOCAL_COUNT]
    seen, out = set(), []
    for h in national + local:  # the same story sometimes runs in both feeds
        if h.title.lower() not in seen:
            seen.add(h.title.lower())
            out.append(h)
    names = []
    for n in (_name(n_url), _name(l_url)):
        if n and n not in names:
            names.append(n)
    return out, " / ".join(names)
