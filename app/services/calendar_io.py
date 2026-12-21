"""Excel <-> calendar entries. Pure parsing/formatting, no AI and no database."""
import io
import re
from datetime import date, datetime, time, timedelta

from openpyxl import Workbook, load_workbook

PLATFORMS = ("instagram", "facebook", "linkedin", "youtube", "tiktok", "x", "pinterest", "other")
POST_TYPES = ("reel", "carousel", "image", "story", "video", "text")
STATUSES = ("draft", "in_production", "in_review", "approved", "planned", "done")

# field key -> (label, header aliases used for auto-mapping)
FIELDS: dict[str, tuple[str, list[str]]] = {
    "date": ("Date", ["date", "post date", "publish date", "publishing date", "scheduled date"]),
    "post_type": ("Post type", ["post type", "type", "format", "content type", "content format"]),
    "platforms": ("Platform", ["platform", "platforms", "channel", "channels"]),
    "time": ("Publishing time", ["publishing time", "publish time", "post time", "time", "posting time"]),
    "hook": ("Opening line / Hook", ["opening line hook", "opening line", "hook", "headline", "title"]),
    "description": ("Content description", ["content description", "description", "content", "what to say", "idea", "concept"]),
    "caption": ("Caption / CTA", ["caption cta", "caption", "cta", "copy", "post copy"]),
    "hashtags": ("Hashtags", ["hashtags", "hash tags", "tags"]),
    "objective": ("Purpose / Objective", ["purpose objective", "purpose", "objective", "goal"]),
    "creative_direction": ("Creative direction", ["creative direction", "creative", "visual direction", "visuals", "design notes"]),
    "status": ("Status", ["status", "progress", "stage"]),
}
EXPORT_HEADERS = ["Post ID", "Date", "Day", "Post Type", "Platform", "Publishing Time", "Opening Line / Hook", "Content Description", "Caption / CTA", "Hashtags", "Purpose / Objective", "Creative Direction", "Media", "Status"]

_PLAT = {"ig": "instagram", "insta": "instagram", "instagram": "instagram", "fb": "facebook", "facebook": "facebook", "li": "linkedin", "linkedin": "linkedin",
         "yt": "youtube", "youtube": "youtube", "tt": "tiktok", "tiktok": "tiktok", "x": "x", "twitter": "x", "pinterest": "pinterest"}
_TYPE = {"reel": "reel", "reels": "reel", "carousel": "carousel", "carousels": "carousel", "image": "image", "images": "image", "photo": "image", "static": "image", "post": "image",
         "story": "story", "stories": "story", "video": "video", "videos": "video", "text": "text", "text post": "text"}
_STATUS = {"draft": "draft", "idea": "draft", "todo": "draft", "to do": "draft", "not started": "draft", "pending": "draft",
           "in production": "in_production", "in progress": "in_production", "wip": "in_production", "producing": "in_production", "in_production": "in_production",
           "in review": "in_review", "review": "in_review", "awaiting approval": "in_review", "in_review": "in_review",
           "approved": "approved", "ready": "approved", "planned": "planned", "scheduled": "planned",
           "done": "done", "posted": "done", "published": "done", "complete": "done", "completed": "done"}
_NORM = re.compile(r"[^a-z0-9]+")
norm = lambda s: _NORM.sub(" ", str(s or "").lower()).strip()  # noqa: E731


def safe(v):
    """Stop spreadsheet formula injection: text that starts like a formula is stored as literal text."""
    return "'" + v if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v


# ---------- reading ----------
def open_sheet(data: bytes, sheet: str | None = None):
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    names = wb.sheetnames
    name = sheet if sheet in names else next((n for n in names if n.lower() != "guide"), names[0])
    return names, name, [list(r) for r in wb[name].iter_rows(values_only=True)]


def detect_header_row(rows: list[list]) -> int:
    """0-based index of the header row: first of the top 10 rows that matches several known column names."""
    known = {a for _, al in FIELDS.values() for a in al}
    for i, r in enumerate(rows[:10]):
        if sum(1 for c in r if norm(c) in known) >= 2:
            return i
    return 0


def suggest_mapping(headers: list) -> dict[str, int | None]:
    """field -> column index. Exact alias match first, then 'header contains alias'."""
    out: dict[str, int | None] = {}
    used: set[int] = set()
    hs = [norm(h) for h in headers]
    for key, (_, aliases) in FIELDS.items():
        idx = next((i for a in aliases for i, h in enumerate(hs) if h == a and i not in used), None)
        if idx is None:
            idx = next((i for a in aliases for i, h in enumerate(hs) if h and a in h and i not in used), None)
        out[key] = idx
        if idx is not None:
            used.add(idx)
    return out


def _date(v) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%b %d, %Y", "%d %b %Y", "%d %B %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(s[:20] if fmt != "%Y-%m-%d" else s[:10], fmt).date()
        except ValueError:
            pass
    raise ValueError(f"Invalid date '{s}'")


def _one_time(v) -> str:
    if isinstance(v, datetime):
        v = v.time()
    if isinstance(v, time):
        return f"{v.hour:02d}:{v.minute:02d}"
    if isinstance(v, (int, float)) and 0 <= v < 1:  # Excel stores times as a fraction of a day
        mins = round(v * 1440)
        return f"{mins // 60:02d}:{mins % 60:02d}"
    m = re.fullmatch(r"\s*(\d{1,2})[:.](\d{2})\s*(am|pm)?\s*", str(v).lower())
    if not m:
        raise ValueError(f"Invalid time '{v}'")
    h, mi = int(m[1]), int(m[2])
    if m[3] == "pm" and h < 12:
        h += 12
    if m[3] == "am" and h == 12:
        h = 0
    if h > 23 or mi > 59:
        raise ValueError(f"Invalid time '{v}'")
    return f"{h:02d}:{mi:02d}"


def _times(v, platforms: list[str]) -> dict[str, str]:
    """One time applies to every platform; 'Instagram 10:00, LinkedIn 09:30' sets them individually."""
    if v in (None, ""):
        return {}
    if isinstance(v, str):
        pairs = re.findall(r"([A-Za-z]+)\s*[:\-]?\s*(\d{1,2}[:.]\d{2}\s*(?:am|pm)?)", v, flags=re.I)
        found = {_PLAT[p.lower()]: _one_time(t) for p, t in pairs if p.lower() in _PLAT}
        if found:
            return {p: t for p, t in found.items() if p in platforms}
    t = _one_time(v)
    return {p: t for p in platforms}


def _platforms(v) -> list[str]:
    out = []
    for p in re.split(r"[,/&;+\n]|\band\b", str(v or ""), flags=re.I):
        p = p.strip().lower()
        if not p:
            continue
        if p not in _PLAT and p not in PLATFORMS:
            raise ValueError(f"Unknown platform '{p}'")
        out.append(_PLAT.get(p, p))
    return list(dict.fromkeys(out))


def _need(v, msg: str):
    if v in (None, "", []):
        raise ValueError(msg)
    return v


def dup_key(d: date, platforms: list[str], hook: str, description: str) -> tuple:
    return (d, tuple(sorted(platforms)), norm(hook or description)[:80])


def parse_rows(rows: list[list], header_row: int, mapping: dict[str, int | None]) -> list[dict]:
    """-> [{row, record, errors}] for every non-empty row under the header. `row` is the 1-based Excel row number."""
    out = []
    cell = lambda r, k: (r[mapping[k]] if mapping.get(k) is not None and mapping[k] < len(r) else None)  # noqa: E731
    for i, r in enumerate(rows[header_row + 1:], start=header_row + 2):
        if not any(c not in (None, "") for c in r):
            continue
        errs, rec = [], {}
        try:
            rec["planned_date"] = _date(_need(cell(r, "date"), "Date is missing"))
        except ValueError as e:
            errs.append(str(e))
        try:
            rec["platforms"] = _need(_platforms(cell(r, "platforms")), "Platform is missing")
        except ValueError as e:
            errs.append(str(e))
        t = str(cell(r, "post_type") or "").strip().lower()
        if t and t not in _TYPE:
            errs.append(f"Unknown post type '{t}'")
        rec["post_type"] = _TYPE.get(t, "image")
        s = str(cell(r, "status") or "").strip().lower()
        if s and s not in _STATUS:
            errs.append(f"Unknown status '{s}'")
        rec["status"] = _STATUS.get(s, "draft")
        try:
            rec["platform_times"] = _times(cell(r, "time"), rec.get("platforms", []))
        except ValueError as e:
            errs.append(str(e))
        for k, lim in (("hook", 300), ("description", 4000), ("caption", 4000), ("hashtags", 1000), ("objective", 500), ("creative_direction", 4000)):
            v = str(cell(r, k) or "").strip()
            if len(v) > lim:
                errs.append(f"{FIELDS[k][0]} is longer than {lim} characters")
            rec[k] = v
        if not (rec["hook"] or rec["description"] or rec["caption"]):
            errs.append("Needs a hook, description or caption")
        out.append({"row": i, "record": rec, "errors": errs})
    return out


# ---------- writing ----------
def workbook(entries: list, media_names: dict) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Calendar"
    ws.append(EXPORT_HEADERS)
    for e in entries:
        times = e.platform_times or {}
        distinct = set(times.values())
        t = next(iter(distinct)) if len(distinct) == 1 and len(times) == len(e.platforms) else ", ".join(f"{p.title()} {v}" for p, v in times.items())
        ws.append([f"P-{e.seq:03d}", e.planned_date, e.planned_date.strftime("%A"), e.post_type.title(), ", ".join(p.title() for p in e.platforms), t,
                   safe(e.hook), safe(e.description), safe(e.caption), safe(e.hashtags), safe(e.objective), safe(e.creative_direction),
                   ", ".join(media_names.get(str(m), "") for m in e.media_ids if str(m) in media_names), e.status.replace("_", " ").title()])
    for c in ws["B"][1:]:
        c.number_format = "yyyy-mm-dd"
    for col, w in zip("ABCDEFGHIJKLMN", (9, 12, 11, 11, 20, 18, 34, 44, 44, 30, 28, 36, 24, 13)):
        ws.column_dimensions[col].width = w
    g = wb.create_sheet("Guide")
    g.append(["Column", "Allowed values"])
    for r in (("Date", "YYYY-MM-DD, DD/MM/YYYY or an Excel date"), ("Post Type", ", ".join(POST_TYPES)), ("Platform", "one or more of: " + ", ".join(PLATFORMS) + " (comma separated)"),
              ("Publishing Time", "HH:MM, or per platform: Instagram 10:00, LinkedIn 09:30"), ("Status", ", ".join(s.replace("_", " ") for s in STATUSES)),
              ("Post ID, Day, Media", "Export only; ignored on import"), ("Other columns", "Free text")):
        g.append(list(r))
    g.column_dimensions["A"].width, g.column_dimensions["B"].width = 20, 80
    return wb
