"""Media storage behind four functions (save, delete, response, save_document): database rows by default, local disk optionally.
An S3/GCS backend can replace this file without touching callers."""
import uuid
from pathlib import Path
from typing import BinaryIO

from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session as Db

from app.core.config import get_settings
from app.models import StoredFile
from app.services.errors import ApiError

# Content type is decided by sniffing the bytes, never by the client's filename or header.
IMAGE_MAX, VIDEO_MAX = 10 * 1024 * 1024, 200 * 1024 * 1024
DB_VIDEO_MAX = 25 * 1024 * 1024  # whole files are held in memory and in Postgres, so videos are capped lower than on disk


def _db_mode() -> bool:
    return get_settings().media_backend == "db"


def sniff(head: bytes) -> tuple[str, str] | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    if head[:4] == b"GIF8":
        return "image/gif", "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", "webp"
    if head[4:8] == b"ftyp":
        return ("video/quicktime", "mov") if head[8:12] == b"qt  " else ("video/mp4", "mp4")
    return None


def _path(key: str) -> Path:
    return Path(get_settings().media_dir) / key


def save(workspace_id: uuid.UUID, f: BinaryIO, db: Db) -> tuple[str, str, int]:
    """Validates + streams to disk. Returns (storage_key, mime, size)."""
    head = f.read(16)
    kind = sniff(head)
    if not kind:
        raise ApiError(415, "unsupported_type", "Only JPEG, PNG, GIF, WebP, MP4 and MOV files are allowed")
    mime, ext = kind
    limit = IMAGE_MAX if mime.startswith("image/") else (DB_VIDEO_MAX if _db_mode() else VIDEO_MAX)
    key = f"{workspace_id}/{uuid.uuid4().hex}.{ext}"
    if _db_mode():
        data = head + f.read(limit - len(head) + 1)
        if len(data) > limit:
            raise ApiError(413, "too_large", f"File exceeds the {limit // (1024 * 1024)} MB limit for {mime.split('/')[0]}s")
        db.add(StoredFile(key=key, data=data))
        return key, mime, len(data)
    p = _path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    size = len(head)
    try:
        with open(p, "wb") as out:
            out.write(head)
            while chunk := f.read(1024 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ApiError(413, "too_large", f"File exceeds the {limit // (1024 * 1024)} MB limit for {mime.split('/')[0]}s")
                out.write(chunk)
    except BaseException:
        p.unlink(missing_ok=True)
        raise
    return key, mime, size


def response(key: str, db: Db, media_type: str, filename: str | None = None, headers: dict | None = None):
    """Serves a stored file, from the database or the disk."""
    row = db.scalar(select(StoredFile).where(StoredFile.key == key))
    if row:
        h = dict(headers or {})
        if filename:
            h["Content-Disposition"] = f'attachment; filename="{filename}"'
        return Response(row.data, media_type=media_type, headers=h)
    p = _path(key).resolve()
    if not p.is_relative_to(Path(get_settings().media_dir).resolve()) or not p.exists():
        raise ApiError(404, "not_found", "File not found")
    return FileResponse(p, media_type=media_type, filename=filename, headers=headers)


def delete(key: str, db: Db) -> None:
    db.query(StoredFile).filter(StoredFile.key == key).delete()
    _path(key).unlink(missing_ok=True)


# ---- research documents: PDF, DOCX, XLSX (validated by content, not by the client's filename or header) ----
DOC_MAX = 15 * 1024 * 1024
_DOC_MIME = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def save_document(workspace_id: uuid.UUID, f: BinaryIO, filename: str, db: Db) -> tuple[str, str, int]:
    import io
    import zipfile

    data = f.read(DOC_MAX + 1)
    if len(data) > DOC_MAX:
        raise ApiError(413, "too_large", f"Documents can be up to {DOC_MAX // (1024 * 1024)} MB")
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    ok = False
    if ext == "pdf":
        ok = data.startswith(b"%PDF-")
    elif ext in ("docx", "xlsx"):
        try:
            names = zipfile.ZipFile(io.BytesIO(data)).namelist()
            ok = "[Content_Types].xml" in names and any(n.startswith("word/" if ext == "docx" else "xl/") for n in names)
        except zipfile.BadZipFile:
            ok = False
    if not ok:
        raise ApiError(415, "unsupported_type", "Only valid PDF, DOCX and XLSX files are allowed")
    key = f"{workspace_id}/docs/{uuid.uuid4().hex}.{ext}"
    if _db_mode():
        db.add(StoredFile(key=key, data=data))
        return key, _DOC_MIME[ext], len(data)
    p = _path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return key, _DOC_MIME[ext], len(data)
