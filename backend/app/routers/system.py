"""系统信息、运行期设置、影刀环境探测、审计日志。"""
from __future__ import annotations

import os
import platform
import socket
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import current_user, db_session, require_admin
from ..models import AuditLog, Platform, Run, Script, User, Worker
from ..services import db_executor, runtime_config, scheduler
from ._common import audit, page_params

router = APIRouter(prefix="/api/system", tags=["系统"])


def lan_addresses() -> list[str]:
    addresses: set[str] = set()
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127."):
                addresses.add(ip)
    except Exception:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.connect(("8.8.8.8", 80))
        addresses.add(probe.getsockname()[0])
        probe.close()
    except Exception:
        pass
    return sorted(addresses)


@router.get("/health")
def health():
    return {"ok": True, "time": __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


@router.get("/info")
def info(_: User = Depends(current_user), db: Session = Depends(db_session)):
    from ..services import browser_env, login_service, runner

    ips = lan_addresses()
    local_worker = runner.local_worker(db)
    return {
        "app_name": settings.app_name,
        "version": settings.app_version,
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()}",
        "data_dir": str(settings.data_dir),
        "database": settings.database_url.split("://")[0],
        "hostname": socket.gethostname(),
        "lan_addresses": ips,
        "access_urls": [f"http://{ip}:{settings.port}" for ip in ips] or [f"http://127.0.0.1:{settings.port}"],
        "workers": {
            "total": db.query(Worker).count(),
            "online": db.query(Worker).filter(Worker.status == "online").count(),
            "local_enabled": bool(local_worker and local_worker.enabled),
            "local_concurrency": local_worker.concurrency if local_worker else 0,
        },
        "counts": {
            "scripts": db.query(Script).count(),
            "runs": db.query(Run).count(),
            "running": db.query(Run).filter(Run.status == "running").count(),
            "queued": db.query(Run).filter(Run.status == "queued").count(),
        },
        "scheduler": scheduler.status(),
        "yingdao_cli": runtime_config.get_effective(db, "yingdao_cli"),
        "python_exe": runtime_config.get_effective(db, "python_exe") or sys.executable,
        "browser": browser_env.detect(),
        "db_drivers": db_executor.driver_status(),
        "accounts": login_service.account_overview(db),
        "platforms": db.query(Platform).count(),
    }


@router.get("/settings")
def get_settings(_: User = Depends(require_admin), db: Session = Depends(db_session)):
    data = runtime_config.all_settings(db)
    data["local_worker_name"] = settings.local_worker_name
    data["absolute_paths"] = {
        "data_dir": str(settings.data_dir),
        "packages_dir": str(settings.packages_dir),
        "logs_dir": str(settings.logs_dir),
    }
    return data


@router.put("/settings")
def update_settings(
    payload: dict,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    for key, value in (payload or {}).items():
        if key in runtime_config.EDITABLE_KEYS:
            runtime_config.set_setting(db, key, value)
    from ..services import runner

    runner.ensure_local_worker(db)
    scheduler.reload_all()
    audit(db, request, user.username, "修改系统设置", ", ".join(payload.keys()))
    return runtime_config.all_settings(db)


CANDIDATE_DIRS = [
    r"C:\Program Files\ShadowBot",
    r"C:\Program Files (x86)\ShadowBot",
    r"C:\Program Files\影刀",
    r"C:\ShadowBot",
    r"D:\ShadowBot",
    r"D:\Program Files\ShadowBot",
    os.path.expandvars(r"%LOCALAPPDATA%\ShadowBot"),
    os.path.expandvars(r"%APPDATA%\ShadowBot"),
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\ShadowBot"),
    os.path.expandvars(r"%USERPROFILE%\ShadowBot"),
]


@router.post("/scan-yingdao")
def scan_yingdao(_: User = Depends(require_admin)):
    """探测本机影刀安装位置，方便一键填充命令行路径。"""
    found: list[str] = []
    keywords = ("shadowbot", "yingdao", "影刀")
    for directory in CANDIDATE_DIRS:
        root = Path(directory)
        if not root.exists():
            continue
        for pattern in ("*.exe", "*/*.exe", "*/*/*.exe"):
            for path in root.glob(pattern):
                name = path.name.lower()
                if path.suffix.lower() == ".exe" and any(k in name or k in str(path).lower() for k in keywords):
                    found.append(str(path))
    # 再扫描环境变量 PATH
    for folder in (os.environ.get("PATH") or "").split(os.pathsep):
        if not folder:
            continue
        try:
            for path in Path(folder).glob("*obot*.exe"):
                found.append(str(path))
        except Exception:
            continue
    unique = sorted(set(found))
    return {
        "found": unique[:20],
        "hint": "若未找到，请手动填写影刀命令行可执行文件路径（如 D:\\ShadowBot\\ShadowBot.exe）",
    }


@router.get("/audit-logs")
def audit_logs(
    keyword: str = "",
    page: int = 1,
    page_size: int = 30,
    _: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    page, page_size = page_params(page, page_size)
    query = db.query(AuditLog)
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(
            (AuditLog.username.like(like)) | (AuditLog.action.like(like)) | (AuditLog.target.like(like))
        )
    total = query.count()
    items = query.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"total": total, "items": [item.to_dict() for item in items]}


@router.post("/cleanup-logs")
def cleanup_logs(
    payload: dict,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    """清理超过 N 天的日志文件（不影响任务记录）。"""
    from datetime import datetime, timedelta

    days = int(payload.get("days") or 15)
    threshold = (datetime.now() - timedelta(days=days)).timestamp()
    removed = 0
    for path in settings.logs_dir.glob("run_*.log"):
        try:
            if path.stat().st_mtime < threshold:
                path.unlink()
                removed += 1
        except Exception:
            continue
    audit(db, request, user.username, "清理日志文件", f"{removed} 个", f"{days} 天前")
    return {"removed": removed}
