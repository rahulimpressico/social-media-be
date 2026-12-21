"""Recent headlines from Google News RSS (no key needed). The host is fixed, only the search text varies, so nothing user-supplied can redirect the request.
Failures return [] on purpose: live context is a bonus, never a reason for a Studio request to fail."""
import logging
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

log = logging.getLogger(__name__)
FEED = "https://news.google.com/rss/search"
MAX_BYTES = 1_000_000


def headlines(query: str, *, country: str = "IN", lang: str = "en", limit: int = 8) -> list[dict]:
    q = re.sub(r"\s+", " ", query).strip()[:120]
    if not q:
        return []
    try:
        r = httpx.get(f"{FEED}?q={quote_plus(q)}&hl={lang}-{country}&gl={country}&ceid={country}:{lang}", headers={"User-Agent": "SocialGraph/1.0"}, timeout=8, follow_redirects=True)
        if r.status_code != 200 or len(r.content) > MAX_BYTES:
            return []
        out = []
        for it in ET.fromstring(r.content).iterfind("./channel/item"):
            source = (it.findtext("source") or "").strip()
            title = (it.findtext("title") or "").strip()
            if source and title.endswith(f" - {source}"):
                title = title[: -len(source) - 3]
            if title:
                out.append({"title": title[:200], "source": source[:80], "date": (it.findtext("pubDate") or "")[:31], "url": (it.findtext("link") or "")[:500]})
            if len(out) >= limit:
                break
        return out
    except Exception as e:  # network error, bad XML, anything: carry on without news
        log.info("news fetch skipped: %s", type(e).__name__)
        return []
