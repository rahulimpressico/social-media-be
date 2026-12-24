import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile
from pydantic import BaseModel, StringConstraints
from sqlalchemy import String, and_, cast, func, or_, select
from sqlalchemy.orm import Session as Db

from app.api.deps import audit, current_user, membership
from app.core.config import get_settings
from app.db.session import get_db
from app.models import Brand, MediaAsset, MediaFolder, User, WorkspaceMember
from app.schemas import Name, Out
from app.services import storage
from app.services.access import visible
from app.services.errors import ApiError

router = APIRouter(tags=["media"])
view = membership("media.view")
write = membership("media.write")
Tag = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40)]


def sign(asset_id: uuid.UUID) -> str:
    exp = datetime.now(UTC) + timedelta(hours=1)
    return jwt.encode({"media": str(asset_id), "exp": exp}, get_settings().jwt_secret, algorithm="HS256")


class AssetOut(Out):
    id: uuid.UUID
    filename: str
    mime: str
    size: int
    tags: list[str]
    folder_id: uuid.UUID | None
    brand_id: uuid.UUID | None
    created_at: datetime
    url: str = ""  # short-lived signed URL so <img>/<video> work without a bearer header


def _out(a: MediaAsset) -> AssetOut:
    return AssetOut.model_validate(a).model_copy(update={"url": f"/api/v1/media-file/{a.id}?sig={sign(a.id)}"})


class FolderOut(Out):
    id: uuid.UUID
    name: str


class FolderIn(BaseModel):
    name: Name


class AssetPatch(BaseModel):
    tags: list[Tag] | None = None
    folder_id: uuid.UUID | None = None
    brand_id: uuid.UUID | None = None
    filename: Name | None = None
    clear_folder: bool = False
    clear_brand: bool = False


def _check_refs(db: Db, m: WorkspaceMember, folder_id: uuid.UUID | None, brand_id: uuid.UUID | None) -> None:
    wid = m.workspace_id
    if folder_id and not db.scalar(select(MediaFolder.id).where(MediaFolder.id == folder_id, MediaFolder.workspace_id == wid)):
        raise ApiError(404, "not_found", "Folder not found")
    if brand_id and (not db.scalar(select(Brand.id).where(Brand.id == brand_id, Brand.workspace_id == wid)) or (m.scope is not None and brand_id not in m.scope)):
        raise ApiError(404, "not_found", "Brand not found")


@router.get("/workspaces/{workspace_id}/media/folders", response_model=list[FolderOut])
def folders(m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return db.scalars(select(MediaFolder).where(MediaFolder.workspace_id == m.workspace_id).order_by(MediaFolder.name))


@router.post("/workspaces/{workspace_id}/media/folders", response_model=FolderOut, status_code=201)
def create_folder(body: FolderIn, m: WorkspaceMember = Depends(write), db: Db = Depends(get_db)):
    if db.scalar(select(MediaFolder.id).where(MediaFolder.workspace_id == m.workspace_id, MediaFolder.name == body.name)):
        raise ApiError(409, "duplicate", "A folder with that name already exists")
    f = MediaFolder(workspace_id=m.workspace_id, name=body.name)
    db.add(f)
    db.flush()
    return f


@router.delete("/workspaces/{workspace_id}/media/folders/{folder_id}", status_code=204)
def delete_folder(folder_id: uuid.UUID, m: WorkspaceMember = Depends(membership("media.delete")), db: Db = Depends(get_db)):
    f = db.get(MediaFolder, folder_id)
    if not f or f.workspace_id != m.workspace_id:
        raise ApiError(404, "not_found", "Folder not found")
    db.delete(f)  # assets move to "All files" (FK SET NULL)


@router.get("/workspaces/{workspace_id}/media")
def list_media(q: str = "", folder_id: uuid.UUID | None = None, brand_id: uuid.UUID | None = None, kind: str = Query("", pattern="^(image|video)?$"),
               limit: int = Query(40, ge=1, le=100), offset: int = Query(0, ge=0), m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    where = [MediaAsset.workspace_id == m.workspace_id]
    if m.scope is not None:
        where.append(or_(MediaAsset.brand_id.in_(m.scope), and_(MediaAsset.brand_id.is_(None), MediaAsset.uploaded_by == m.user_id)))
    if q:
        like = f"%{q.replace('%', '').replace('_', '')}%"
        where.append(or_(MediaAsset.filename.ilike(like), cast(MediaAsset.tags, String).ilike(like)))
    if folder_id:
        where.append(MediaAsset.folder_id == folder_id)
    if brand_id:
        where.append(MediaAsset.brand_id == brand_id)
    if kind:
        where.append(MediaAsset.mime.like(f"{kind}/%"))
    total = db.scalar(select(func.count()).select_from(MediaAsset).where(*where))
    rows = db.scalars(select(MediaAsset).where(*where).order_by(MediaAsset.created_at.desc()).limit(limit).offset(offset))
    return {"total": total, "items": [_out(a) for a in rows]}


@router.post("/workspaces/{workspace_id}/media", response_model=AssetOut, status_code=201)
def upload(file: UploadFile = File(...), folder_id: str = Form(""), brand_id: str = Form(""), m: WorkspaceMember = Depends(write),
           user: User = Depends(current_user), db: Db = Depends(get_db)):
    try:
        fid, bid = (uuid.UUID(folder_id) if folder_id else None), (uuid.UUID(brand_id) if brand_id else None)
    except ValueError:
        raise ApiError(422, "validation_error", "Invalid folder or brand id")
    _check_refs(db, m, fid, bid)
    key, mime, size = storage.save(m.workspace_id, file.file, db)
    name = (file.filename or "upload").replace("\\", "/").split("/")[-1][:255]
    a = MediaAsset(workspace_id=m.workspace_id, folder_id=fid, brand_id=bid, filename=name, mime=mime, size=size, storage_key=key, tags=[], uploaded_by=user.id)
    db.add(a)
    db.flush()
    audit(db, "media.uploaded", user, m.workspace_id, filename=name)
    return _out(a)


def _asset(db: Db, m: WorkspaceMember, asset_id: uuid.UUID) -> MediaAsset:
    a = db.get(MediaAsset, asset_id)
    if not a or a.workspace_id != m.workspace_id or not visible(db, m, a):
        raise ApiError(404, "not_found", "Asset not found")
    return a


@router.get("/workspaces/{workspace_id}/media/{asset_id}", response_model=AssetOut)
def get_asset(asset_id: uuid.UUID, m: WorkspaceMember = Depends(view), db: Db = Depends(get_db)):
    return _out(_asset(db, m, asset_id))


@router.patch("/workspaces/{workspace_id}/media/{asset_id}", response_model=AssetOut)
def update_asset(asset_id: uuid.UUID, body: AssetPatch, m: WorkspaceMember = Depends(membership("media.edit")), db: Db = Depends(get_db)):
    a = _asset(db, m, asset_id)
    _check_refs(db, m, body.folder_id, body.brand_id)
    if body.tags is not None:
        a.tags = sorted({t.lower() for t in body.tags})
    if body.filename:
        a.filename = body.filename
    if body.folder_id or body.clear_folder:
        a.folder_id = body.folder_id
    if body.brand_id or body.clear_brand:
        a.brand_id = body.brand_id
    return _out(a)


@router.delete("/workspaces/{workspace_id}/media/{asset_id}", status_code=204)
def delete_asset(asset_id: uuid.UUID, m: WorkspaceMember = Depends(membership("media.delete")), user: User = Depends(current_user), db: Db = Depends(get_db)):
    a = _asset(db, m, asset_id)
    db.delete(a)
    db.flush()
    storage.delete(a.storage_key, db)
    audit(db, "media.deleted", user, m.workspace_id, filename=a.filename)


@router.get("/media-file/{asset_id}", include_in_schema=False)
def serve(asset_id: uuid.UUID, sig: str, db: Db = Depends(get_db)):
    try:
        ok = jwt.decode(sig, get_settings().jwt_secret, algorithms=["HS256"]).get("media") == str(asset_id)
    except jwt.PyJWTError:
        ok = False
    a = db.get(MediaAsset, asset_id) if ok else None
    if not a:
        raise ApiError(404, "not_found", "File not found")
    return storage.response(a.storage_key, db, a.mime, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})
