"""Flexible spreadsheet calendars: worksheets, user-defined columns, JSON cell rows, Excel import/export."""
import io
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.orm import Session as Db

from app.api.deps import current_user, membership
from app.api.v1.calendar import XLSX, _cal, _check_brand, _event
from app.db.session import get_db
from app.models import Calendar, SheetColumn, SheetImport, SheetRow, SheetTab, User, WorkspaceMember
from app.services import sheet_io as S
from app.services.errors import ApiError

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["sheets"])
view = membership("workspace.view")
write = membership("calendar.write")
MAX_BYTES, MAX_OPS, GAP = 15_000_000, 2000, 1000
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
ColType = Literal["text", "long_text", "date", "time", "dropdown", "multi_select", "checkbox", "url", "number", "status", "person", "reference"]


# ---------------- schemas / serializers ----------------
class ColIn(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
    type: ColType = "text"
    width: int = Field(160, ge=40, le=900)
    hidden: bool = False
    required: bool = False
    default_value: Annotated[str, StringConstraints(max_length=1000)] = ""
    options: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] = Field(default_factory=list, max_length=200)
    validation: dict = Field(default_factory=dict)
    after_key: str | None = None


class ColPatch(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)] | None = None
    type: ColType | None = None
    width: int | None = Field(None, ge=40, le=900)
    hidden: bool | None = None
    required: bool | None = None
    default_value: Annotated[str, StringConstraints(max_length=1000)] | None = None
    options: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]] | None = Field(None, max_length=200)
    validation: dict | None = None


def _clean_validation(v: dict) -> dict:
    out = {}
    for k in ("min", "max"):
        if isinstance(v.get(k), (int, float)) and not isinstance(v.get(k), bool):
            out[k] = v[k]
    if isinstance(v.get("max_length"), int) and v["max_length"] > 0:
        out["max_length"] = v["max_length"]
    if isinstance(v.get("pattern"), str) and v["pattern"]:
        try:
            re.compile(v["pattern"])
        except re.error:
            raise ApiError(422, "validation_error", "Validation pattern is not a valid regular expression")
        out["pattern"] = v["pattern"][:200]
    return out


def _col(c: SheetColumn) -> dict:
    return {"key": c.key, "name": c.name, "type": c.type, "position": c.position, "width": c.width, "hidden": c.hidden, "required": c.required, "default_value": c.default_value, "options": c.options or [], "validation": c.validation or {}}


def _row(r: SheetRow) -> dict:
    return {"id": str(r.id), "position": r.position, "cells": r.cells or {}, "links": r.links or {}}


def _tab_out(db: Db, t: SheetTab) -> dict:
    cols = db.scalars(select(SheetColumn).where(SheetColumn.worksheet_id == t.id).order_by(SheetColumn.position)).all()
    n = db.scalar(select(func.count()).select_from(SheetRow).where(SheetRow.worksheet_id == t.id))
    return {"id": str(t.id), "name": t.name, "position": t.position, "config": t.config or {}, "row_count": n, "columns": [_col(c) for c in cols]}


def _sheet(db: Db, wid: uuid.UUID, sid: uuid.UUID) -> SheetTab:
    t = db.scalar(select(SheetTab).where(SheetTab.id == sid, SheetTab.workspace_id == wid))
    if not t:
        raise ApiError(404, "not_found", "Worksheet not found")
    return t


def _sheet_cal(db: Db, wid: uuid.UUID, cid: uuid.UUID) -> Calendar:
    c = _cal(db, wid, cid)
    if c.layout != "sheet":
        raise ApiError(409, "not_a_sheet", "This is a classic calendar, not a spreadsheet calendar")
    return c


def _cols(db: Db, sid: uuid.UUID) -> list[SheetColumn]:
    return list(db.scalars(select(SheetColumn).where(SheetColumn.worksheet_id == sid).order_by(SheetColumn.position)))


def _add_cols(db: Db, tab: SheetTab, specs: list[dict], start: int = 0) -> list[SheetColumn]:
    out = []
    for i, c in enumerate(specs, start):
        col = SheetColumn(worksheet_id=tab.id, key=c.get("key") or S.new_key(), name=c["name"][:200], type=c.get("type", "text"), position=i, width=c.get("width", 160), hidden=c.get("hidden", False),
                          required=c.get("required", False), default_value=c.get("default_value", ""), options=c.get("options", []), validation=c.get("validation", {}))
        db.add(col)
        out.append(col)
    db.flush()
    return out


def _new_tab(db: Db, cal: Calendar, name: str, specs: list[dict], config: dict | None = None) -> SheetTab:
    pos = (db.scalar(select(func.max(SheetTab.position)).where(SheetTab.calendar_id == cal.id)) or 0) + 1
    names = {n.lower() for n in db.scalars(select(SheetTab.name).where(SheetTab.calendar_id == cal.id))}
    final, n = name[:120], 2
    while final.lower() in names:
        final, n = f"{name[:112]} ({n})", n + 1
    t = SheetTab(calendar_id=cal.id, workspace_id=cal.workspace_id, name=final, position=pos, config=config or {})
    db.add(t)
    db.flush()
    _add_cols(db, t, specs)
    if not t.config.get("date_col") and specs:
        t.config = {**S.view_config([{"key": c.key, "name": c.name, "type": c.type} for c in _cols(db, t.id)]), **(config or {})}
    return t


def _cal_dict(db: Db, c: Calendar) -> dict:
    from app.models import Brand

    b = db.get(Brand, c.brand_id) if c.brand_id else None
    n = db.scalar(select(func.count()).select_from(SheetRow).where(SheetRow.calendar_id == c.id))
    return {"id": str(c.id), "name": c.name, "brand_id": str(c.brand_id) if c.brand_id else None, "brand_name": b.name if b else "", "layout": c.layout, "description": c.description, "row_count": n, "updated_at": c.updated_at}


# ---------------- calendars & worksheets ----------------
class NewSheetCal(BaseModel):
    name: Name
    brand_id: uuid.UUID | None = None
    template: Literal["instagram", "monthly", "story", "expert", "campaign", "custom", "none"] = "instagram"
    description: Annotated[str, StringConstraints(max_length=2000)] = ""


@router.get("/sheet-templates")
def templates(m: WorkspaceMember = Depends(view)):
    return [{"id": k, "label": v["label"], "columns": [c["name"] for c in v["columns"]]} for k, v in S.TEMPLATES.items()]


@router.post("/sheet-calendars", status_code=201)
def create_sheet_calendar(body: NewSheetCal, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    _check_brand(db, m.workspace_id, body.brand_id)
    c = Calendar(workspace_id=m.workspace_id, created_by=user.id, name=body.name, brand_id=body.brand_id, description=body.description, layout="sheet")
    db.add(c)
    db.flush()
    if body.template != "none":
        _new_tab(db, c, "Sheet 1", S.TEMPLATES[body.template]["columns"])
    _event(db, c, user, "calendar_created", c.name)
    return _cal_dict(db, c)


class DupIn(BaseModel):
    name: Name
    brand_id: uuid.UUID | None = None
    with_rows: bool = False


@router.post("/calendars/{calendar_id}/duplicate", status_code=201)
def duplicate(calendar_id: uuid.UUID, body: DupIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Reuse a calendar's structure (columns, types, dropdown options, defaults, view settings) for another brand or month; rows only if asked."""
    src = _sheet_cal(db, m.workspace_id, calendar_id)
    _check_brand(db, m.workspace_id, body.brand_id)
    c = Calendar(workspace_id=m.workspace_id, created_by=user.id, name=body.name, brand_id=body.brand_id, description=src.description, layout="sheet")
    db.add(c)
    db.flush()
    for t in db.scalars(select(SheetTab).where(SheetTab.calendar_id == src.id).order_by(SheetTab.position)):
        nt = SheetTab(calendar_id=c.id, workspace_id=c.workspace_id, name=t.name, position=t.position, config=dict(t.config or {}))
        db.add(nt)
        db.flush()
        _add_cols(db, nt, [{**_col(x)} for x in _cols(db, t.id)])
        if body.with_rows:
            for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == t.id).order_by(SheetRow.position)):
                db.add(SheetRow(worksheet_id=nt.id, calendar_id=c.id, workspace_id=c.workspace_id, position=r.position, cells=dict(r.cells or {}), links=dict(r.links or {})))
    _event(db, c, user, "calendar_created", f"{c.name} (copy of {src.name})")
    return _cal_dict(db, c)


@router.get("/calendars/{calendar_id}/sheet")
def get_sheet(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    c = _sheet_cal(db, m.workspace_id, calendar_id)
    tabs = db.scalars(select(SheetTab).where(SheetTab.calendar_id == c.id).order_by(SheetTab.position)).all()
    return {"calendar": _cal_dict(db, c), "sheets": [_tab_out(db, t) for t in tabs]}


class TabIn(BaseModel):
    name: Name
    template: Literal["instagram", "monthly", "story", "expert", "campaign", "custom", "none"] = "custom"


@router.post("/calendars/{calendar_id}/sheets", status_code=201)
def add_tab(calendar_id: uuid.UUID, body: TabIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    c = _sheet_cal(db, m.workspace_id, calendar_id)
    t = _new_tab(db, c, body.name, [] if body.template == "none" else S.TEMPLATES[body.template]["columns"])
    _event(db, c, user, "worksheet_added", t.name)
    return _tab_out(db, t)


class TabPatch(BaseModel):
    name: Name | None = None
    config: dict | None = None


@router.patch("/sheets/{sheet_id}")
def patch_tab(sheet_id: uuid.UUID, body: TabPatch, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    if body.name:
        t.name = body.name
    if body.config is not None:
        keys = {c.key for c in _cols(db, t.id)}
        cfg = {k: (v if v in keys or v is None else None) for k, v in body.config.items() if k in ("date_col", "title_col", "status_col")}
        if "carry_date" in body.config:
            cfg["carry_date"] = bool(body.config["carry_date"])
        t.config = {**(t.config or {}), **cfg}
    return _tab_out(db, t)


@router.delete("/sheets/{sheet_id}", status_code=204)
def delete_tab(sheet_id: uuid.UUID, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    c = _cal(db, m.workspace_id, t.calendar_id)
    db.query(SheetRow).filter(SheetRow.worksheet_id == t.id).delete()
    db.query(SheetColumn).filter(SheetColumn.worksheet_id == t.id).delete()
    _event(db, c, user, "worksheet_deleted", t.name)
    db.delete(t)


# ---------------- columns ----------------
@router.post("/sheets/{sheet_id}/columns", status_code=201)
def add_column(sheet_id: uuid.UUID, body: ColIn, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    cols = _cols(db, t.id)
    idx = next((i + 1 for i, c in enumerate(cols) if c.key == body.after_key), len(cols))
    spec = {**body.model_dump(exclude={"after_key"}), "validation": _clean_validation(body.validation)}
    order = [*cols[:idx], None, *cols[idx:]]
    new = _add_cols(db, t, [spec])[0]
    for i, c in enumerate(order):
        (c or new).position = i
    _event(db, _cal(db, m.workspace_id, t.calendar_id), user, "column_added", body.name)
    return _col(new)


def _column(db: Db, sid: uuid.UUID, key: str) -> SheetColumn:
    c = db.scalar(select(SheetColumn).where(SheetColumn.worksheet_id == sid, SheetColumn.key == key))
    if not c:
        raise ApiError(404, "not_found", "Column not found")
    return c


@router.patch("/sheets/{sheet_id}/columns/{key}")
def patch_column(sheet_id: uuid.UUID, key: str, body: ColPatch, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    c = _column(db, t.id, key)
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is None and k not in ("default_value",):
            continue
        setattr(c, k, _clean_validation(v) if k == "validation" else v)
    return _col(c)


@router.delete("/sheets/{sheet_id}/columns/{key}", status_code=204)
def delete_column(sheet_id: uuid.UUID, key: str, m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    c = _column(db, t.id, key)
    for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == t.id)):
        if key in (r.cells or {}) or key in (r.links or {}):
            r.cells = {k: v for k, v in r.cells.items() if k != key}
            r.links = {k: v for k, v in (r.links or {}).items() if k != key}
    t.config = {k: (None if v == key else v) for k, v in (t.config or {}).items()}
    _event(db, _cal(db, m.workspace_id, t.calendar_id), user, "column_deleted", c.name)
    db.delete(c)


class OrderIn(BaseModel):
    keys: list[str]


@router.put("/sheets/{sheet_id}/columns-order")
def reorder(sheet_id: uuid.UUID, body: OrderIn, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    cols = {c.key: c for c in _cols(db, t.id)}
    if set(body.keys) != set(cols):
        raise ApiError(422, "validation_error", "Send every column key exactly once")
    for i, k in enumerate(body.keys):
        cols[k].position = i
    return {"ok": True}


# ---------------- rows ----------------
@router.get("/sheets/{sheet_id}/rows")
def rows(sheet_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    t = _sheet(db, m.workspace_id, sheet_id)
    return [_row(r) for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == t.id).order_by(SheetRow.position, SheetRow.id))]


class Op(BaseModel):
    op: Literal["set", "add", "delete"]
    id: uuid.UUID | None = None
    after: uuid.UUID | Literal["start", "end"] | None = "end"
    position: int | None = None  # restore (undo) puts a row back exactly where it was
    cells: dict = Field(default_factory=dict)
    links: dict = Field(default_factory=dict)
    defaults: bool = True


class OpsIn(BaseModel):
    ops: list[Op] = Field(max_length=MAX_OPS)


def _renumber(db: Db, sid: uuid.UUID) -> None:
    for i, r in enumerate(db.scalars(select(SheetRow).where(SheetRow.worksheet_id == sid).order_by(SheetRow.position, SheetRow.id)), 1):
        r.position = i * GAP
    db.flush()


def _position(db: Db, sid: uuid.UUID, after) -> int:
    if after == "end" or after is None:
        return (db.scalar(select(func.max(SheetRow.position)).where(SheetRow.worksheet_id == sid)) or 0) + GAP
    if after == "start":
        lo, hi = 0, db.scalar(select(func.min(SheetRow.position)).where(SheetRow.worksheet_id == sid))
    else:
        ref = db.get(SheetRow, after)
        if not ref or ref.worksheet_id != sid:
            raise ApiError(404, "not_found", "Row not found")
        lo = ref.position
        hi = db.scalar(select(func.min(SheetRow.position)).where(SheetRow.worksheet_id == sid, SheetRow.position > lo))
    if hi is None:
        return lo + GAP
    if hi - lo < 2:
        _renumber(db, sid)
        return _position(db, sid, after)
    return (lo + hi) // 2


def _apply_cells(cols: dict[str, SheetColumn], cells: dict, base: dict, label: str) -> dict:
    out = dict(base)
    for k, raw in cells.items():
        c = cols.get(k)
        if not c:
            raise ApiError(422, "unknown_column", f"{label}: unknown column")
        v, err = S.coerce({**_col(c), "required": c.required}, raw)
        if err:
            raise ApiError(422, "invalid_cell", f"{label} · {c.name}: {err}")
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


@router.post("/sheets/{sheet_id}/ops")
def ops(sheet_id: uuid.UUID, body: OpsIn, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    """One atomic batch of cell edits, row inserts and row deletes: the same call serves typing, paste, add/delete row and undo/redo."""
    t = _sheet(db, m.workspace_id, sheet_id)
    cols = {c.key: c for c in _cols(db, t.id)}
    changed: dict[str, SheetRow] = {}
    deleted: list[str] = []
    for n, o in enumerate(body.ops, 1):
        label = f"Edit {n}"
        if o.op == "add":
            cells = {}
            if o.defaults:
                cells = {k: c.default_value for k, c in cols.items() if c.default_value and k not in o.cells}
            cells = _apply_cells(cols, {**cells, **o.cells}, {}, label)
            r = SheetRow(id=o.id or uuid.uuid4(), worksheet_id=t.id, calendar_id=t.calendar_id, workspace_id=t.workspace_id, position=o.position if o.position is not None else _position(db, t.id, o.after),
                         cells=cells, links={k: v for k, v in o.links.items() if k in cols and isinstance(v, str)})
            db.add(r)
            db.flush()
            changed[str(r.id)] = r
        else:
            r = db.get(SheetRow, o.id) if o.id else None
            if not r or r.worksheet_id != t.id:
                raise ApiError(404, "not_found", f"{label}: row not found")
            if o.op == "delete":
                db.delete(r)
                deleted.append(str(r.id))
                changed.pop(str(r.id), None)
                continue
            r.cells = _apply_cells(cols, o.cells, r.cells or {}, label)
            if o.links:
                lk = dict(r.links or {})
                for k, v in o.links.items():
                    if k in cols:
                        lk.pop(k, None) if not v else lk.__setitem__(k, str(v)[:2000])
                r.links = lk
            r.updated_at = datetime.now(UTC)
            changed[str(r.id)] = r
    cal = db.get(Calendar, t.calendar_id)
    cal.updated_at = datetime.now(UTC)
    return {"rows": [_row(r) for r in changed.values()], "deleted": deleted}


# ---------------- import ----------------
def _file(file: UploadFile) -> tuple[bytes, list]:
    data = file.file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ApiError(413, "too_large", "File is larger than 15 MB")
    try:
        return data, S.read_workbook(data, file.filename or "")
    except ValueError as e:
        raise ApiError(422, "bad_file", str(e))
    except ImportError:
        raise ApiError(422, "bad_file", "Reading .xls files needs the xlrd package on the server")
    except Exception:
        raise ApiError(422, "bad_file", "Couldn't read that file. Is it a valid Excel workbook?")


def _tabs_with_cols(db: Db, cid: uuid.UUID) -> list[dict]:
    return [_tab_out(db, t) for t in db.scalars(select(SheetTab).where(SheetTab.calendar_id == cid).order_by(SheetTab.position))]


@router.post("/calendars/{calendar_id}/sheet-import/preview")
def import_preview(calendar_id: uuid.UUID, file: UploadFile = File(...), header_rows: str = Form("{}"), m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    """Step 1-3: every worksheet in the file with its detected header row, inferred column types, a preview, and a suggested mapping."""
    c = _sheet_cal(db, m.workspace_id, calendar_id)
    _, parsed = _file(file)
    try:
        hr = {k: int(v) for k, v in json.loads(header_rows).items()}
    except (ValueError, TypeError):
        raise ApiError(422, "bad_request", "Invalid header rows")
    tabs = _tabs_with_cols(db, c.id)
    out = []
    for p in parsed:
        a = S.analyse(p, hr.get(p["name"]))
        tab = next((t for t in tabs if t["name"].lower() == p["name"].lower()), None)
        by_name = {S._norm_name(x["name"]): x["key"] for x in (tab["columns"] if tab else [])}
        for col in a["columns"]:
            key = by_name.get(S._norm_name(col["name"]))
            col["suggest"] = {"action": "map", "key": key} if key else {"action": "new"}
        a["suggested_target"] = tab["id"] if tab else None
        out.append(a)
    return {"filename": file.filename, "sheets": out, "worksheets": tabs}


def _resolve(db: Db, c: Calendar, parsed: list, cfg: dict):
    by_name = {p["name"]: p for p in parsed}
    res = []
    for sc in cfg.get("sheets", []):
        if not sc.get("include", True):
            continue
        p = by_name.get(sc.get("name"))
        if not p:
            raise ApiError(422, "bad_config", f"Worksheet “{sc.get('name')}” is not in the file")
        tab = None
        if sc.get("target") not in (None, "new"):
            try:
                tab = _sheet(db, c.workspace_id, uuid.UUID(sc["target"]))
            except ValueError:
                raise ApiError(422, "bad_config", "Invalid target worksheet")
            if tab.calendar_id != c.id:
                raise ApiError(404, "not_found", "Worksheet not found")
        cols = [_col(x) for x in _cols(db, tab.id)] if tab else None
        ex = [{"id": str(r.id), "cells": r.cells or {}} for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == tab.id))] if tab else None
        res.append((sc, p, tab, S.plan_sheet(p, sc, cols, ex)))
    if not res:
        raise ApiError(422, "bad_config", "Select at least one worksheet")
    return res


def _summary(res) -> list[dict]:
    out = []
    for sc, p, tab, pl in res:
        mods = [{"row_id": r["id"], "changes": [{"column": x["column"], "old": x["old"], "new": x["new"]} for x in r["changes"]]} for r in pl["rows"] if r["op"] == "update"][:50]
        out.append({"name": p["name"], "target": str(tab.id) if tab else "new", "target_name": tab.name if tab else (sc.get("new_name") or p["name"]), "diff": pl["diff"], "warnings": pl["warnings"], "synced": pl["synced"],
                    "has_ids": pl["has_ids"], "new_columns": [c["name"] for c in pl["columns_new"]], "preview": [r["cells"] for r in pl["rows"][:15]], "modified": mods,
                    "needs_confirmation": bool(tab and (pl["diff"]["modified"] or (sc.get("delete_missing") and pl["diff"]["deleted"])))})
    return out


def _cfg(config: str) -> dict:
    try:
        cfg = json.loads(config)
        assert isinstance(cfg, dict)
        return cfg
    except (ValueError, AssertionError):
        raise ApiError(422, "bad_config", "Invalid import settings")


@router.post("/calendars/{calendar_id}/sheet-import/plan")
def import_plan(calendar_id: uuid.UUID, file: UploadFile = File(...), config: str = Form(...), m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    """Step 4-5 (and the re-import comparison): validation warnings plus new / modified / deleted / unchanged counts. Changes nothing."""
    c = _sheet_cal(db, m.workspace_id, calendar_id)
    _, parsed = _file(file)
    return {"sheets": _summary(_resolve(db, c, parsed, _cfg(config)))}


@router.post("/calendars/{calendar_id}/sheet-import")
def import_commit(calendar_id: uuid.UUID, file: UploadFile = File(...), config: str = Form(...), m: WorkspaceMember = Depends(write), user: User = Depends(current_user), db: Db = Depends(get_db)):
    """Step 6: applies the plan in one transaction. Existing rows are only changed or removed when the user confirmed it."""
    c = _sheet_cal(db, m.workspace_id, calendar_id)
    _, parsed = _file(file)
    cfg = _cfg(config)
    res = _resolve(db, c, parsed, cfg)
    summ = _summary(res)
    if any(s["needs_confirmation"] for s in summ) and not cfg.get("confirm"):
        raise ApiError(409, "confirmation_required", "This import changes existing rows. Review the comparison and confirm.")
    done = []
    for (sc, p, tab, pl), sm in zip(res, summ):
        if tab is None:
            tab = _new_tab(db, c, sc.get("new_name") or p["name"], pl["columns_new"], {"preamble": pl["preamble"]} if pl["preamble"] else {})
            base = 0
        else:
            start = (db.scalar(select(func.max(SheetColumn.position)).where(SheetColumn.worksheet_id == tab.id)) or -1) + 1
            _add_cols(db, tab, pl["columns_new"], start)
            base = db.scalar(select(func.max(SheetRow.position)).where(SheetRow.worksheet_id == tab.id)) or 0
        by_id = {str(r.id): r for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == tab.id))} if pl["synced"] else {}
        n = 0
        for r in pl["rows"]:
            if r["op"] == "add":
                n += 1
                db.add(SheetRow(worksheet_id=tab.id, calendar_id=c.id, workspace_id=c.workspace_id, position=base + n * GAP, cells=r["cells"], links=r["links"]))
            elif r["op"] == "update":
                row = by_id[r["id"]]
                cells = dict(row.cells or {})
                for ch in r["changes"]:
                    cells.pop(ch["key"], None) if ch["new"] is None else cells.__setitem__(ch["key"], ch["new"])
                row.cells, row.updated_at = cells, datetime.now(UTC)
        if sc.get("delete_missing") and cfg.get("confirm"):
            for rid in pl["deleted"]:
                db.delete(by_id[rid])
        done.append({"worksheet": tab.name, "added": pl["diff"]["new"], "updated": pl["diff"]["modified"], "deleted": pl["diff"]["deleted"] if sc.get("delete_missing") else 0, "unchanged": pl["diff"]["unchanged"],
                     "warnings": {k: v["count"] for k, v in pl["warnings"].items()}})
    db.add(SheetImport(calendar_id=c.id, workspace_id=c.workspace_id, user_id=user.id, filename=(file.filename or "")[:255], summary={"sheets": done}))
    _event(db, c, user, "imported", f"{file.filename}: " + ", ".join(f"{d['worksheet']} +{d['added']}/~{d['updated']}" for d in done))
    return {"imported": done}


@router.get("/calendars/{calendar_id}/sheet-imports")
def import_history(calendar_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    _sheet_cal(db, m.workspace_id, calendar_id)
    rows_ = db.execute(select(SheetImport, User.full_name).outerjoin(User, User.id == SheetImport.user_id).where(SheetImport.calendar_id == calendar_id).order_by(SheetImport.created_at.desc()).limit(50)).all()
    return [{"id": str(j.id), "filename": j.filename, "user": n or "", "created_at": j.created_at, "summary": j.summary} for j, n in rows_]


# ---------------- export ----------------
class ExportIn(BaseModel):
    calendar_ids: list[uuid.UUID] = Field(min_length=1, max_length=20)
    sheet_ids: list[uuid.UUID] | None = None
    row_ids: list[uuid.UUID] | None = None  # selected rows, or the rows left after the user's filters
    column_keys: list[str] | None = None
    include_ids: bool = True  # the hidden _ID column is what lets a later re-import tell new/modified/deleted apart
    template: bool = False


@router.post("/sheet-export")
def export(body: ExportIn, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    sheets, names = [], []
    multi = len(body.calendar_ids) > 1
    for cid in body.calendar_ids:
        c = _sheet_cal(db, m.workspace_id, cid)
        names.append(c.name)
        q = select(SheetTab).where(SheetTab.calendar_id == c.id).order_by(SheetTab.position)
        for t in db.scalars(q):
            if body.sheet_ids and t.id not in body.sheet_ids:
                continue
            cols = [_col(x) for x in _cols(db, t.id) if not body.column_keys or x.key in body.column_keys]
            rq = select(SheetRow).where(SheetRow.worksheet_id == t.id).order_by(SheetRow.position, SheetRow.id)
            if body.row_ids is not None:
                rq = rq.where(SheetRow.id.in_(body.row_ids))
            sheets.append({"title": f"{c.name} - {t.name}" if multi else t.name, "preamble": (t.config or {}).get("preamble"), "columns": cols, "rows": [_row(r) for r in db.scalars(rq)]})
    if not sheets:
        raise ApiError(422, "nothing_to_export", "No worksheets match the export options")
    wb = S.build_workbook(sheets, include_ids=body.include_ids, template=body.template)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    slug = re.sub(r"[^A-Za-z0-9]+", "-", names[0] if len(names) == 1 else "calendars").strip("-").lower() or "calendar"
    fn = f"{slug}-template.xlsx" if body.template else f"{slug}.xlsx"
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{fn}"'})
