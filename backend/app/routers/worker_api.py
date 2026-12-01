"""执行节点（Agent）接口：心跳、领取任务、回传日志与结果、下载脚本包。"""
from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..deps import current_worker, db_session
from ..models import Run, Script, Worker
from ..services import runner, runtime_config, script_manager
from ._common import content_disposition, split_tags

router = APIRouter(prefix="/api/worker", tags=["执行节点接口"])


@router.post("/heartbeat")
def heartbeat(payload: dict, worker: Worker = Depends(current_worker), db: Session = Depends(db_session)):
    worker.host = payload.get("host") or worker.host
    worker.ip = payload.get("ip") or worker.ip
    if payload.get("version"):
        worker.version = payload["version"]
    tags = split_tags(payload.get("tags"))
    if tags and tags != (worker.tags or []):
        worker.tags = tags
    if payload.get("concurrency"):
        worker.concurrency = max(1, int(payload["concurrency"]))
    if payload.get("running") is not None:
        worker.running = max(0, int(payload["running"]))
    worker.status = "online"
    worker.last_heartbeat = datetime.now()
    db.commit()
    return {
        "ok": True,
        "poll_interval": runtime_config.poll_interval(db),
        "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "worker": worker.to_dict(),
        "yingdao_cli": runtime_config.get_effective(db, "yingdao_cli"),
        "yingdao_run_template": runtime_config.get_effective(db, "yingdao_run_template"),
        "python_exe": runtime_config.get_effective(db, "python_exe"),
    }


@router.post("/claim")
def claim(payload: dict, worker: Worker = Depends(current_worker), db: Session = Depends(db_session)):
    limit = max(1, min(20, int(payload.get("limit") or 1)))
    worker.status = "online"
    worker.last_heartbeat = datetime.now()
    db.commit()

    runs = runner.pick_queued_runs(db, worker, limit)
    tasks = []
    for run in runs:
        script = db.get(Script, run.script_id)
        if not script:
            continue
        resolved, _used, missing = script_manager.resolve_params(db, script, run.params)
        if missing:
            runner.finish_run(db, run, "failed", error=f"缺少凭证: {', '.join(missing)}")
            continue
        resolved["_context"].update(
            {
                "run_id": run.id,
                "trigger_type": run.trigger_type,
                "triggered_by": run.triggered_by,
                "node": worker.name,
            }
        )
        run.status = "running"
        run.worker_id = worker.id
        run.worker_name = worker.name
        run.claimed_at = datetime.now()
        db.commit()
        db.refresh(run)

        manifest = script_manager.read_manifest(script)
        timeout = (run.timeout_seconds or 0) or script.timeout_seconds
        tasks.append(
            {
                "run_id": run.id,
                "script": {
                    "id": script.id,
                    "code": script.code,
                    "name": script.name,
                    "type": script.type,
                    "entrypoint": script.entrypoint,
                    "version": script.version,
                    "manifest": manifest,
                },
                "params": resolved,
                "timeout_seconds": timeout,
                "package_url": f"/api/worker/scripts/{script.id}/package?run_id={run.id}",
                "yingdao_cli": runtime_config.get_effective(db, "yingdao_cli"),
                "yingdao_run_template": runtime_config.get_effective(db, "yingdao_run_template"),
                "python_exe": runtime_config.get_effective(db, "python_exe"),
            }
        )
    if runs:
        worker.running = max(0, len(tasks))
        db.commit()
    return {"tasks": tasks, "count": len(tasks)}


@router.get("/scripts/{script_id}/package")
def download_package(
    script_id: int,
    run_id: int = 0,
    worker: Worker = Depends(current_worker),
    db: Session = Depends(db_session),
):
    script = db.get(Script, script_id)
    if not script:
        raise HTTPException(404, "脚本不存在")
    payload = script_manager.export_zip(script)
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(f"{script.code}.zip")},
    )


@router.post("/runs/{run_id}/logs")
def upload_logs(
    run_id: int,
    payload: dict,
    worker: Worker = Depends(current_worker),
    db: Session = Depends(db_session),
):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    text = payload.get("text") or ""
    if text:
        size = runner.append_log(run_id, text)
        run.log_size = size
    if payload.get("progress") is not None:
        try:
            run.progress = max(0, min(100, int(payload["progress"])))
        except (TypeError, ValueError):
            pass
    if run.status == "running" and not run.started_at:
        run.started_at = datetime.now()
    db.commit()
    return {"ok": True, "cancel": run.status == "canceled"}


@router.post("/runs/{run_id}/start")
def mark_started(run_id: int, worker: Worker = Depends(current_worker), db: Session = Depends(db_session)):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    run.started_at = datetime.now()
    db.commit()
    return {"ok": True, "cancel": run.status == "canceled"}


@router.post("/runs/{run_id}/finish")
def finish(
    run_id: int,
    payload: dict,
    worker: Worker = Depends(current_worker),
    db: Session = Depends(db_session),
):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    status = payload.get("status") or "failed"
    if status not in ("success", "failed", "timeout", "canceled"):
        status = "failed"
    result = payload.get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except Exception:
            result = {"raw": result}
    runner.finish_run(
        db,
        run,
        status,
        exit_code=payload.get("exit_code"),
        result=result,
        error=payload.get("error") or "",
    )
    worker.running = max(0, (worker.running or 0) - 1)
    db.commit()
    return {"ok": True}
