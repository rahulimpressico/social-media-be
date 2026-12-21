"""Flexible spreadsheet calendars: cell coercion/validation, Excel parsing (.xlsx/.xls), import planning, and export.
Pure functions over plain data (no DB) so they are easy to test; the API layer does the persistence."""
import io
import re
import uuid
from datetime import date, datetime, time
from typing import Any

TYPES = ("text", "long_text", "date", "time", "dropdown", "multi_select", "checkbox", "url", "number", "status", "person", "reference")
MAX_ROWS, MAX_COLS = 50_000, 200
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y", "%b %d, %Y", "%B %d, %Y", "%Y/%m/%d")


def new_key() -> str:
    return "c_" + uuid.uuid4().hex[:10]


def blank(v: Any) -> bool:
    return v is None or (isinstance(v, str) and not v.strip()) or v == []


# ---------------- coercion / validation ----------------
def parse_date(v: Any) -> date | None:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, str):
        for f in DATE_FORMATS:
            try:
                return datetime.strptime(v.strip(), f).date()
            except ValueError:
                pass
    return None


def parse_time(v: Any) -> str | None:
    if isinstance(v, datetime):
        v = v.time()
    if isinstance(v, time):
        return v.strftime("%H:%M")
    if isinstance(v, str):
        for f in ("%H:%M", "%H:%M:%S", "%I:%M %p", "%I %p", "%I:%M%p"):
            try:
                return datetime.strptime(v.strip().upper(), f).strftime("%H:%M")
            except ValueError:
                pass
    return None


def is_url(s: str) -> bool:
    return bool(re.match(r"^(https?://|mailto:|www\.)\S+$", s.strip(), re.I))


def coerce(col: dict, v: Any) -> tuple[Any, str | None]:
    """-> (value to store, problem or None). Blank -> (None, 'Required' if the column is required). On a problem the raw
    value is returned unchanged: imports keep it and warn, interactive edits reject it."""
    t, val = col["type"], col.get("validation") or {}
    if blank(v):
        return None, ("Required" if col.get("required") else None)
    err: str | None = None
    if t in ("text", "long_text", "person", "reference"):
        if isinstance(v, (datetime, date)):
            v = v.isoformat()[:10] if not isinstance(v, datetime) or v.time() == time(0) else v.isoformat(sep=" ")
        elif not isinstance(v, str) and (isinstance(v, bool) or not isinstance(v, (int, float))):
            v = str(v)  # numbers stay numbers so a re-export writes the same Excel value
    elif t == "date":
        d = parse_date(v)
        v, err = (d.isoformat(), None) if d else (str(v), "Invalid date")
    elif t == "time":
        s = parse_time(v)
        v, err = (s, None) if s else (str(v), "Invalid time")
    elif t == "number":
        try:
            n = float(str(v).replace(",", "")) if not isinstance(v, (int, float)) or isinstance(v, bool) else v
            if isinstance(v, bool):
                raise ValueError
            v = int(n) if float(n).is_integer() else n
            if "min" in val and v < val["min"] or "max" in val and v > val["max"]:
                err = "Out of range"
        except ValueError:
            v, err = str(v), "Invalid number"
    elif t == "checkbox":
        if isinstance(v, bool):
            pass
        elif str(v).strip().lower() in ("true", "yes", "y", "1", "✓", "x", "done"):
            v = True
        elif str(v).strip().lower() in ("false", "no", "n", "0"):
            v = False
        else:
            v, err = str(v), "Invalid checkbox value"
    elif t == "url":
        v = str(v).strip()
        err = None if is_url(v) else "Invalid URL"
    elif t in ("dropdown", "status"):
        v = str(v).strip()
        if col.get("options") and v not in col["options"]:
            err = "Not one of the allowed options"
    elif t == "multi_select":
        items = [x.strip() for x in re.split(r"[;,]", v) if x.strip()] if isinstance(v, str) else [str(x) for x in v]
        v = items
        if col.get("options") and any(i not in col["options"] for i in items):
            err = "Not one of the allowed options"
        if not items:
            return None, ("Required" if col.get("required") else None)
    if err is None and isinstance(v, str):
        if "max_length" in val and len(v) > int(val["max_length"]):
            err = "Too long"
        elif val.get("pattern"):
            try:
                if not re.search(val["pattern"], v):
                    err = "Doesn't match the required format"
            except re.error:
                pass
    return v, err


def same(a: Any, b: Any) -> bool:
    return (None if blank(a) else a) == (None if blank(b) else b)


# ---------------- reading Excel ----------------
class Parsed(dict):
    """{'name', 'grid': list[list[value]], 'links': {(r, c): url}, 'dv': {col: [options]}, 'notes': [str]} with 0-based indexes."""


def _trim(grid: list[list]) -> list[list]:
    while grid and all(blank(c) for c in grid[-1]):
        grid.pop()
    width = max((max((i for i, c in enumerate(r) if not blank(c)), default=-1) + 1 for r in grid), default=0)
    return [r[:width] + [None] * (width - len(r)) for r in grid]


def _dv_options(wb, ws, dv) -> list[str]:
    f = (dv.formula1 or "").strip()
    if f.startswith('"'):
        return [x.strip() for x in f.strip('"').split(",") if x.strip()]
    m = re.match(r"^(?:'?([^'!]+)'?!)?\$?([A-Z]+)\$?(\d+)(?::\$?([A-Z]+)\$?(\d+))?$", f)
    if not m:
        return []
    sheet = wb[m.group(1)] if m.group(1) and m.group(1) in wb.sheetnames else ws
    rng = f"{m.group(2)}{m.group(3)}" + (f":{m.group(4)}{m.group(5)}" if m.group(4) else "")
    cells = sheet[rng]
    flat = [c for row in cells for c in row] if isinstance(cells, tuple) else [cells]
    return [str(c.value).strip() for c in flat if not blank(c.value)]


def _read_xlsx(data: bytes) -> list[Parsed]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    out = []
    for ws in wb.worksheets:
        grid, links, notes = [], {}, []
        for r, row in enumerate(ws.iter_rows(max_row=min(ws.max_row, MAX_ROWS), max_col=min(ws.max_column, MAX_COLS))):
            vals = []
            for c, cell in enumerate(row):
                v = cell.value
                if cell.data_type == "e":
                    notes.append(f"Row {r + 1}: unsupported/error value {v}")
                if cell.hyperlink and cell.hyperlink.target:
                    links[(r, c)] = cell.hyperlink.target
                vals.append(v)
            grid.append(vals)
        dv: dict[int, list[str]] = {}
        for d in ws.data_validations.dataValidation if ws.data_validations else []:
            if d.type == "list":
                opts = _dv_options(wb, ws, d)
                for rg in d.sqref.ranges:
                    for ci in range(rg.min_col - 1, rg.max_col):
                        if opts:
                            dv[ci] = opts
        if getattr(ws, "_images", None) or getattr(ws, "_charts", None):
            notes.append("Images/charts on this sheet are not imported")
        out.append(Parsed(name=ws.title, grid=_trim(grid), links=links, dv=dv, notes=notes[:20]))
    return out


def _read_xls(data: bytes) -> list[Parsed]:
    import xlrd

    book = xlrd.open_workbook(file_contents=data)
    out = []
    for sh in book.sheets():
        grid = []
        for r in range(min(sh.nrows, MAX_ROWS)):
            row = []
            for c in range(min(sh.ncols, MAX_COLS)):
                t, v = sh.cell_type(r, c), sh.cell_value(r, c)
                if t == xlrd.XL_CELL_DATE:
                    v = xlrd.xldate_as_datetime(v, book.datemode)
                elif t == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif t == xlrd.XL_CELL_NUMBER:
                    v = int(v) if float(v).is_integer() else v
                elif t in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    v = None
                elif t == xlrd.XL_CELL_ERROR:
                    v = "#ERROR"
                row.append(v)
            grid.append(row)
        out.append(Parsed(name=sh.name, grid=_trim(grid), links={}, dv={}, notes=[]))
    return out


def read_workbook(data: bytes, filename: str) -> list[Parsed]:
    fn = filename.lower()
    if fn.endswith(".xlsx") or fn.endswith(".xlsm"):
        return _read_xlsx(data)
    if fn.endswith(".xls"):
        return _read_xls(data)
    raise ValueError("Upload an .xlsx or .xls file")


def col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def detect_header(grid: list[list]) -> int:
    """0-based index of the row that looks most like a header: many short text cells. Title rows above it are ignored."""
    best, best_n = 0, 0
    for i, row in enumerate(grid[:20]):
        n = sum(1 for c in row if isinstance(c, str) and c.strip() and len(c) <= 60 and not is_url(c))
        if n > best_n:
            best, best_n = i, n
    return best if best_n >= 2 else 0


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def infer_type(name: str, values: list, dv: list[str] | None = None) -> tuple[str, list[str]]:
    vals = [v for v in values if not blank(v)]
    n = len(vals)
    distinct = list(dict.fromkeys(str(v).strip() for v in vals))
    if dv:
        return ("status" if "status" in name.lower() else "dropdown"), list(dict.fromkeys([*dv, *distinct]))
    if not n:
        return "text", []
    if all(isinstance(v, bool) for v in vals):
        return "checkbox", []
    if sum(1 for v in vals if isinstance(v, (datetime, date)) or (isinstance(v, str) and parse_date(v))) >= 0.8 * n and any(isinstance(v, (datetime, date)) for v in vals):
        return "date", []
    if all(isinstance(v, time) for v in vals):
        return "time", []
    if sum(1 for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)) >= 0.9 * n:
        return "number", []
    urls = sum(1 for v in vals if isinstance(v, str) and is_url(v))
    if urls >= 0.7 * n:
        return ("url" if urls == n else "reference"), []  # reference = link or plain text, so mixed columns don't raise "invalid URL" noise
    if n >= 5 and len(distinct) <= 10 and len(distinct) * 3 <= n and all(len(d) <= 30 for d in distinct):
        return ("status" if "status" in name.lower() else "dropdown"), distinct
    if any(isinstance(v, str) and ("\n" in v or len(v) > 80) for v in vals):
        return "long_text", []
    return "text", []


def preamble(g: list[list], h: int) -> list[list[str]]:
    """Rows above the header (titles etc.), kept at their original row and column so an export puts them back where they were."""
    rows = [["" if blank(c) else str(c) for c in r] for r in g[:h]]
    return [r[: max((i + 1 for i, c in enumerate(r) if c), default=0)] for r in rows]  # blank rows are kept too, so the header lands on its original row


def analyse(p: Parsed, header_row: int | None = None, sample: int = 15) -> dict:
    """What the import wizard shows for one sheet: detected header row, columns with inferred types, and a preview."""
    g = p["grid"]
    h = detect_header(g) if header_row is None else max(0, min(header_row - 1, max(len(g) - 1, 0)))
    head = g[h] if g else []
    data = g[h + 1 :]
    cols = []
    for i in range(len(head)):
        name = str(head[i]).strip() if not blank(head[i]) else ""
        t, opts = infer_type(name, [r[i] for r in data if i < len(r)], p["dv"].get(i))
        if name or any(not blank(r[i]) for r in data if i < len(r)):
            cols.append({"index": i, "name": name or f"Column {col_letter(i)}", "type": t, "options": opts[:100], "id_col": name.lower() == "_id"})
    prev = [[None if blank(c) else (c.isoformat() if isinstance(c, (datetime, date, time)) else c) for c in r] for r in data[:sample]]
    return {"name": p["name"], "header_row": h + 1, "row_count": sum(1 for r in data if not all(blank(c) for c in r)), "columns": cols, "sample": prev,
            "preamble": preamble(g, h), "notes": p["notes"]}


# ---------------- import planning ----------------
def _cap(d: dict, kind: str, item: dict) -> None:
    e = d.setdefault(kind, {"count": 0, "samples": []})
    e["count"] += 1
    if len(e["samples"]) < 20:
        e["samples"].append(item)


def plan_sheet(p: Parsed, cfg: dict, existing_cols: list[dict] | None, existing_rows: list[dict] | None) -> dict:
    """Resolve one sheet's import without touching the DB.
    cfg: {header_row, keep_blank_rows, columns:[{index, action: new|map|skip, key?, name, type?}], match: append|sync, delete_missing}
    -> {columns_new, rows:[{op, id?, cells, links, changes}], deleted:[ids], warnings, diff}"""
    g = p["grid"]
    h = max(0, int(cfg.get("header_row", 1)) - 1)
    data = list(enumerate(g[h + 1 :], start=h + 2))  # (excel row number, values)
    existing_by_key = {c["key"]: c for c in (existing_cols or [])}
    cols: dict[int, dict] = {}  # excel col index -> resolved column (new or existing)
    columns_new: list[dict] = []
    id_idx = None
    for c in cfg.get("columns", []):
        i, act = int(c["index"]), c.get("action", "new")
        if str(c.get("name", "")).strip().lower() == "_id" or c.get("id_col"):
            id_idx = i
            continue
        if act == "skip":
            continue
        if act == "map" and c.get("key") in existing_by_key:
            cols[i] = existing_by_key[c["key"]]
        else:
            t = c.get("type") if c.get("type") in TYPES else "text"
            vals = [r[i] for _, r in data if i < len(r)]
            opts = []
            if t in ("dropdown", "status", "multi_select"):
                if t == "multi_select":
                    vals = [x for v in vals if not blank(v) for x in re.split(r"[;,]", str(v)) if x.strip()]
                opts = list(dict.fromkeys([*(p["dv"].get(i) or []), *(str(v).strip() for v in vals if not blank(v))]))[:200]
            col = {"key": new_key(), "name": (c.get("name") or f"Column {col_letter(i)}").strip()[:200], "type": t, "options": opts, "required": False, "validation": {}, "width": 160, "hidden": False, "default_value": ""}
            columns_new.append(col)
            cols[i] = col
    keep_blank = cfg.get("keep_blank_rows", True)
    warnings: dict = {}
    rows, seen = [], set()
    ex_rows = {r["id"]: r for r in (existing_rows or [])}
    ex_keys = {tuple(sorted((k, str(v)) for k, v in e["cells"].items())) for e in ex_rows.values()}
    for rn, r in data:
        if all(blank(c) for c in r):
            if keep_blank:
                rows.append({"op": "add", "cells": {}, "links": {}, "changes": [], "blank": True})
            continue
        cells, links = {}, {}
        for i, col in cols.items():
            raw = r[i] if i < len(r) else None
            v, err = coerce({**col, "required": col.get("required", False)}, raw)
            if err:
                kind = {"Invalid date": "invalid_date", "Invalid URL": "invalid_url", "Required": "missing_required"}.get(err, "invalid_value")
                _cap(warnings, kind, {"row": rn, "column": col["name"], "value": "" if raw is None else str(raw)[:80], "problem": err})
            if v is not None:
                cells[col["key"]] = v
            lk = p["links"].get((rn - 1, i))
            if lk and lk != v:
                links[col["key"]] = lk
        rid = None
        if id_idx is not None and id_idx < len(r) and not blank(r[id_idx]):
            rid = str(r[id_idx]).strip()
        key = tuple(sorted((k, str(v)) for k, v in cells.items()))
        if key and (key in seen or (rid is None and key in ex_keys)):
            _cap(warnings, "duplicate", {"row": rn, "value": str(next(iter(cells.values())))[:80]})
        seen.add(key)
        rows.append({"op": "add", "cells": cells, "links": links, "changes": [], "id": rid, "row": rn})
    for n in p["notes"]:
        _cap(warnings, "unsupported", {"row": 0, "value": n})
    # diff against the existing worksheet (only meaningful when the file carries _ID values from a previous export)
    diff = {"new": 0, "modified": 0, "deleted": 0, "unchanged": 0}
    deleted: list[str] = []
    synced = cfg.get("match") == "sync" and existing_rows is not None and id_idx is not None
    if synced:
        file_ids = set()
        for row in rows:
            ex = ex_rows.get(row.get("id") or "")
            if not ex:
                row["op"], row["id"] = "add", None
                continue
            file_ids.add(ex["id"])
            mapped = {c["key"] for c in cols.values()}
            ch = [{"column": next((c["name"] for c in cols.values() if c["key"] == k), k), "key": k, "old": ex["cells"].get(k), "new": row["cells"].get(k)} for k in mapped if not same(ex["cells"].get(k), row["cells"].get(k))]
            row["changes"], row["op"], row["id"] = ch, ("update" if ch else "same"), ex["id"]
        deleted = [i for i in ex_rows if i not in file_ids]
    for row in rows:
        diff["new" if row["op"] == "add" else "modified" if row["op"] == "update" else "unchanged"] += 1
    diff["deleted"] = len(deleted)
    for row in rows:
        row.pop("row", None)
    return {"columns_new": columns_new, "rows": rows, "deleted": deleted, "warnings": warnings, "diff": diff, "synced": synced, "has_ids": id_idx is not None,
            "preamble": preamble(g, h)}


def view_config(cols: list[dict]) -> dict:
    """Which columns drive the calendar/kanban views, guessed from types and names."""
    pick = lambda pred: next((c["key"] for c in cols if pred(c)), None)  # noqa: E731
    return {"date_col": pick(lambda c: c["type"] == "date"),
            "status_col": pick(lambda c: c["type"] == "status") or pick(lambda c: "status" in c["name"].lower() and c["type"] in ("dropdown", "text")),
            "title_col": pick(lambda c: re.search(r"hook|topic|title|name|idea", c["name"], re.I) and c["type"] in ("text", "long_text")) or pick(lambda c: c["type"] in ("text", "long_text")),
            "carry_date": True}


# ---------------- templates ----------------
def _c(name, type="text", options=None, width=160, **k):
    return {"name": name, "type": type, "options": options or [], "width": width, **k}


DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
PLAT = ["Instagram", "Facebook", "LinkedIn", "YouTube", "TikTok", "X", "Pinterest"]
FMT = ["reel", "carousel", "image", "story", "video", "text"]
PROD = ["pending", "in progress", "completed"]
STAT = ["idea", "in production", "in review", "approved", "scheduled", "done"]
TEMPLATES: dict[str, dict] = {
    "instagram": {"label": "Instagram Content Calendar", "columns": [
        _c("Date", "date", width=110), _c("Day", "dropdown", DAYS, 110), _c("Platform", "dropdown", PLAT, 120), _c("Format", "dropdown", FMT, 110), _c("Category", "dropdown", ["educational", "informative", "engaging", "before/after", "procedural"], 130),
        _c("Hair/Skin", "dropdown", ["Hair", "Skin"], 110), _c("Hook/Topic", "long_text", width=260), _c("Reference", "reference", width=200), _c("Approval", "dropdown", PROD, 120), _c("Content", "dropdown", PROD, 120),
        _c("Shoot", "dropdown", PROD, 120), _c("Editing", "dropdown", PROD, 120), _c("Creative", "dropdown", PROD, 120), _c("URL", "url", width=200), _c("Status", "status", STAT, 120)]},
    "monthly": {"label": "Social Media Monthly Calendar", "columns": [_c("Date", "date"), _c("Day", "dropdown", DAYS), _c("Platform", "dropdown", PLAT), _c("Post idea", "long_text", width=260), _c("Caption", "long_text", width=260), _c("Hashtags", "text", width=200), _c("Owner", "person"), _c("Status", "status", STAT)]},
    "story": {"label": "Instagram Story Calendar", "columns": [_c("Date", "date"), _c("Time", "time", width=90), _c("Story type", "dropdown", ["poll", "quiz", "behind the scenes", "promo", "Q&A", "repost"]), _c("Text / sticker", "long_text", width=240), _c("Link", "url", width=200), _c("Designer", "person"), _c("Posted", "checkbox", width=80), _c("Status", "status", STAT)]},
    "doctor": {"label": "Doctor Account Calendar", "columns": [_c("Date", "date"), _c("Platform", "dropdown", PLAT), _c("Format", "dropdown", FMT), _c("Topic", "long_text", width=260), _c("Script / document", "url", width=200), _c("Reference", "reference", width=200), _c("Doctor approval", "dropdown", PROD), _c("Status", "status", STAT)]},
    "campaign": {"label": "Campaign Calendar", "columns": [_c("Date", "date"), _c("Channel", "dropdown", PLAT), _c("Asset", "text", width=200), _c("Message", "long_text", width=260), _c("Call to action", "text"), _c("Budget", "number", width=100), _c("Owner", "person"), _c("Status", "status", STAT)]},
    "custom": {"label": "Custom (blank)", "columns": [_c("Date", "date"), _c("Title", "long_text", width=260), _c("Status", "status", STAT)]},
}


# ---------------- export ----------------
STATUS_FILL = [(re.compile(r"done|complete|approved|posted|published"), "D1FAE5"), (re.compile(r"progress|review|pending|scheduled"), "FEF3C7"), (re.compile(r"idea|draft|todo|to do"), "E5E7EB")]


def _sheet_title(name: str, used: set) -> str:
    base = re.sub(r"[\[\]:*?/\\]", "-", name).strip()[:28] or "Sheet"
    t, n = base, 2
    while t.lower() in used:
        t = f"{base[:27]}-{n}"
        n += 1
    used.add(t.lower())
    return t


def build_workbook(sheets: list[dict], include_ids: bool = True, template: bool = False):
    """sheets: [{title, preamble, columns:[col dicts in order], rows:[{id, cells, links}]}] -> openpyxl Workbook."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter as L
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    wb.remove(wb.active)
    used: set = set()
    for s in sheets:
        ws = wb.create_sheet(_sheet_title(s["title"], used))
        pre = s.get("preamble") or []
        for i, line in enumerate(pre, 1):
            for j, t in enumerate(line, 1):
                if t:
                    ws.cell(i, j, t)
        h = len(pre) + 1
        cols = s["columns"]
        for j, c in enumerate(cols, 1):
            cell = ws.cell(h, j, c["name"])
            cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="4F46E5")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
            ws.column_dimensions[L(j)].width = max(8, min(80, round(int(c.get("width") or 160) / 7)))
            if c.get("hidden"):
                ws.column_dimensions[L(j)].hidden = True
        rows = [] if template else s["rows"]
        for i, r in enumerate(rows, h + 1):
            for j, c in enumerate(cols, 1):
                v, k = r["cells"].get(c["key"]), c["key"]
                link = (r.get("links") or {}).get(k)
                if v is None and not link:
                    continue
                t = c["type"]
                if t == "date" and isinstance(v, str):
                    d = parse_date(v)
                    v = d if d else v
                elif t == "time" and isinstance(v, str):
                    pt = parse_time(v)
                    v = datetime.strptime(pt, "%H:%M").time() if pt else v
                elif t == "multi_select" and isinstance(v, list):
                    v = ", ".join(v)
                cell = ws.cell(i, j, v)
                if isinstance(v, date) and not isinstance(v, datetime):
                    cell.number_format = "yyyy-mm-dd"
                elif isinstance(v, time):
                    cell.number_format = "hh:mm"
                if t in ("long_text",):
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
                if link or (t in ("url", "reference") and isinstance(v, str) and is_url(v)):
                    target = link or (v if v.lower().startswith(("http", "mailto")) else "https://" + v)
                    cell.hyperlink = target[:2000]
                    cell.font = Font(color="0563C1", underline="single")
                if t == "status" and isinstance(v, str):
                    for rx, color in STATUS_FILL:
                        if rx.search(v.lower()):
                            cell.fill = PatternFill("solid", fgColor=color)
                            break
        last = max(h + len(rows), h + 1) if not template else h + 1000
        for j, c in enumerate(cols, 1):
            if c["type"] in ("dropdown", "status") and c.get("options") and len(",".join(c["options"])) < 250 and not any('"' in o or "," in o for o in c["options"]):
                dv = DataValidation(type="list", formula1='"' + ",".join(c["options"]) + '"', allow_blank=True, showErrorMessage=False)
                dv.add(f"{L(j)}{h + 1}:{L(j)}{last}")
                ws.add_data_validation(dv)
            elif c["type"] == "checkbox":
                dv = DataValidation(type="list", formula1='"TRUE,FALSE"', allow_blank=True, showErrorMessage=False)
                dv.add(f"{L(j)}{h + 1}:{L(j)}{last}")
                ws.add_data_validation(dv)
        n = len(cols)
        if include_ids and not template:
            ws.cell(h, n + 1, "_ID")
            for i, r in enumerate(rows, h + 1):
                ws.cell(i, n + 1, str(r["id"]))
            ws.column_dimensions[L(n + 1)].hidden = True
            n += 1
        ws.freeze_panes = ws.cell(h + 1, 1)
        if n:
            ws.auto_filter.ref = f"A{h}:{L(n)}{max(h + len(rows), h)}"
    if not wb.worksheets:
        wb.create_sheet("Sheet1")
    return wb
