"""Secure multipart file upload handler for evidence snapshots and telemetry logs."""

from __future__ import annotations

import hashlib
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from core.config import BACKEND_DIR, settings
from core.security import require_roles
from database import db_transaction, get_db
from models.event import Event
from models.user import User

router = APIRouter(prefix="/uploads", tags=["File Uploads"])

UPLOAD_DIR = BACKEND_DIR / "data" / "uploads"

ALLOWED_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "application/json": ".json",
    "text/csv": ".csv",
}

MAGIC_PREFIXES = {
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/webp": (b"RIFF",),
}


def _safe_stem(filename: str) -> str:
    stem = Path(filename or "evidence").stem
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", stem).strip("_")
    return cleaned[:40] or "evidence"


def _validate_magic_bytes(content_type: str, data: bytes) -> bool:
    prefixes = MAGIC_PREFIXES.get(content_type)
    if prefixes is None:
        return True
    return any(data.startswith(prefix) for prefix in prefixes)


@router.post("/evidence", status_code=status.HTTP_201_CREATED)
async def upload_evidence(
    file: UploadFile = File(...),
    event_id: int | None = Form(default=None),
    notes: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_roles("admin", "operator")),
):
    content_type = (file.content_type or "").lower().split(";")[0].strip()
    if content_type not in ALLOWED_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Unsupported file type '{content_type}'. Allowed: {sorted(ALLOWED_TYPES)}.",
        )

    data = await file.read()
    if not data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )

    if len(data) > settings.upload_max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.upload_max_bytes} bytes.",
        )

    if not _validate_magic_bytes(content_type, data):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="File content does not match declared media type.",
        )

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    ext = ALLOWED_TYPES[content_type]
    stored_name = f"{_safe_stem(file.filename)}_{uuid.uuid4().hex[:10]}{ext}"
    dest = (UPLOAD_DIR / stored_name).resolve()
    if dest.parent != UPLOAD_DIR.resolve():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid upload destination path.",
        )

    dest.write_bytes(data)
    sha256 = hashlib.sha256(data).hexdigest()

    if event_id is not None:
        event = db.query(Event).filter(Event.id == event_id).first()
        if event is None:
            dest.unlink(missing_ok=True)
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Event {event_id} not found.",
            )
        with db_transaction(db):
            event.snapshot_path = f"/uploads/{stored_name}"

    return {
        "status": "success",
        "file": {
            "filename": stored_name,
            "original_filename": file.filename,
            "content_type": content_type,
            "size_bytes": len(data),
            "sha256": sha256,
            "url": f"/uploads/{stored_name}",
            "uploaded_by": current_user.username,
            "event_id": event_id,
            "notes": notes,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
        },
    }


@router.get("/")
def list_uploads():
    if not UPLOAD_DIR.is_dir():
        return {"status": "success", "files": []}

    items = []
    for path in sorted(UPLOAD_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if path.is_file():
            stat = path.stat()
            items.append(
                {
                    "filename": path.name,
                    "size_bytes": stat.st_size,
                    "url": f"/uploads/{path.name}",
                    "modified_at": datetime.fromtimestamp(
                        stat.st_mtime, tz=timezone.utc
                    ).isoformat(),
                }
            )
    return {"status": "success", "files": items}


@router.get("/{filename}")
def download_upload(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename."
        )
    target = (UPLOAD_DIR / filename).resolve()
    if not target.is_file() or target.parent != UPLOAD_DIR.resolve():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded file not found."
        )
    return FileResponse(target, filename=target.name)


@router.delete("/{filename}", status_code=status.HTTP_204_NO_CONTENT)
def delete_upload(
    filename: str,
    _: User = Depends(require_roles("admin")),
):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid filename."
        )
    target = (UPLOAD_DIR / filename).resolve()
    if not target.is_file() or target.parent != UPLOAD_DIR.resolve():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded file not found."
        )
    target.unlink(missing_ok=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
