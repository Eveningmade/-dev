# -*- coding: utf-8 -*-
"""WebSocket：把任务进度/日志实时推给前端，替代前端轮询。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ..database import SessionLocal
from ..models import Run
from ..security import decode_token
from ..services import pipeline_service, runner

router = APIRouter(tags=["实时推送"])

TERMINAL = ("success", "failed", "timeout", "canceled")


def _log_tail(run_id: int) -> str:
    raw = runner.read_log(run_id)["text"]
    lines = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("##SP_PROGRESS##")
    ]
    return "\n".join(lines[-3:])[-400:]


@router.websocket("/ws/runs/{run_id}")
async def run_progress(websocket: WebSocket, run_id: int, token: str = ""):
    payload = decode_token(token) if token else None
    if not payload:
        await websocket.close(code=4401)
        return
    await websocket.accept()
    db = SessionLocal()
    try:
        while True:
            run = db.get(Run, run_id)
            if not run:
                await websocket.send_json({"error": "任务不存在", "done": True})
                break
            summary = pipeline_service.run_summary(run)
            message = {
                "id": run.id,
                "status": run.status,
                "progress": run.progress or 0,
                "summary": summary,
                "rows": summary.get("入库成功") or summary.get("提取条数") or 0,
                "log_tail": _log_tail(run.id),
                "error": run.error or "",
                "done": run.status in TERMINAL,
            }
            await websocket.send_json(message)
            if message["done"]:
                break
            await asyncio.sleep(1)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001 - 连接异常不应影响后端
        try:
            await websocket.send_json({"error": str(exc), "done": True})
        except Exception:
            pass
    finally:
        db.close()
        try:
            await websocket.close()
        except Exception:
            pass
