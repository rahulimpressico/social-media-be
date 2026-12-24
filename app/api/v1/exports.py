"""Excel downloads for the lists that live outside the generic modules (brands, team, users)."""
from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.api.deps import membership, super_admin
from app.db.session import get_db
from app.models import Brand, Competitor, User, Workspace, WorkspaceMember
from app.services.export import xlsx_response

router = APIRouter(tags=["exports"])
view = membership("workspace.view")


@router.get("/workspaces/{workspace_id}/brands/export")
def brands_export(m: WorkspaceMember = Depends(membership("clients.view")), db: Db = Depends(get_db)):
    brands = [b for b in db.scalars(select(Brand).where(Brand.workspace_id == m.workspace_id).order_by(Brand.name)) if m.scope is None or b.id in m.scope]
    names = {b.id: b.name for b in brands}
    comps = [c for c in db.scalars(select(Competitor).where(Competitor.workspace_id == m.workspace_id).order_by(Competitor.name)) if c.brand_id in names]
    n = {b.id: sum(1 for c in comps if c.brand_id == b.id) for b in brands}
    return xlsx_response("brands.xlsx", {
        "Brands": (["Name", "Website", "Industry", "Description", "Competitors"], [[b.name, b.website, b.industry, b.description, n[b.id]] for b in brands]),
        "Competitors": (["Brand", "Competitor", "Website", "Industry", "Description", "Research status", "Profiles"],
                        [[names.get(c.brand_id, ""), c.name, c.website, c.industry, c.description, c.research_status, [f"{p.platform}: {p.handle or p.canonical_url}" for p in c.profiles]] for c in comps]),
    })


@router.get("/workspaces/{workspace_id}/members/export")
def members_export(m: WorkspaceMember = Depends(membership("users.view")), db: Db = Depends(get_db)):
    rows = db.scalars(select(WorkspaceMember).where(WorkspaceMember.workspace_id == m.workspace_id).order_by(WorkspaceMember.created_at)).all()
    return xlsx_response("team.xlsx", {"Team": (["Name", "Email", "Role", "Joined"], [[r.user.full_name, r.user.email, r.role, r.created_at.date().isoformat()] for r in rows])})


@router.get("/admin/users/export")
def users_export(_: User = Depends(super_admin), db: Db = Depends(get_db)):
    users = db.scalars(select(User).order_by(User.created_at.desc())).all()
    ms = db.execute(select(WorkspaceMember.user_id, WorkspaceMember.role, Workspace.name).join(Workspace, Workspace.id == WorkspaceMember.workspace_id)).all()
    by: dict = {}
    for uid, role, wn in ms:
        by.setdefault(uid, []).append(f"{wn} ({role})")
    return xlsx_response("users.xlsx", {"Users": (["Name", "Email", "Role", "Active", "Email verified", "Registered", "Workspaces"],
                                                   [[u.full_name, u.email, "SUPER_ADMIN" if u.is_super_admin else "User", u.is_active, u.email_verified, u.created_at.date().isoformat(), by.get(u.id, [])] for u in users])})
