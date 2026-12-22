import io
import json
from datetime import date

import openpyxl
import pytest
from openpyxl.worksheet.datavalidation import DataValidation

from app.services import sheet_io as S
from tests.conftest import setup_ws


def P(wid): return f"/api/v1/workspaces/{wid}"


def book(rows=None, title=True, ws_name="Plan"):
    """A workbook shaped like the real calendar: title row above the header, dates only on the first row of each day, blank separator rows, a hyperlink whose text differs from its target."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = ws_name
    r0 = 1
    if title:
        ws["D1"] = "Content calendar for instagram"
        ws.merge_cells("D1:G1")
        r0 = 2
    for j, h in enumerate(["Date", "Day", "Platform", "Hook", "Reference", "Status"], 1):
        ws.cell(r0, j, h)
    data = rows or [
        (date(2026, 12, 1), "Tuesday", "Instagram", "Mesotherapy", "https://x.com/a", "done"),
        (None, None, "Youtube", "Second item same day", "see doc", None),
        (None, None, None, None, None, None),  # blank separator row
        (date(2026, 12, 2), "Wednesday", "Instagram", "Skin", None, "draft"),
    ]
    for i, row in enumerate(data, r0 + 1):
        for j, v in enumerate(row, 1):
            ws.cell(i, j, v)
    ws.cell(r0 + 2, 5).hyperlink = "https://docs.google.com/doc1"
    dv = DataValidation(type="list", formula1='"Instagram,Youtube,Pinterest"')
    dv.add(f"C{r0 + 1}:C{r0 + 50}")
    ws.add_data_validation(dv)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def up(data, name="cal.xlsx"): return {"file": (name, io.BytesIO(data))}


def mk(client, h, wid, template="custom", name="C"):
    return client.post(f"{P(wid)}/sheet-calendars", headers=h, json={"name": name, "template": template}).json()


def full_import(client, h, wid, cid, data, tweak=None):
    pv = client.post(f"{P(wid)}/calendars/{cid}/sheet-import/preview", headers=h, files=up(data)).json()
    sheets = []
    for s in pv["sheets"]:
        sheets.append({"name": s["name"], "header_row": s["header_row"], "target": s["suggested_target"] or "new", "keep_blank_rows": True,
                       "columns": [{"index": c["index"], "name": c["name"], "type": c["type"], **c["suggest"]} for c in s["columns"]]})
    cfg = {"sheets": sheets}
    if tweak:
        tweak(cfg)
    return pv, cfg


def test_create_calendar_manually_edit_cells_and_custom_columns(client):
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "instagram", "Brand plan")
    assert cal["layout"] == "sheet"
    sh = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()
    tab = sh["sheets"][0]
    assert [c["name"] for c in tab["columns"]][:3] == ["Date", "Day", "Platform"] and len(tab["columns"]) == 15
    sid, cols = tab["id"], {c["name"]: c["key"] for c in tab["columns"]}
    # add rows + edit cells (atomic batch)
    r = client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "add", "cells": {cols["Date"]: "2026-12-01", cols["Platform"]: "Instagram"}}, {"op": "add"}]}).json()
    a, b = r["rows"][0]["id"], r["rows"][1]["id"]
    assert r["rows"][0]["cells"][cols["Date"]] == "2026-12-01" and r["rows"][0]["position"] < r["rows"][1]["position"]
    # type validation is enforced on the server
    bad = client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "set", "id": a, "cells": {cols["Date"]: "not a date"}}]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_cell"
    bad = client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "set", "id": a, "cells": {cols["Platform"]: "Myspace"}}]})
    assert bad.status_code == 422
    # custom column: add, rename, change type, options, required, reorder, hide, delete
    c = client.post(f"{P(wid)}/sheets/{sid}/columns", headers=h, json={"name": "Budget", "type": "number", "validation": {"min": 0, "max": 100}, "after_key": cols["Date"]}).json()
    assert client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "set", "id": a, "cells": {c["key"]: 500}}]}).status_code == 422
    assert client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "set", "id": a, "cells": {c["key"]: "42"}}]}).json()["rows"][0]["cells"][c["key"]] == 42
    client.patch(f"{P(wid)}/sheets/{sid}/columns/{c['key']}", headers=h, json={"name": "Spend", "width": 300, "hidden": True, "required": True})
    tab = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]
    names = [x["name"] for x in tab["columns"]]
    assert names[1] == "Spend" and tab["columns"][1]["width"] == 300 and tab["columns"][1]["hidden"]
    assert client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "set", "id": a, "cells": {c["key"]: None}}]}).status_code == 422  # required
    keys = [x["key"] for x in tab["columns"]]
    keys.append(keys.pop(1))
    client.put(f"{P(wid)}/sheets/{sid}/columns-order", headers=h, json={"keys": keys})
    assert [x["name"] for x in client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]["columns"]][-1] == "Spend"
    assert client.delete(f"{P(wid)}/sheets/{sid}/columns/{c['key']}", headers=h).status_code == 204
    assert c["key"] not in client.get(f"{P(wid)}/sheets/{sid}/rows", headers=h).json()[0]["cells"]
    # insert between + delete + restore (what undo does)
    mid = client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "add", "after": a, "cells": {cols["Topic"]: "between"}}]}).json()["rows"][0]
    ids = [r["id"] for r in client.get(f"{P(wid)}/sheets/{sid}/rows", headers=h).json()]
    assert ids == [a, mid["id"], b]
    client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "delete", "id": mid["id"]}]})
    client.post(f"{P(wid)}/sheets/{sid}/ops", headers=h, json={"ops": [{"op": "add", "id": mid["id"], "position": mid["position"], "cells": mid["cells"], "defaults": False}]})
    assert [r["id"] for r in client.get(f"{P(wid)}/sheets/{sid}/rows", headers=h).json()] == ids


def test_import_preserves_structure_and_hyperlinks(client):
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "none")
    pv, cfg = full_import(client, h, wid, cal["id"], book())
    s = pv["sheets"][0]
    assert s["header_row"] == 2 and [c["name"] for c in s["columns"]] == ["Date", "Day", "Platform", "Hook", "Reference", "Status"]
    assert s["preamble"] == [["", "", "", "Content calendar for instagram"]] and s["columns"][0]["type"] == "date"
    plan = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import/plan", headers=h, files=up(book()), data={"config": json.dumps(cfg)}).json()["sheets"][0]
    assert plan["diff"]["new"] == 4 and not plan["needs_confirmation"]
    r = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(book()), data={"config": json.dumps(cfg)})
    assert r.status_code == 200, r.text
    tab = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]
    key = {c["name"]: c["key"] for c in tab["columns"]}
    rows = client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()
    assert len(rows) == 4  # blank separator row kept, nothing merged or filled
    assert rows[0]["cells"][key["Date"]] == "2026-12-01"
    assert key["Date"] not in rows[1]["cells"] and key["Day"] not in rows[1]["cells"]  # blank cells are NOT filled down
    assert rows[2]["cells"] == {}
    assert rows[1]["links"][key["Reference"]] == "https://docs.google.com/doc1" and rows[1]["cells"][key["Reference"]] == "see doc"
    plat = next(c for c in tab["columns"] if c["name"] == "Platform")
    assert plat["type"] == "dropdown" and {"Instagram", "Youtube", "Pinterest"} <= set(plat["options"])
    assert tab["config"]["date_col"] == key["Date"] and tab["config"]["preamble"] == [["", "", "", "Content calendar for instagram"]]
    assert client.get(f"{P(wid)}/calendars/{cal['id']}/sheet-imports", headers=h).json()[0]["summary"]["sheets"][0]["added"] == 4


def test_import_validation_warnings_never_drop_data(client):
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "none")
    data = book([(date(2026, 1, 1), "Mon", "Instagram", "a", "https://ok.com", "done"), ("31/02/2026", "Tue", "Instagram", "a", "not a url", "done"), (date(2026, 1, 1), "Mon", "Instagram", "a", "https://ok.com", "done")])
    pv, cfg = full_import(client, h, wid, cal["id"], data)
    for c in cfg["sheets"][0]["columns"]:
        if c["name"] == "Date":
            c["type"] = "date"
        if c["name"] == "Reference":
            c["type"] = "url"
    w = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import/plan", headers=h, files=up(data), data={"config": json.dumps(cfg)}).json()["sheets"][0]["warnings"]
    assert w["invalid_date"]["count"] == 1 and w["invalid_url"]["count"] == 1 and w["duplicate"]["count"] == 1
    client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(data), data={"config": json.dumps(cfg)})
    tab = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]
    rows = client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()
    dk = next(c["key"] for c in tab["columns"] if c["name"] == "Date")
    assert len(rows) == 3 + 0 and rows[1]["cells"][dk] == "31/02/2026"  # the invalid value is kept as typed, only flagged


def test_export_roundtrip_and_reimport_diff(client):
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "none")
    pv, cfg = full_import(client, h, wid, cal["id"], book())
    client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(book()), data={"config": json.dumps(cfg)})
    tab = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]
    key = {c["name"]: c["key"] for c in tab["columns"]}
    # edit in the UI -> reflected in export
    rows = client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()
    client.post(f"{P(wid)}/sheets/{tab['id']}/ops", headers=h, json={"ops": [{"op": "set", "id": rows[0]["id"], "cells": {key["Hook"]: "EDITED"}}]})
    ex = client.post(f"{P(wid)}/sheet-export", headers=h, json={"calendar_ids": [cal["id"]]})
    assert ex.status_code == 200 and ex.headers["content-type"].startswith("application/vnd.openxmlformats")
    wb = openpyxl.load_workbook(io.BytesIO(ex.content))
    ws = wb["Plan"]
    assert ws.freeze_panes == "A3" and ws["D1"].value == "Content calendar for instagram" and [c.value for c in ws[2]][:6] == ["Date", "Day", "Platform", "Hook", "Reference", "Status"] and ws["G2"].value == "_ID"
    assert ws["D3"].value == "EDITED" and ws["A3"].value.date() == date(2026, 12, 1) and ws["A3"].number_format == "yyyy-mm-dd"
    assert ws["E4"].value == "see doc" and ws["E4"].hyperlink.target == "https://docs.google.com/doc1"  # link text and target both survive
    assert ws["A5"].value is None and ws.column_dimensions["G"].hidden and ws.auto_filter.ref
    # selected rows / columns / template
    one = client.post(f"{P(wid)}/sheet-export", headers=h, json={"calendar_ids": [cal["id"]], "row_ids": [rows[0]["id"]], "column_keys": [key["Date"], key["Hook"]], "include_ids": False})
    w1 = openpyxl.load_workbook(io.BytesIO(one.content))["Plan"]
    assert w1.max_row == 3 and [c.value for c in w1[2]][:2] == ["Date", "Hook"]
    tpl = openpyxl.load_workbook(io.BytesIO(client.post(f"{P(wid)}/sheet-export", headers=h, json={"calendar_ids": [cal["id"]], "template": True}).content))["Plan"]
    assert tpl["A3"].value is None and tpl["A2"].value == "Date"
    # --- external edit, then re-import the exported file ---
    ws["D3"] = "EDITED IN EXCEL"  # modified
    ws.delete_rows(6)  # last data row removed -> "deleted"
    ws.append([date(2027, 1, 1), "Fri", "Instagram", "brand new", None, None])  # new (no _ID)
    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    pv = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import/preview", headers=h, files=up(data)).json()
    assert pv["sheets"][0]["suggested_target"] == tab["id"] and all(c["suggest"]["action"] == "map" for c in pv["sheets"][0]["columns"] if not c["id_col"])
    cfg = {"sheets": [{"name": "Plan", "header_row": 2, "target": tab["id"], "match": "sync", "keep_blank_rows": True, "delete_missing": False,
                       "columns": [{"index": c["index"], "name": c["name"], "id_col": c["id_col"], **c["suggest"]} for c in pv["sheets"][0]["columns"]]}]}
    plan = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import/plan", headers=h, files=up(data), data={"config": json.dumps(cfg)}).json()["sheets"][0]
    assert plan["diff"] == {"new": 1, "modified": 1, "deleted": 1, "unchanged": 2}
    assert plan["modified"][0]["changes"][0]["new"] == "EDITED IN EXCEL" and plan["needs_confirmation"]
    no = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(data), data={"config": json.dumps(cfg)})
    assert no.status_code == 409 and no.json()["error"]["code"] == "confirmation_required"
    assert len(client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()) == 4  # nothing changed without confirmation
    cfg["confirm"] = True
    assert client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(data), data={"config": json.dumps(cfg)}).status_code == 200
    after = client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()
    assert len(after) == 5 and after[0]["cells"][key["Hook"]] == "EDITED IN EXCEL"  # deleted row is KEPT (delete_missing was off), new row added
    cfg["sheets"][0]["delete_missing"] = True
    client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(data), data={"config": json.dumps(cfg)})
    assert len(client.get(f"{P(wid)}/sheets/{tab['id']}/rows", headers=h).json()) == 4  # now explicitly removed


def test_duplicate_calendar_reuses_structure_and_isolation(client):
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "story", "Story May")
    tab = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"][0]
    client.post(f"{P(wid)}/sheets/{tab['id']}/ops", headers=h, json={"ops": [{"op": "add", "cells": {tab["columns"][1]["key"]: "09:30"}}]})
    d = client.post(f"{P(wid)}/calendars/{cal['id']}/duplicate", headers=h, json={"name": "Story June"}).json()
    t2 = client.get(f"{P(wid)}/calendars/{d['id']}/sheet", headers=h).json()["sheets"][0]
    assert [c["name"] for c in t2["columns"]] == [c["name"] for c in tab["columns"]] and t2["row_count"] == 0
    assert any(c["type"] == "dropdown" and c["options"] for c in t2["columns"])
    assert {c["name"] for c in client.get(f"{P(wid)}/calendars", headers=h).json()} >= {"Story May", "Story June"}


def test_templates_and_coerce():
    assert {"instagram", "monthly", "story", "expert", "campaign", "custom"} <= set(S.TEMPLATES)
    col = lambda t, **k: {"type": t, **k}  # noqa: E731
    assert S.coerce(col("date"), "01/12/2026") == ("2026-12-01", None)
    assert S.coerce(col("checkbox"), "yes") == (True, None) and S.coerce(col("number"), "1,200")[0] == 1200
    assert S.coerce(col("multi_select", options=["a", "b"]), "a, b") == (["a", "b"], None) and S.coerce(col("multi_select", options=["a"]), "z")[1]
    assert S.coerce(col("text", required=True), "  ")[1] == "Required"


@pytest.mark.skipif(not __import__("os").path.exists("/home/rahul.katoch/Downloads/content calendar .xlsx"), reason="reference workbook not present")
def test_real_reference_workbook_imports_all_sheets(client):
    data = open("/home/rahul.katoch/Downloads/content calendar .xlsx", "rb").read()
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "none")
    pv, cfg = full_import(client, h, wid, cal["id"], data)
    assert [s["name"] for s in pv["sheets"]] == ["Harors wellness 2026", "Sheet4", "harors wellness story", "Dr Account"]
    r = client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(data, "content calendar .xlsx"), data={"config": json.dumps(cfg)})
    assert r.status_code == 200, r.text
    sh = client.get(f"{P(wid)}/calendars/{cal['id']}/sheet", headers=h).json()["sheets"]
    assert len(sh) == 4 and all(len(t["columns"]) >= 15 for t in sh)
    main = sh[0]
    rows = client.get(f"{P(wid)}/sheets/{main['id']}/rows", headers=h).json()
    dated = [r for r in rows if main["config"]["date_col"] in r["cells"]]
    assert len(rows) > len(dated) > 20  # continuation rows keep no date of their own


@pytest.mark.skipif(not __import__("os").path.exists("/home/rahul.katoch/Downloads/content calendar .xlsx"), reason="reference workbook not present")
def test_real_workbook_roundtrip_loses_nothing(client):
    """import -> export: every non-blank cell, every hyperlink target and every row position of every worksheet must come back identical."""
    from datetime import datetime

    src_bytes = open("/home/rahul.katoch/Downloads/content calendar .xlsx", "rb").read()
    h, wid = setup_ws(client)
    cal = mk(client, h, wid, "none")
    pv, cfg = full_import(client, h, wid, cal["id"], src_bytes)
    assert client.post(f"{P(wid)}/calendars/{cal['id']}/sheet-import", headers=h, files=up(src_bytes), data={"config": json.dumps(cfg)}).status_code == 200
    out = openpyxl.load_workbook(io.BytesIO(client.post(f"{P(wid)}/sheet-export", headers=h, json={"calendar_ids": [cal["id"]], "include_ids": False}).content))
    src = openpyxl.load_workbook(io.BytesIO(src_bytes), data_only=True)
    norm = lambda v: v.date() if isinstance(v, datetime) else v  # noqa: E731
    for s, a in zip(src.worksheets, pv["sheets"]):
        t = out[s.title]
        n_cmp = 0
        for r in range(1, s.max_row + 1):
            for c in range(1, min(s.max_column, 40) + 1):
                v, w = s.cell(r, c).value, t.cell(r, c).value
                if isinstance(v, str) and not v.strip():
                    v = None  # whitespace-only cells carry no data
                if r == a["header_row"] and v is None and w:
                    continue  # a data column with no header in the source gets a generated name ("Column P")
                if r == a["header_row"] and isinstance(v, str):
                    v, w = v.strip(), (w or "").strip()  # header names are saved trimmed
                assert norm(w) == norm(v), (s.title, r, c, v, w)
                lk = s.cell(r, c).hyperlink
                if lk and lk.target:
                    assert t.cell(r, c).hyperlink and t.cell(r, c).hyperlink.target == lk.target, (s.title, r, c)
                n_cmp += v is not None
        assert n_cmp > 0


def test_old_month_rows_are_purged(client):
    from datetime import date

    from app.db.session import get_db
    from app.main import app
    from app.models import Calendar, SheetRow
    from app.services.retention import purge_expired

    h, wid = setup_ws(client)
    cid = client.post(f"{P(wid)}/sheet-calendars", headers=h, json={"name": "Plan", "template": "instagram"}).json()["id"]
    tab = client.get(f"{P(wid)}/calendars/{cid}/sheet", headers=h).json()["sheets"][0]
    dk = next(c["key"] for c in tab["columns"] if c["name"] == "Date")
    # Nov row, an undated row that inherits Nov, then a Dec row
    ops = [{"op": "add", "cells": {dk: "2026-11-30"}}, {"op": "add", "cells": {}}, {"op": "add", "cells": {dk: "2026-12-02"}}]
    assert client.post(f"{P(wid)}/sheets/{tab['id']}/ops", headers=h, json={"ops": ops}).status_code == 200
    db = next(app.dependency_overrides[get_db]())
    assert purge_expired(db, date(2026, 12, 15)) == 2
    assert [r.cells.get(dk) for r in db.query(SheetRow).all()] == ["2026-12-02"] and db.query(Calendar).count() == 1
