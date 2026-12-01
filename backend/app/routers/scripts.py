"""脚本管理：导入 / 导出 / 转换 / 在线编辑 / 版本 / 触发运行。"""
from __future__ import annotations

import io
import json
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import DataSource, Run, Script, ScriptVersion, User, now
from ..services import runner, script_manager
from ._common import audit, content_disposition, split_tags

router = APIRouter(prefix="/api/scripts", tags=["脚本"])


def _get_script(db: Session, script_id: int) -> Script:
    script = db.get(Script, script_id)
    if not script:
        raise HTTPException(404, "脚本不存在")
    return script


def _json_or_none(text: str | None) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise HTTPException(400, f"JSON 格式错误: {exc}") from exc


@router.get("")
def list_scripts(
    keyword: str = "",
    type: str = "",
    category: str = "",
    enabled: str = "",
    page: int = 1,
    page_size: int = 50,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    query = db.query(Script)
    if enabled != "builtin":
        query = query.filter((Script.builtin == "") | (Script.builtin.is_(None)))
    if keyword:
        like = f"%{keyword}%"
        query = query.filter((Script.name.like(like)) | (Script.code.like(like)) | (Script.description.like(like)))
    if type:
        query = query.filter(Script.type == type)
    if category:
        query = query.filter(Script.category == category)
    if enabled in ("0", "1"):
        query = query.filter(Script.enabled.is_(enabled == "1"))
    total = query.count()
    page = max(1, page)
    page_size = min(200, max(1, page_size))
    items = query.order_by(Script.id.desc()).offset((page - 1) * page_size).limit(page_size).all()

    # 附带最近一次执行情况
    result = []
    for script in items:
        data = script.to_dict()
        last = (
            db.query(Run)
            .filter(Run.script_id == script.id)
            .order_by(Run.id.desc())
            .first()
        )
        data["last_run"] = last.to_dict(with_result=False) if last else None
        data["running_count"] = (
            db.query(Run).filter(Run.script_id == script.id, Run.status.in_(("queued", "running"))).count()
        )
        result.append(data)
    return {"total": total, "items": result, "categories": _categories(db)}


def _categories(db: Session) -> list[str]:
    rows = db.query(Script.category).distinct().all()
    return sorted({row[0] for row in rows if row[0]})


@router.get("/meta")
def meta(_: User = Depends(current_user), db: Session = Depends(db_session)):
    return {
        "types": [
            {"value": "python", "label": "Python 脚本"},
            {"value": "yingdao", "label": "影刀流程"},
            {"value": "sql", "label": "SQL 语句"},
        ],
        "categories": _categories(db),
        "all_tags": sorted({tag for s in db.query(Script.tags).all() for tag in (s[0] or [])}),
    }


# --------------------------------------------------------------------------- #
# 新建 SQL 任务（选数据库连接 + 自己写 SQL）
# --------------------------------------------------------------------------- #
@router.post("")
def create_script(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """新建脚本：支持直接建一条 SQL 任务（在「数据库配置」里连好的库中选一个，SQL 自己写）。

    Python / 影刀脚本请用「导入脚本」上传代码包。
    """
    name = (payload.get("name") or "").strip()
    script_type = (payload.get("type") or "sql").strip().lower()
    if script_type != "sql":
        raise HTTPException(400, "目前支持直接新建 SQL 任务；Python / 影刀脚本请用「导入脚本」")
    if not name:
        raise HTTPException(400, "请填写任务名称")
    sql_text = payload.get("sql_text") or ""
    if not sql_text.strip():
        raise HTTPException(400, "请填写 SQL 语句")
    datasource_id = int(payload.get("datasource_id") or 0)
    if not datasource_id:
        raise HTTPException(400, "请选择要使用的数据库连接")
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据库连接不存在，请先在「数据库配置」里维护")
    if not ds.enabled:
        raise HTTPException(400, f"数据库「{ds.name}」已停用")

    params_template = payload.get("params_template") or {}
    if isinstance(params_template, str):
        params_template = _json_or_none(params_template) or {}
    try:
        script, _info = script_manager.import_package(
            db,
            filename=f"{name}.sql",
            content=sql_text.encode("utf-8"),
            name=name,
            category=payload.get("category") or "SQL 任务",
            description=payload.get("description") or "",
            tags=split_tags(payload.get("tags")),
            script_type="sql",
            params_template=params_template,
            worker_tags=split_tags(payload.get("worker_tags")),
            timeout_seconds=int(payload.get("timeout_seconds") or 0) or None,
            sql_text=sql_text,
            datasource_id=datasource_id,
            note="新建 SQL 任务",
            username=user.username,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit(db, request, user.username, "新建 SQL 任务", f"{script.name} → {ds.name}")
    return script.to_dict()


# --------------------------------------------------------------------------- #
# 导入 / 导出
# --------------------------------------------------------------------------- #
@router.post("/import")
async def import_script(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(""),
    code: str = Form(""),
    category: str = Form("默认分组"),
    description: str = Form(""),
    tags: str = Form(""),
    entrypoint: str = Form(""),
    type: str = Form(""),
    worker_tags: str = Form(""),
    timeout_seconds: int = Form(0),
    concurrency_limit: int = Form(0),
    params_template: str = Form(""),
    required_credentials: str = Form(""),
    sql_text: str = Form(""),
    datasource_id: int = Form(0),
    note: str = Form(""),
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    content = await file.read()
    if not content:
        raise HTTPException(400, "上传文件为空")
    try:
        script, info = script_manager.import_package(
            db,
            filename=file.filename or "upload.py",
            content=content,
            name=name,
            code=code,
            category=category,
            description=description,
            tags=split_tags(tags),
            entrypoint=entrypoint,
            script_type=type,
            params_template=_json_or_none(params_template) or {},
            required_credentials=split_tags(required_credentials),
            worker_tags=split_tags(worker_tags),
            timeout_seconds=timeout_seconds or None,
            concurrency_limit=concurrency_limit if concurrency_limit >= 0 else None,
            sql_text=sql_text,
            datasource_id=datasource_id or None,
            note=note,
            username=user.username,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    script_manager.rebase_manifest(script)
    db.commit()
    audit(db, request, user.username, "导入脚本", script.code, info["detected"])
    return {
        "script": script.to_dict(),
        "detected": info["detected"],
        "version": script.version,
        "message": f"导入成功，识别为 {info['type']} 类型，入口 {info['entrypoint'] or '-'}",
    }


@router.post("/{script_id}/import-version")
async def import_version(
    script_id: int,
    request: Request,
    file: UploadFile = File(...),
    entrypoint: str = Form(""),
    note: str = Form(""),
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    content = await file.read()
    script, info = script_manager.import_package(
        db,
        filename=file.filename or "upload.py",
        content=content,
        entrypoint=entrypoint,
        note=note,
        username=user.username,
        script=script,
    )
    script_manager.rebase_manifest(script)
    db.commit()
    audit(db, request, user.username, "导入新版本", script.code, f"v{script.version}")
    return {"script": script.to_dict(), "detected": info["detected"], "version": script.version}


@router.get("/{script_id}/export")
def export_script(
    script_id: int,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    payload = script_manager.export_zip(script)
    filename = f"{script.code}_v{script.version}.zip"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(filename)},
    )


@router.get("/export-all")
def export_all(
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for script in db.query(Script).all():
            archive.writestr(
                f"{script.code}/manifest.json",
                json.dumps(script_manager.read_manifest(script) or script.to_dict(), ensure_ascii=False, indent=2),
            )
            archive.writestr(f"{script.code}/config.json", json.dumps(script.to_dict(), ensure_ascii=False, indent=2))
            base = script.package_dir
            from pathlib import Path

            root = Path(base or "")
            if root.exists():
                for path in root.rglob("*"):
                    if path.is_file():
                        rel = path.relative_to(root).as_posix()
                        archive.write(path, f"{script.code}/files/{rel}")
    buffer.seek(0)
    return StreamingResponse(
        buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": content_disposition(f"all_scripts_{now().strftime('%Y%m%d%H%M')}.zip")
        },
    )


# --------------------------------------------------------------------------- #
@router.get("/{script_id}")
def get_script(script_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    script = _get_script(db, script_id)
    data = script.to_dict()
    data["manifest"] = script_manager.read_manifest(script)
    data["files"] = script_manager.list_files(script)
    data["versions"] = [v.to_dict() for v in script_manager_versions(db, script_id)]
    return data


def script_manager_versions(db: Session, script_id: int):
    return (
        db.query(ScriptVersion)
        .filter(ScriptVersion.script_id == script_id)
        .order_by(ScriptVersion.version.desc())
        .all()
    )


@router.put("/{script_id}")
def update_script(
    script_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    for field in ("name", "category", "description", "entrypoint", "type", "sql_text"):
        if field in payload and payload[field] is not None:
            setattr(script, field, payload[field])
    if "tags" in payload:
        script.tags = split_tags(payload["tags"])
    if "worker_tags" in payload:
        script.worker_tags = split_tags(payload["worker_tags"])
    if "required_credentials" in payload:
        script.required_credentials = split_tags(payload["required_credentials"])
    if "params_template" in payload:
        value = payload["params_template"]
        script.params_template = _json_or_none(value) if isinstance(value, str) else (value or {})
    if "timeout_seconds" in payload and payload["timeout_seconds"]:
        script.timeout_seconds = int(payload["timeout_seconds"])
    if "concurrency_limit" in payload and payload["concurrency_limit"] is not None:
        script.concurrency_limit = int(payload["concurrency_limit"])
    if "enabled" in payload:
        script.enabled = bool(payload["enabled"])
    if "datasource_id" in payload:
        script.datasource_id = int(payload["datasource_id"] or 0) or None
    script.updated_at = now()
    db.commit()
    try:
        script_manager.rebase_manifest(script)
        db.commit()
    except Exception:
        pass
    audit(db, request, user.username, "修改脚本", script.code)
    return script.to_dict()


@router.delete("/{script_id}")
def delete_script(
    script_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    running = db.query(Run).filter(Run.script_id == script_id, Run.status.in_(("queued", "running"))).count()
    if running:
        raise HTTPException(400, f"该脚本还有 {running} 个任务在执行，请先取消")
    code = script.code
    db.delete(script)
    db.commit()
    audit(db, request, user.username, "删除脚本", code)
    return {"ok": True}


# --------------------------------------------------------------------------- #
# 版本 / 文件 / 转换
# --------------------------------------------------------------------------- #
@router.get("/{script_id}/versions")
def list_versions(script_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    return [v.to_dict() for v in script_manager_versions(db, script_id)]


@router.post("/{script_id}/rollback")
def rollback(
    script_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    version = int(payload.get("version") or 0)
    target = (
        db.query(ScriptVersion)
        .filter(ScriptVersion.script_id == script_id, ScriptVersion.version == version)
        .first()
    )
    if not target:
        raise HTTPException(404, "版本不存在")
    from pathlib import Path

    if not Path(target.package_dir).exists():
        raise HTTPException(400, "该版本的脚本包已被清理，无法回滚")
    script.package_dir = target.package_dir
    script.version = version
    script.updated_at = now()
    db.commit()
    script_manager.rebase_manifest(script)
    db.commit()
    audit(db, request, user.username, "版本回滚", script.code, f"v{version}")
    return script.to_dict()


@router.get("/{script_id}/files")
def list_files(script_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    script = _get_script(db, script_id)
    return script_manager.list_files(script)


@router.get("/{script_id}/file")
def read_file(
    script_id: int,
    path: str,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    try:
        return script_manager.read_file(script, path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.put("/{script_id}/file")
def write_file(
    script_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    path = payload.get("path") or ""
    if not path:
        raise HTTPException(400, "缺少文件路径")
    try:
        info = script_manager.write_file(script, path, payload.get("content") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    audit(db, request, user.username, "编辑脚本文件", f"{script.code}/{path}")
    return info


@router.delete("/{script_id}/file")
def delete_file(
    script_id: int,
    path: str,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    script = _get_script(db, script_id)
    try:
        script_manager.delete_path(script, path)
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    audit(db, request, user.username, "删除脚本文件", f"{script.code}/{path}")
    return {"ok": True}


@router.get("/{script_id}/manifest")
def get_manifest(script_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    script = _get_script(db, script_id)
    return script_manager.read_manifest(script)


@router.post("/{script_id}/convert")
def convert_script(
    script_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """重新执行一次标准化转换（重新生成运行时适配层与 manifest）。"""
    script = _get_script(db, script_id)
    try:
        manifest = script_manager.rebase_manifest(script)
    except Exception as exc:
        raise HTTPException(400, f"转换失败: {exc}") from exc
    db.commit()
    audit(db, request, user.username, "重新转换脚本", script.code)
    return {"manifest": manifest, "files": script_manager.list_files(script)}


# --------------------------------------------------------------------------- #
# 触发运行
# --------------------------------------------------------------------------- #
@router.post("/{script_id}/run")
def run_script(
    script_id: int,
    payload: dict | None = None,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    payload = payload or {}
    script = _get_script(db, script_id)
    params = dict(script.params_template or {})
    params.update(payload.get("params") or {})
    try:
        run = runner.create_run(
            db,
            script,
            params,
            trigger_type="manual" if not payload.get("api") else "api",
            triggered_by=user.username,
            priority=int(payload.get("priority") or 0),
            timeout_seconds=int(payload.get("timeout_seconds") or 0) or None,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "手动执行脚本", script.code, f"run#{run.id}")
    data = run.to_dict()
    wait = int(payload.get("wait_seconds") or 0)
    if wait > 0:
        deadline = time.time() + min(wait, 600)
        while time.time() < deadline:
            db.expire_all()
            current = db.get(Run, run.id)
            if current.status not in ("queued", "running"):
                return current.to_dict()
            time.sleep(0.8)
    return data


@router.post("/batch-run")
def batch_run(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """批量并行触发多个脚本。"""
    ids = payload.get("script_ids") or []
    if not ids:
        raise HTTPException(400, "请选择要执行的脚本")
    batch_id = uuid.uuid4().hex
    runs = []
    for script_id in ids:
        script = db.get(Script, int(script_id))
        if not script or not script.enabled:
            continue
        params = dict(script.params_template or {})
        params.update(payload.get("params") or {})
        run = runner.create_run(
            db,
            script,
            params,
            trigger_type="manual",
            triggered_by=user.username,
            batch_id=batch_id,
        )
        runs.append(run.to_dict())
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "批量执行", batch_id, f"{len(runs)} 个脚本")
    return {"batch_id": batch_id, "runs": runs, "count": len(runs)}
