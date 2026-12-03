"""News headlines from SVT's open RSS feeds (no key needed): national + local (SVT Väst)."""
import logging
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
_cache = {}  # url -> (items, fetched_at)

# Round-ups and live pages that make poor headlines on their own.
SKIP_TITLES = ("nyheter från dagen", "just nu:", "live:", "senaste nytt")


@dataclass
class Headline:
    title: str
    summary: str
    published: datetime
    source: str  # "Sverige" / "Väst"


def _feed(url, source):
    hit = _cache.get(url)
    if hit and time.time() - hit[1] < CACHE_SECONDS:
        return hit[0]
    try:
        r = requests.get(url, headers=HEADERS, timeout=15)
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except Exception:
        if hit:  # keep showing the last headlines if SVT is briefly unreachable
            log.exception("news feed failed, using cached %s", url)
            return hit[0]
        raise
    items = []
    for it in root.iter("item"):
        title = " ".join((it.findtext("title") or "").split())
        if not title or title.lower().startswith(SKIP_TITLES):
            continue
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate")).astimezone(config.TZ)
        except Exception:
            pub = datetime.now(config.TZ)
        summary = " ".join((it.findtext("description") or "").split())
        items.append(Headline(title, summary, pub, source))
    _cache[url] = (items, time.time())
    return items


def fetch():
    """Newest national and local headlines, interleaved: [(Headline), ...] newest first per source."""
    national = _feed(config.NEWS_URL, "Sverige") if config.NEWS_URL else []
    local = _feed(config.NEWS_LOCAL_URL, config.NEWS_LOCAL_NAME) if config.NEWS_LOCAL_URL else []
    national = sorted(national, key=lambda h: h.published, reverse=True)[: config.NEWS_COUNT]
    local = sorted(local, key=lambda h: h.published, reverse=True)[: config.NEWS_LOCAL_COUNT]
    seen, out = set(), []
    for h in national + local:  # SVT sometimes runs the same story in both feeds
        if h.title.lower() not in seen:
            seen.add(h.title.lower())
            out.append(h)
    return out
