"""任务备注与页面截图：每个接口取数任务可上传多张截图、添加多条备注。"""
from __future__ import annotations

import os
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..deps import db_session, require_operator
from ..models import Pipeline, PipelineNote, User
from ._common import audit

router = APIRouter(prefix="/api/pipelines", tags=["任务备注"])

MAX_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


def _dir_of(pipeline_id: int) -> Path:
    path = settings.pipeline_notes_dir / str(pipeline_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


@router.get("/{pipeline_id}/notes")
def list_notes(
    pipeline_id: int,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    if not db.get(Pipeline, pipeline_id):
        raise HTTPException(404, "任务不存在")
    rows = db.query(PipelineNote).filter(PipelineNote.pipeline_id == pipeline_id).order_by(PipelineNote.id).all()
    return {"items": [r.to_dict() for r in rows]}


@router.post("/{pipeline_id}/notes")
async def create_note(
    pipeline_id: int,
    request: Request,
    content: str = Form(""),
    file: UploadFile | None = File(None),
    db: Session = Depends(db_session),
    user: User = Depends(require_operator),
):
    """添加备注（content）或上传一张截图（file），两者可同时提交。"""
    if not db.get(Pipeline, pipeline_id):
        raise HTTPException(404, "任务不存在")
    content = (content or "").strip()
    if not file and not content:
        raise HTTPException(400, "请填写备注或选择截图")

    file_path = ""
    filename = ""
    if file is not None:
        raw = await file.read()
        if len(raw) > MAX_IMAGE_BYTES:
            raise HTTPException(400, "截图不能超过 10MB")
        ext = Path(file.filename or "").suffix.lower()
        if ext not in ALLOWED_EXT:
            raise HTTPException(400, "仅支持 png/jpg/jpeg/gif/webp/bmp 图片")
        filename = re.sub(r'[\\/:*?"<>|]+', "_", file.filename or "screenshot")[:120]
        saved = "{}_{}".format(uuid.uuid4().hex[:12], filename)
        (_dir_of(pipeline_id) / saved).write_bytes(raw)
        file_path = saved

    kind = "image" if file is not None else "note"
    note = PipelineNote(
        pipeline_id=pipeline_id,
        kind=kind,
        content=content or filename,
        file_path=file_path,
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    audit(db, request, user.username, "新增任务备注", str(pipeline_id), content[:200] or filename)
    return note.to_dict()


@router.delete("/{pipeline_id}/notes/{note_id}")
def delete_note(
    pipeline_id: int,
    note_id: int,
    request: Request,
    db: Session = Depends(db_session),
    user: User = Depends(require_operator),
):
    note = db.get(PipelineNote, note_id)
    if not note or note.pipeline_id != pipeline_id:
        raise HTTPException(404, "备注不存在")
    if note.file_path:
        try:
            (_dir_of(pipeline_id) / note.file_path).unlink(missing_ok=True)
        except Exception:
            pass
    db.delete(note)
    db.commit()
    audit(db, request, user.username, "删除任务备注", str(pipeline_id), str(note_id))
    return {"ok": True}


@router.get("/{pipeline_id}/notes/{note_id}/file")
def note_file(
    pipeline_id: int,
    note_id: int,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    note = db.get(PipelineNote, note_id)
    if not note or note.pipeline_id != pipeline_id or not note.file_path:
        raise HTTPException(404, "截图不存在")
    path = _dir_of(pipeline_id) / note.file_path
    if not path.exists():
        raise HTTPException(404, "截图文件已丢失")
    # 显式指定图片 MIME + inline，保证 <img>/blob 方式能正确渲染
    import mimetypes
    media = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return FileResponse(path, media_type=media, content_disposition_type="inline")
