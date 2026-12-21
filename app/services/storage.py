"""Local-disk media storage behind three functions, so an S3/GCS backend can replace this file without touching callers."""
import uuid
from pathlib import Path
from typing import BinaryIO

from app.core.config import get_settings
from app.services.errors import ApiError

# Content type is decided by sniffing the bytes, never by the client's filename or header.
IMAGE_MAX, VIDEO_MAX = 10 * 1024 * 1024, 200 * 1024 * 1024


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


def save(workspace_id: uuid.UUID, f: BinaryIO) -> tuple[str, str, int]:
    """Validates + streams to disk. Returns (storage_key, mime, size)."""
    head = f.read(16)
    kind = sniff(head)
    if not kind:
        raise ApiError(415, "unsupported_type", "Only JPEG, PNG, GIF, WebP, MP4 and MOV files are allowed")
    mime, ext = kind
    limit = IMAGE_MAX if mime.startswith("image/") else VIDEO_MAX
    key = f"{workspace_id}/{uuid.uuid4().hex}.{ext}"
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


def open_path(key: str) -> Path:
    p = _path(key).resolve()
    if not p.is_relative_to(Path(get_settings().media_dir).resolve()):
        raise ApiError(404, "not_found", "File not found")
    return p


def delete(key: str) -> None:
    _path(key).unlink(missing_ok=True)


# ---- research documents: PDF, DOCX, XLSX (validated by content, not by the client's filename or header) ----
DOC_MAX = 15 * 1024 * 1024
_DOC_MIME = {"pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def save_document(workspace_id: uuid.UUID, f: BinaryIO, filename: str) -> tuple[str, str, int]:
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
    p = _path(key)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return key, _DOC_MIME[ext], len(data)
