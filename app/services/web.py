"""Polite, SSRF-safe page fetching and a small robots-aware crawler. Only public web pages; never logs in or bypasses anything."""
import ipaddress
import re
import socket
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx

UA = "SocialMediaManagerResearchBot/0.1"
MAX_BYTES = 1_000_000


class FetchError(Exception):
    pass


def _check_url(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise FetchError("Only http(s) URLs are allowed")
    if u.port not in (None, 80, 443):
        raise FetchError("Non-standard ports are not allowed")
    try:
        infos = socket.getaddrinfo(u.hostname, None)
    except socket.gaierror:
        raise FetchError("Could not resolve host")
    for i in infos:
        if not ipaddress.ip_address(i[4][0]).is_global:  # private, loopback, link-local, reserved...
            raise FetchError("This address is not publicly reachable")
    # ponytail: checks DNS before connecting (small DNS-rebinding window); pin the resolved IP in a custom transport if this faces untrusted tenants


def _get(url: str) -> tuple[int, dict, bytes]:
    """One HTTP request, no redirects, body capped. The test seam."""
    try:
        with httpx.stream("GET", url, headers={"User-Agent": UA, "Accept": "text/html,text/plain"}, timeout=10, follow_redirects=False) as r:
            body = b""
            for chunk in r.iter_bytes():
                body += chunk
                if len(body) > MAX_BYTES:
                    break
            return r.status_code, dict(r.headers), body[:MAX_BYTES]
    except httpx.HTTPError as e:
        raise FetchError(f"Network error: {type(e).__name__}")


def fetch(url: str) -> tuple[str, str]:
    """Returns (final_url, text). Every redirect hop is re-validated."""
    for _ in range(4):
        _check_url(url)
        status, headers, body = _get(url)
        if status in (301, 302, 303, 307, 308) and "location" in {k.lower() for k in headers}:
            url = urljoin(url, next(v for k, v in headers.items() if k.lower() == "location"))
            continue
        if status >= 400:
            raise FetchError(f"Site returned {status}")
        ctype = next((v for k, v in headers.items() if k.lower() == "content-type"), "text/html")
        if "html" not in ctype and "text" not in ctype:
            raise FetchError("Not an HTML page")
        return url, body.decode("utf-8", errors="replace")
    raise FetchError("Too many redirects")


def robots_allows(url: str) -> bool:
    u = urlparse(url)
    try:
        _check_url(f"{u.scheme}://{u.netloc}/robots.txt")
        status, _, body = _get(f"{u.scheme}://{u.netloc}/robots.txt")
    except FetchError:
        return False  # can't confirm permission -> don't crawl
    if status >= 500:
        return False
    if status >= 400:
        return True
    rp = RobotFileParser()
    rp.parse(body.decode("utf-8", errors="replace").splitlines())
    return rp.can_fetch(UA, url)


@dataclass
class Page:
    url: str
    title: str = ""
    description: str = ""
    text: str = ""
    links: list[tuple[str, str]] = field(default_factory=list)  # (absolute url, anchor text)


class _Extract(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe"}

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.page, self._skip, self._in_title, self._href, self._anchor = base, Page(base), 0, False, None, []
        self._chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in self.SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag == "meta" and (a.get("name") or a.get("property") or "").lower() in ("description", "og:description") and not self.page.description:
            self.page.description = (a.get("content") or "").strip()
        elif tag == "a" and a.get("href"):
            self._href, self._anchor = urljoin(self.base, a["href"]), []

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag == "a" and self._href:
            self.page.links.append((self._href, " ".join(self._anchor).strip()))
            self._href = None

    def handle_data(self, data):
        t = data.strip()
        if not t or self._skip:
            return
        if self._in_title:
            self.page.title += t
        else:
            self._chunks.append(t)
            if self._href:
                self._anchor.append(t)

    def result(self) -> Page:
        self.page.text = re.sub(r"\s+", " ", " ".join(self._chunks))
        return self.page


def extract(html: str, url: str) -> Page:
    p = _Extract(url)
    p.feed(html)
    return p.result()


_PRIORITY = ["about", "service", "product", "solution", "pricing", "feature", "what-we-do", "company", "case-stud", "work", "blog", "news", "insight", "resource"]


def crawl(site: str, max_pages: int = 5, text_limit: int = 6000) -> tuple[list[Page], list[str]]:
    """Homepage plus the most informative internal pages. Returns (pages, urls skipped because robots.txt disallows them)."""
    skipped: list[str] = []
    if not robots_allows(site):
        raise FetchError("This site's robots.txt does not allow automated access")
    url, html = fetch(site)
    home = extract(html, url)
    host = urlparse(url).netloc.removeprefix("www.")
    pages, seen = [home], {url.rstrip("/")}
    scored: list[tuple[int, str]] = []
    for link, _ in home.links:
        u = urlparse(link)
        if u.netloc.removeprefix("www.") != host or u.scheme not in ("http", "https"):
            continue
        clean = f"{u.scheme}://{u.netloc}{u.path}".rstrip("/")
        if clean in seen or re.search(r"\.(pdf|jpe?g|png|gif|zip|mp4|svg)$", clean, re.I):
            continue
        seen.add(clean)
        path = u.path.lower()
        rank = next((i for i, k in enumerate(_PRIORITY) if k in path), None)
        if rank is not None and path.count("/") <= 2:  # top-level sections, not individual articles
            scored.append((rank, clean))
    for _, clean in sorted(scored)[: max_pages - 1]:
        if not robots_allows(clean):
            skipped.append(clean)
            continue
        try:
            u2, h2 = fetch(clean)
            pages.append(extract(h2, u2))
        except FetchError:
            continue
    for p in pages:
        p.text = p.text[:text_limit]
    return pages, skipped
