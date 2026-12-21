import pytest

from app.services import web
from app.services.errors import ApiError
from app.services.profile_urls import normalize_website, parse_profile


@pytest.mark.parametrize("raw,expected", [
    ("https://www.instagram.com/Nike/", ("instagram", "nike", "https://www.instagram.com/nike/")),
    ("instagram.com/nike?hl=en", ("instagram", "nike", "https://www.instagram.com/nike/")),
    ("@nike", ("instagram", "nike", "https://www.instagram.com/nike/")),
    ("nike", ("instagram", "nike", "https://www.instagram.com/nike/")),
    ("@john.doe", ("instagram", "john.doe", "https://www.instagram.com/john.doe/")),
    ("https://m.facebook.com/NikeFootball", ("facebook", "NikeFootball", "https://www.facebook.com/NikeFootball")),
    ("https://www.linkedin.com/company/nike/posts/", ("linkedin", "nike", "https://www.linkedin.com/company/nike/")),
    ("https://www.youtube.com/@nike", ("youtube", "@nike", "https://www.youtube.com/@nike")),
    ("https://www.tiktok.com/@nike", ("tiktok", "nike", "https://www.tiktok.com/@nike")),
])
def test_parse_profile(raw, expected):
    assert parse_profile(raw) == expected


@pytest.mark.parametrize("bad", ["", "https://www.instagram.com/p/ABC123/", "https://example.com/nike", "https://www.linkedin.com/in/someone", "john.doe"])
def test_parse_profile_rejects(bad):
    with pytest.raises(ApiError):
        parse_profile(bad)


def test_normalize_website():
    assert normalize_website("Example.com/") == "https://Example.com"
    assert normalize_website("") == ""
    with pytest.raises(ApiError):
        normalize_website("ftp://x.com")
    with pytest.raises(ApiError):
        normalize_website("localhost")


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://localhost/admin", "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/", "http://[::1]/", "file:///etc/passwd", "http://example.com:8080/"])
def test_fetch_blocks_internal_targets(url):
    with pytest.raises(web.FetchError):
        web.fetch(url)


def test_redirect_to_internal_address_is_blocked(monkeypatch):
    monkeypatch.setattr(web, "_check_url", lambda u: web._check_url.__wrapped__(u) if False else (_ for _ in ()).throw(web.FetchError("blocked")) if "127.0.0.1" in u else None)
    monkeypatch.setattr(web, "_get", lambda u: (302, {"Location": "http://127.0.0.1/secret"}, b""))
    with pytest.raises(web.FetchError):
        web.fetch("https://public.example/")


SITE = {
    "https://acme.test": '<html><head><title>Acme</title><meta name="description" content="We make anvils"></head><body><nav><a href="/about">About</a><a href="/blog/post-1">Post</a><a href="/products">Products</a><a href="/private">Private</a><a href="https://other.test/about">ext</a></nav><h1>Anvils for everyone</h1><script>evil()</script></body></html>',
    "https://acme.test/about": "<html><title>About</title><body>Founded in 1950 for roadrunner hunters.</body></html>",
    "https://acme.test/products": "<html><title>Products</title><body>Anvil Pro. Anvil Lite.</body></html>",
}


@pytest.fixture
def fake_site(monkeypatch):
    fetched = []
    monkeypatch.setattr(web, "_check_url", lambda u: None)

    def get(u):
        fetched.append(u)
        if u.endswith("/robots.txt"):
            return 200, {}, b"User-agent: *\nDisallow: /products\n"
        key = u.rstrip("/")
        return (200, {"content-type": "text/html"}, SITE[key].encode()) if key in SITE else (404, {}, b"")

    monkeypatch.setattr(web, "_get", get)
    return fetched


def test_crawl_picks_pages_extracts_text_and_respects_robots(fake_site):
    pages, skipped = web.crawl("https://acme.test")
    urls = [p.url.rstrip("/") for p in pages]
    assert urls[0] == "https://acme.test" and "https://acme.test/about" in urls 
    assert "https://acme.test/products" in skipped and "https://acme.test/products" not in fake_site
    home = pages[0]
    assert home.description == "We make anvils" and "Anvils for everyone" in home.text and "evil()" not in home.text
    assert not any("other.test" in u for u in fake_site)  # no off-site crawling


def test_crawl_refuses_when_robots_disallows_everything(monkeypatch):
    monkeypatch.setattr(web, "_check_url", lambda u: None)
    monkeypatch.setattr(web, "_get", lambda u: (200, {}, b"User-agent: *\nDisallow: /\n"))
    with pytest.raises(web.FetchError, match="robots.txt"):
        web.crawl("https://closed.test")
