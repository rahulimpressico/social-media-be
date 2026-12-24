"""Cross-module relationships and version history.

`module_relationships` links any two records (reference <-> idea <-> strategy <-> calendar post <-> campaign ...).
Each record type is registered once here with how to label it and where the UI opens it, so no module needs
its own join table and the frontend never has to know about foreign keys."""
import uuid
from dataclasses import dataclass
from typing import Callable

from sqlalchemy import or_, select
from sqlalchemy.orm import Session as Db

from app.models import (Brand, Calendar, CalendarEntry, Campaign, Competitor, ContentIdea, ItemVersion, MediaAsset, ModuleRelationship, ReferenceItem, ResearchItem, Strategy, Task, User, WorkNote)
from app.services.access import visible
from app.services.errors import ApiError


@dataclass(frozen=True)
class Kind:
    model: type
    title: Callable
    href: Callable
    label: str


def _entry_title(e: CalendarEntry) -> str:
    return f"P-{e.seq:03d} {e.hook or e.description[:50] or e.caption[:50]}".strip()


KINDS: dict[str, Kind] = {
    "note": Kind(WorkNote, lambda o: o.title, lambda o: f"/notes?open={o.id}", "Note"),
    "reference": Kind(ReferenceItem, lambda o: o.title, lambda o: f"/references?open={o.id}", "Reference"),
    "strategy": Kind(Strategy, lambda o: o.name, lambda o: f"/strategies?open={o.id}", "Strategy"),
    "idea": Kind(ContentIdea, lambda o: o.title, lambda o: f"/ideas?open={o.id}", "Idea"),
    "task": Kind(Task, lambda o: o.title, lambda o: f"/tasks?open={o.id}", "Task"),
    "campaign": Kind(Campaign, lambda o: o.name, lambda o: f"/campaigns?open={o.id}", "Campaign"),
    "research": Kind(ResearchItem, lambda o: o.title, lambda o: f"/research?open={o.id}", "Research"),
    "brand": Kind(Brand, lambda o: o.name, lambda o: f"/brands/{o.id}", "Brand"),
    "competitor": Kind(Competitor, lambda o: o.name, lambda o: f"/brands/{o.brand_id}", "Competitor"),
    "calendar": Kind(Calendar, lambda o: o.name, lambda o: f"/calendar/{o.id}", "Calendar"),
    "entry": Kind(CalendarEntry, _entry_title, lambda o: f"/calendar/{o.calendar_id}", "Calendar post"),
    "media": Kind(MediaAsset, lambda o: o.filename, lambda o: "/media", "Media"),
}


def _get(db: Db, wid: uuid.UUID, t: str, i: uuid.UUID, m=None):
    """`m` (the caller's membership) hides records outside their client scope."""
    k = KINDS.get(t)
    if not k:
        raise ApiError(422, "validation_error", f"Unknown record type '{t}'")
    o = db.get(k.model, i)
    if not o or o.workspace_id != wid or (m is not None and not visible(db, m, o)):
        raise ApiError(404, "not_found", f"{k.label} not found")
    return o


def _ordered(a: tuple[str, uuid.UUID], b: tuple[str, uuid.UUID]):
    """Links are undirected: store each pair once, in a stable order."""
    return (a, b) if (a[0], str(a[1])) <= (b[0], str(b[1])) else (b, a)


def link(db: Db, wid: uuid.UUID, a: tuple[str, uuid.UUID], b: tuple[str, uuid.UUID], user: User | None = None, m=None) -> ModuleRelationship:
    if a == b:
        raise ApiError(422, "validation_error", "A record can't be linked to itself")
    _get(db, wid, *a, m=m)
    _get(db, wid, *b, m=m)
    (at, ai), (bt, bi) = _ordered(a, b)
    row = db.scalar(select(ModuleRelationship).where(ModuleRelationship.workspace_id == wid, ModuleRelationship.a_type == at, ModuleRelationship.a_id == ai, ModuleRelationship.b_type == bt, ModuleRelationship.b_id == bi))
    if not row:
        row = ModuleRelationship(workspace_id=wid, a_type=at, a_id=ai, b_type=bt, b_id=bi, created_by=user.id if user else None)
        db.add(row)
        db.flush()
    return row


def linked(db: Db, wid: uuid.UUID, t: str, i: uuid.UUID, m=None) -> list[dict]:
    """Everything linked to a record, with a title and an app URL for each. Links to deleted records are pruned here."""
    rows = db.scalars(select(ModuleRelationship).where(ModuleRelationship.workspace_id == wid, or_(
        (ModuleRelationship.a_type == t) & (ModuleRelationship.a_id == i), (ModuleRelationship.b_type == t) & (ModuleRelationship.b_id == i)))).all()
    out = []
    for r in rows:
        ot, oi = (r.b_type, r.b_id) if (r.a_type, r.a_id) == (t, i) else (r.a_type, r.a_id)
        k = KINDS.get(ot)
        o = db.get(k.model, oi) if k else None
        if not o or o.workspace_id != wid:
            db.delete(r)
            continue
        if m is not None and not visible(db, m, o):
            continue  # linked record belongs to a client this member can't see
        out.append({"link_id": r.id, "type": ot, "id": oi, "label": k.label, "title": k.title(o), "href": k.href(o)})
    return sorted(out, key=lambda x: (x["label"], x["title"].lower()))


def purge(db: Db, t: str, i: uuid.UUID) -> None:
    for r in db.scalars(select(ModuleRelationship).where(or_((ModuleRelationship.a_type == t) & (ModuleRelationship.a_id == i), (ModuleRelationship.b_type == t) & (ModuleRelationship.b_id == i)))):
        db.delete(r)


def titles(db: Db, wid: uuid.UUID, t: str, q: str, limit: int = 20, m=None) -> list[dict]:
    k = KINDS.get(t)
    if not k:
        raise ApiError(422, "validation_error", f"Unknown record type '{t}'")
    rows = db.scalars(select(k.model).where(k.model.workspace_id == wid).order_by(k.model.created_at.desc()).limit(300))
    ql = q.strip().lower()
    return [{"id": o.id, "title": k.title(o)} for o in rows if (not ql or ql in k.title(o).lower()) and (m is None or visible(db, m, o))][:limit]


# ---- version history ----
def record_version(db: Db, wid: uuid.UUID, etype: str, obj, fields: tuple[str, ...], user: User | None) -> None:
    def plain(v):
        return v.isoformat() if hasattr(v, "isoformat") else str(v) if isinstance(v, uuid.UUID) else v

    snap = {f: plain(getattr(obj, f)) for f in fields}
    db.add(ItemVersion(workspace_id=wid, entity_type=etype, entity_id=obj.id, version=obj.version, snapshot=snap, created_by=user.id if user else None))


def versions(db: Db, wid: uuid.UUID, etype: str, eid: uuid.UUID) -> list[dict]:
    rows = db.execute(select(ItemVersion, User.full_name).outerjoin(User, User.id == ItemVersion.created_by).where(ItemVersion.workspace_id == wid, ItemVersion.entity_type == etype, ItemVersion.entity_id == eid).order_by(ItemVersion.version.desc())).all()
    return [{"id": v.id, "version": v.version, "snapshot": v.snapshot, "user": n or "Former member", "created_at": v.created_at} for v, n in rows]


def clean_tags(tags: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for t in tags:
        t = t.replace('"', "").replace("'", "").strip().lower()[:30]
        if t:
            seen[t] = None
    return list(seen)[:15]
