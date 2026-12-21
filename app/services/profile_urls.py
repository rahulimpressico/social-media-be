"""Turn whatever a user pastes (URL or @handle) into (platform, handle, canonical_url)."""
import re
from urllib.parse import urlparse

from app.services.errors import ApiError

_HANDLE = r"[A-Za-z0-9._]{1,60}"
# host suffix -> (platform, regex over the path that captures the handle, canonical URL template)
_RULES = [
    ("instagram.com", "instagram", rf"^/(?!p/|reel/|reels/|tv/|stories/|explore/|accounts/)({_HANDLE})/?", "https://www.instagram.com/{h}/"),
    ("facebook.com", "facebook", r"^/(?!profile\.php|watch|groups|events|marketplace|share|sharer)([A-Za-z0-9.\-]{3,80})/?", "https://www.facebook.com/{h}"),
    ("fb.com", "facebook", r"^/([A-Za-z0-9.\-]{3,80})/?", "https://www.facebook.com/{h}"),
    ("linkedin.com", "linkedin", r"^/company/([A-Za-z0-9\-_%]{1,100})/?", "https://www.linkedin.com/company/{h}/"),
    ("tiktok.com", "tiktok", rf"^/@({_HANDLE})/?", "https://www.tiktok.com/@{h}"),
    ("youtube.com", "youtube", r"^/(@[A-Za-z0-9._\-]{3,60}|channel/UC[A-Za-z0-9_\-]{22}|c/[A-Za-z0-9._\-]+|user/[A-Za-z0-9._\-]+)/?", "https://www.youtube.com/{h}"),
]


def parse_profile(raw: str) -> tuple[str, str, str]:
    """Returns (platform, handle, canonical_url). A bare username is treated as Instagram (use @name if it contains dots)."""
    s = raw.strip()
    if not s:
        raise ApiError(422, "invalid_profile", "Empty profile")
    # "@name" (or a dot-free word) is an Instagram username; anything with a dot is parsed as a domain/URL
    if re.fullmatch(rf"@{_HANDLE}", s) or re.fullmatch(r"[A-Za-z0-9_]{1,60}", s):
        h = s.lstrip("@").lower()
        return "instagram", h, f"https://www.instagram.com/{h}/"
    u = urlparse(s if "://" in s else f"https://{s}")
    host = (u.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    for suffix, platform, rx, tmpl in _RULES:
        if host == suffix or host.endswith("." + suffix):
            m = re.match(rx, u.path)
            if not m:
                raise ApiError(422, "invalid_profile", f"Couldn't find a {platform} profile in '{raw}'. Paste the profile or page URL, not a post link.")
            h = m.group(1)
            if platform == "instagram":
                h = h.lower()
            canon = tmpl.format(h=h)
            if platform == "youtube":
                return platform, h, canon
            return platform, h.lstrip("@") if platform == "tiktok" else h, canon
    raise ApiError(422, "unsupported_platform", f"'{raw}' isn't an Instagram, Facebook, LinkedIn, YouTube or TikTok profile")


def normalize_website(raw: str) -> str:
    s = raw.strip()
    if not s:
        return ""
    u = urlparse(s if "://" in s else f"https://{s}")
    if u.scheme not in ("http", "https") or not u.hostname or "." not in u.hostname:
        raise ApiError(422, "invalid_website", f"'{raw}' isn't a valid website address")
    return f"{u.scheme}://{u.netloc}{u.path.rstrip('/')}"
