"""Keeps only the current month of content: older posts and rows are deleted daily."""
import asyncio
import logging
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import _init
from app.models import CalendarEntry, SheetColumn, SheetRow, SheetTab

log = logging.getLogger("retention")


def _d(v) -> date | None:
    try:
        return datetime.strptime(str(v)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def purge_expired(db: Session, today: date | None = None) -> int:
    """Deletes posts and sheet rows dated before the 1st of the current month. Calendars, columns and undated rows stay."""
    first = (today or date.today()).replace(day=1)
    n = 0
    for e in db.scalars(select(CalendarEntry).where(CalendarEntry.planned_date < first)).all():
        db.delete(e)
        n += 1
    for t in db.scalars(select(SheetTab)).all():
        col = db.scalars(select(SheetColumn).where(SheetColumn.worksheet_id == t.id, SheetColumn.type == "date").order_by(SheetColumn.position)).first()
        if not col:
            continue
        cur = None  # a date is often typed only on the first row of a day, so later rows inherit it
        for r in db.scalars(select(SheetRow).where(SheetRow.worksheet_id == t.id).order_by(SheetRow.position)).all():
            cur = _d(r.cells.get(col.key)) or cur
            if cur and cur < first:
                db.delete(r)
                n += 1
    db.commit()
    return n


async def purge_daily():
    while True:
        try:
            with _init()() as db:
                n = await asyncio.to_thread(purge_expired, db)
            if n:
                log.info("deleted %s post/row(s) from earlier months", n)
        except Exception:
            log.exception("calendar purge failed")
        await asyncio.sleep(86400)
