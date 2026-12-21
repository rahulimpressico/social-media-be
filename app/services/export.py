"""Excel downloads. Every list in the app can be exported through this one helper."""
import io

from fastapi.responses import StreamingResponse
from openpyxl import Workbook

from app.services.calendar_io import safe

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def cell(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else "No"
    if isinstance(v, list):
        return "; ".join(f"{x.get('metric', '')}: {x.get('target', '')}".strip(": ") if isinstance(x, dict) else str(x) for x in v)
    return safe(v) if isinstance(v, str) else v


def xlsx_response(filename: str, sheets: dict[str, tuple[list[str], list[list]]]) -> StreamingResponse:
    wb = Workbook()
    wb.remove(wb.active)
    for title, (headers, rows) in sheets.items():
        ws = wb.create_sheet(title[:31])
        ws.append(headers)
        for r in rows:
            ws.append([cell(v) for v in r])
        for i, h in enumerate(headers, start=1):
            ws.column_dimensions[ws.cell(1, i).column_letter].width = min(max(len(h) + 4, 14), 50)
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return StreamingResponse(buf, media_type=XLSX, headers={"Content-Disposition": f'attachment; filename="{filename}"'})
