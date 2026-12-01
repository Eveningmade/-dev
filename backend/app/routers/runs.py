"""任务执行记录：查询 / 日志 / 结果 / 取消 / 重跑 / 重发通知。"""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import Run, Script, User
from ..services import notifiers, runner
from ._common import audit, content_disposition, page_params, split_tags

router = APIRouter(prefix="/api/runs", tags=["任务"])


def _get_run(db: Session, run_id: int) -> Run:
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    return run


@router.get("")
def list_runs(
    status: str = "",
    kind: str = "",
    script_id: int = 0,
    platform_id: int = 0,
    pipeline_id: int = 0,
    trigger_type: str = "",
    keyword: str = "",
    batch_id: str = "",
    start: str = "",
    end: str = "",
    page: int = 1,
    page_size: int = 20,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    page, page_size = page_params(page, page_size)
    query = db.query(Run)
    if status:
        query = query.filter(Run.status.in_(split_tags(status)))
    if kind:
        query = query.filter(Run.kind.in_(split_tags(kind)))
    if platform_id:
        query = query.filter(Run.platform_id == platform_id)
    if pipeline_id:
        query = query.filter(Run.pipeline_id == pipeline_id)
    if script_id:
        query = query.filter(Run.script_id == script_id)
    if trigger_type:
        query = query.filter(Run.trigger_type == trigger_type)
    if batch_id:
        query = query.filter(Run.batch_id == batch_id)
    if keyword:
        like = f"%{keyword}%"
        query = query.filter((Run.script_name.like(like)) | (Run.triggered_by.like(like)))
    if start:
        query = query.filter(Run.queued_at >= datetime.fromisoformat(start))
    if end:
        query = query.filter(Run.queued_at <= datetime.fromisoformat(end))

    total = query.count()
    items = (
        query.order_by(Run.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    )
    # 列表不带 result：取数任务的 result 里可能有预览/响应样本，几十 MB 会把列表页拖死
    return {"total": total, "page": page, "page_size": page_size,
            "items": [r.to_dict(with_result=False) for r in items]}


@router.get("/overview")
def overview(_: User = Depends(current_user), db: Session = Depends(db_session)):
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def count(status: str | None = None, since: datetime | None = None) -> int:
        query = db.query(func.count(Run.id))
        if status:
            query = query.filter(Run.status == status)
        if since:
            query = query.filter(Run.queued_at >= since)
        return query.scalar() or 0

    durations = [
        row[0]
        for row in db.query(Run.duration_ms)
        .filter(Run.duration_ms > 0, Run.queued_at >= today)
        .limit(1000)
        .all()
    ]
    trend = []
    for offset in range(6, -1, -1):
        day_start = today - timedelta(days=offset)
        day_end = day_start + timedelta(days=1)
        rows = (
            db.query(Run.status, func.count(Run.id))
            .filter(Run.queued_at >= day_start, Run.queued_at < day_end)
            .group_by(Run.status)
            .all()
        )
        mapping = {status: count for status, count in rows}
        trend.append(
            {
                "date": day_start.strftime("%m-%d"),
                "success": mapping.get("success", 0),
                "failed": mapping.get("failed", 0),
                "timeout": mapping.get("timeout", 0),
                "canceled": mapping.get("canceled", 0),
                "total": sum(mapping.values()),
            }
        )

    running = db.query(Run).filter(Run.status == "running").order_by(Run.id.desc()).limit(20).all()
    queue_size = count("queued")
    queued_runs = db.query(Run).filter(Run.status == "queued").order_by(Run.id).limit(20).all()

    return {
        "today": {
            "total": count(since=today),
            "success": count("success", today),
            "failed": count("failed", today),
            "timeout": count("timeout", today),
            "canceled": count("canceled", today),
        },
        "all_time_total": count(),
        "queue_size": queue_size,
        "running_count": count("running"),
        "avg_duration_ms": int(sum(durations) / len(durations)) if durations else 0,
        "trend": trend,
        "running": [r.to_dict(with_result=False) for r in running],
        "queued": [r.to_dict(with_result=False) for r in queued_runs],
        "script_count": db.query(func.count(Script.id)).scalar() or 0,
    }


@router.get("/{run_id}")
def get_run(run_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    run = _get_run(db, run_id)
    data = run.to_dict()
    data["logs"] = runner.read_log(run.id, 0, 60_000)
    return data


@router.get("/{run_id}/logs")
def get_logs(
    run_id: int,
    offset: int = 0,
    limit: int = 200_000,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    run = _get_run(db, run_id)
    data = runner.read_log(run.id, offset, limit)
    data["status"] = run.status
    data["progress"] = run.progress or 0
    return data


@router.get("/{run_id}/log/download")
def download_log(run_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    run = _get_run(db, run_id)
    text = runner.read_log(run.id, 0, 50_000_000)["text"]
    return PlainTextResponse(
        text,
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": content_disposition(f"run_{run_id}.log")},
    )


@router.get("/{run_id}/artifacts/{name}")
def get_artifact(
    run_id: int,
    name: str,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    """下载任务附件（脚本产出的截图、导出文件、接口原始响应、二维表结果等）。"""
    from pathlib import Path as _Path

    from ..config import settings

    run = _get_run(db, run_id)
    safe_name = _Path(name).name
    if not safe_name:
        raise HTTPException(400, "附件名不合法")

    root = runner.artifacts_dir(run.id).resolve()
    target = (root / safe_name).resolve()
    if str(target).startswith(str(root)) and target.is_file():
        return FileResponse(
            str(target),
            media_type="application/octet-stream",
            headers={"Content-Disposition": content_disposition(safe_name)},
        )

    # 兼容早期版本：附件写在脚本包的 _artifacts 目录
    script = db.get(Script, run.script_id) if run.script_id else None
    if script and script.package_dir:
        legacy = (_Path(script.package_dir) / "_artifacts" / safe_name).resolve()
        if legacy.is_file():
            return FileResponse(
                str(legacy),
                media_type="application/octet-stream",
                headers={"Content-Disposition": content_disposition(safe_name)},
            )

    local_worker = runner.local_worker(db)
    if run.worker_id and local_worker and run.worker_id != local_worker.id:
        raise HTTPException(404, f"该任务在节点「{run.worker_name}」上执行，附件保存在该节点机器上")
    raise HTTPException(404, "附件不存在或已被清理")


@router.post("/{run_id}/cancel")
async def cancel_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    run = _get_run(db, run_id)
    if run.status not in ("queued", "running"):
        raise HTTPException(400, "任务已结束，无法取消")
    was_running = run.status == "running"
    run.status = "canceled"
    run.finished_at = datetime.now()
    run.error = (run.error or "") + "\n[人工取消] 由 %s 取消" % user.username
    db.commit()
    killed = await runner.local_executor.cancel(run_id) if was_running else False
    audit(db, request, user.username, "取消任务", f"run#{run_id}", f"kill={killed}")
    return {"ok": True, "killed": killed}


@router.post("/{run_id}/retry")
def retry_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    run = _get_run(db, run_id)
    script = db.get(Script, run.script_id)
    if not script:
        raise HTTPException(400, "原脚本已删除，无法重跑")
    new_run = runner.create_run(
        db,
        script,
        run.params,
        trigger_type="retry",
        triggered_by=user.username,
        timeout_seconds=run.timeout_seconds or None,
    )
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "重跑任务", f"run#{run_id} -> run#{new_run.id}")
    return new_run.to_dict()


@router.post("/{run_id}/notify")
def renofify(
    run_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    run = _get_run(db, run_id)
    results = notifiers.dispatch_run_notifications(db, run)
    db.commit()
    audit(db, request, user.username, "重发通知", f"run#{run_id}")
    return {"results": results}


@router.delete("/{run_id}")
def delete_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    run = _get_run(db, run_id)
    if run.status in ("queued", "running"):
        raise HTTPException(400, "任务未结束，无法删除")
    db.delete(run)
    db.commit()
    audit(db, request, user.username, "删除任务记录", f"run#{run_id}")
    return {"ok": True}


@router.post("/cleanup")
def cleanup(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """清理 N 天前的历史任务记录。"""
    days = int(payload.get("days") or 30)
    keep_status = set(split_tags(payload.get("keep_status") or "running,queued"))
    before = datetime.now() - timedelta(days=days)
    query = db.query(Run).filter(Run.finished_at.isnot(None), Run.finished_at < before)
    if keep_status:
        query = query.filter(~Run.status.in_(keep_status))
    items = query.all()
    for run in items:
        db.delete(run)
    db.commit()
    audit(db, request, user.username, "清理历史任务", f"{len(items)} 条", f"{days} 天前")
    return {"deleted": len(items)}
