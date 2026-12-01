"""任务调度与执行引擎。

- 本机执行节点：平台进程内用子进程并行跑脚本，并发数可配置
- 远程执行节点：Agent 通过 HTTP 领取任务、回传日志与结果，节点数量不限，从而实现跨机器并行
- SQL 类型脚本：由平台直接在目标数据源上执行
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import DataSource, Pipeline, Run, Schedule, Script, Worker
from . import browser_env, login_service, notifiers, run_brief, runtime_config, script_manager

LOG_DIR = settings.logs_dir
RUN_TMP_DIR = settings.files_dir


def _now() -> datetime:
    return datetime.now()


def ensure_local_worker(db: Session) -> Worker:
    """保证本机执行节点存在。"""
    name = settings.local_worker_name
    worker = db.query(Worker).filter(Worker.name == name).first()
    tags = ["local", "python", "sql", "pipeline"]
    cli = runtime_config.get_effective(db, "yingdao_cli")
    if cli:
        tags.append("yingdao")
    from . import browser_env

    if browser_env.detect().get("playwright"):
        tags.append("browser")
    # 具备无头浏览器环境时可执行登录 / 登录态检测任务
    tags.extend(browser_env.node_tags())
    if worker is None:
        from ..security import random_key

        worker = Worker(
            worker_key=random_key(),
            name=name,
            host="本机",
            tags=tags,
            concurrency=runtime_config.local_worker_concurrency(db),
            status="online",
            version=settings.app_version,
            remark="平台内置执行节点",
        )
        db.add(worker)
        db.commit()
        db.refresh(worker)
    else:
        worker.tags = tags
        worker.concurrency = runtime_config.local_worker_concurrency(db)
        db.commit()
    return worker


def local_worker(db: Session) -> Worker | None:
    return db.query(Worker).filter(Worker.name == settings.local_worker_name).first()


# --------------------------------------------------------------------------- #
# 创建任务
# --------------------------------------------------------------------------- #
def create_run(
    db: Session,
    script: Script,
    params: dict | None = None,
    *,
    trigger_type: str = "manual",
    triggered_by: str = "",
    batch_id: str = "",
    priority: int = 0,
    timeout_seconds: int | None = None,
) -> Run:
    if not script.enabled:
        raise ValueError(f"脚本「{script.name}」已停用")
    run = Run(
        batch_id=batch_id,
        script_id=script.id,
        script_code=script.code,
        script_name=script.name,
        script_type=script.type,
        script_version=script.version,
        status="queued",
        trigger_type=trigger_type,
        triggered_by=triggered_by,
        params=json.loads(json.dumps(params or {}, ensure_ascii=False, default=str)),
        priority=priority,
        queued_at=_now(),
        timeout_seconds=timeout_seconds or 0,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def build_script_snapshot(script: Script) -> dict:
    return {
        "id": script.id,
        "code": script.code,
        "name": script.name,
        "type": script.type,
        "entrypoint": script.entrypoint,
        "package_dir": script.package_dir,
        "timeout_seconds": script.timeout_seconds,
        "params_template": script.params_template or {},
        "manifest": script_manager.read_manifest(script),
    }


# --------------------------------------------------------------------------- #
# 日志文件
# --------------------------------------------------------------------------- #
def log_path(run_id: int) -> Path:
    return LOG_DIR / f"run_{run_id}.log"


def append_log(run_id: int, text: str) -> int:
    path = log_path(run_id)
    with open(path, "a", encoding="utf-8", errors="replace") as fh:
        fh.write(text)
    return path.stat().st_size


def read_log(run_id: int, offset: int = 0, limit: int = 200_000) -> dict:
    path = log_path(run_id)
    if not path.exists():
        return {"text": "", "offset": offset, "size": 0, "exists": False}
    size = path.stat().st_size
    if offset > size:
        offset = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        fh.seek(offset)
        text = fh.read(limit)
        new_offset = fh.tell()
    return {"text": text, "offset": new_offset, "size": size, "exists": True}


# --------------------------------------------------------------------------- #
# 结果解析
# --------------------------------------------------------------------------- #
def parse_markers(line: str, state: dict) -> None:
    if script_manager.RESULT_MARKER in line:
        payload = line.split(script_manager.RESULT_MARKER, 1)[1].strip()
        try:
            state["result"] = json.loads(payload)
        except Exception:
            state["result"] = {"raw": payload}
    elif script_manager.DONE_MARKER in line:
        payload = line.split(script_manager.DONE_MARKER, 1)[1].strip()
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        state["status"] = data.get("status") or state.get("status")
        if data.get("error"):
            state["error"] = data["error"]
        if data.get("result"):
            state["result"] = data["result"]
    elif script_manager.PROGRESS_MARKER in line:
        payload = line.split(script_manager.PROGRESS_MARKER, 1)[1].strip()
        try:
            state["progress"] = int(json.loads(payload).get("percent", 0))
        except Exception:
            pass
    elif script_manager.AUTH_MARKER in line:
        payload = line.split(script_manager.AUTH_MARKER, 1)[1].strip()
        try:
            data = json.loads(payload)
        except Exception:
            data = {"scope": "cookie", "detail": payload[:300]}
        if isinstance(data, dict):
            state["auth"] = data


def _looks_like_json(line: str) -> Any:
    text = line.strip()
    if not text or text[0] not in "[{":
        return None
    try:
        return json.loads(text)
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 命令构造
# --------------------------------------------------------------------------- #
def build_command(db: Session, script: Script, pkg_dir: Path, params_file: Path, run_id: int) -> tuple[list[str] | str, bool]:
    """返回 (命令, 是否走 shell)。"""
    manifest = script_manager.read_manifest(script)
    if manifest.get("run_command"):
        return _format_command(manifest["run_command"], db, script, pkg_dir, params_file, run_id), True

    # 影刀应用（包内 package.json 带 uuid）：交给影刀客户端按「应用 ID」运行，
    # 影刀自己管理流程代码，平台负责调度、传参、日志与结果、通知。
    app = script_manager.shadowbot_app(pkg_dir)
    if app.get("app_id"):
        if not (runtime_config.get_effective(db, "yingdao_cli") or settings.yingdao_cli):
            raise ValueError(
                "这是影刀流程，请先在「系统设置 → 影刀与执行环境」填写影刀命令行路径"
                "（影刀 6.x 一般是 D:\\ShadowBot\\shadowbot.shell-cli.exe）"
            )
        template = runtime_config.get_effective(db, "yingdao_run_template") or settings.yingdao_run_template
        return _format_command(template, db, script, pkg_dir, params_file, run_id), True

    if script.type == "python":
        python_exe = manifest.get("python_exe") or runtime_config.get_effective(db, "python_exe") or sys.executable
        runner = pkg_dir / script_manager.RUNNER_FILENAME
        entry = pkg_dir / (script.entrypoint or "")
        if runner.exists() and script.entrypoint:
            return [python_exe, str(runner), str(entry)], False
        return [python_exe, str(entry)], False

    if script.type == "yingdao":
        entry = pkg_dir / (script.entrypoint or "")
        if (pkg_dir / script_manager.RUNNER_FILENAME).exists() and (script.entrypoint or "").lower().endswith(".py"):
            python_exe = manifest.get("python_exe") or runtime_config.get_effective(db, "python_exe") or sys.executable
            return [python_exe, str(pkg_dir / script_manager.RUNNER_FILENAME), str(entry)], False
        template = runtime_config.get_effective(db, "yingdao_run_template") or settings.yingdao_run_template
        return _format_command(template, db, script, pkg_dir, params_file, run_id), True

    raise ValueError(f"不支持在节点上执行的脚本类型: {script.type}")


def _format_command(template: str, db: Session, script: Script, pkg_dir: Path, params_file: Path, run_id: int) -> str:
    cli = runtime_config.get_effective(db, "yingdao_cli") or settings.yingdao_cli
    app = script_manager.shadowbot_app(pkg_dir)
    seconds = int(script.timeout_seconds or runtime_config.default_timeout(db) or 1800)
    wait = f"{max(1, round(seconds / 60))}m"
    return (
        template.replace("{cli}", cli)
        .replace("{app_id}", app.get("app_id", ""))
        .replace("{app_name}", app.get("app_name", ""))
        .replace("{entry}", str(pkg_dir / (script.entrypoint or "")))
        .replace("{dir}", str(pkg_dir))
        .replace("{cwd}", str(pkg_dir))
        .replace("{params}", str(params_file))
        .replace("{run_id}", str(run_id))
        .replace("{timeout}", wait)
        .replace("{code}", script.code)
    )


def child_env(params_file: Path, run: Run, script: Script, pkg_dir: Path, resolved: dict) -> dict:
    env = os.environ.copy()
    env.update(
        {
            "SP_PARAMS_FILE": str(params_file),
            "SP_PARAMS": json.dumps(resolved, ensure_ascii=False, default=str),
            "SP_RUN_ID": str(run.id),
            "SP_SCRIPT_CODE": script.code,
            "SP_SCRIPT_NAME": script.name,
            "SP_PACKAGE_DIR": str(pkg_dir),
            "SP_TRIGGER_TYPE": run.trigger_type,
            "SP_TRIGGERED_BY": run.triggered_by or "",
            "SP_COOKIES_FILE": str(RUN_TMP_DIR / f"run_{run.id}" / "cookies.json"),
            "SP_ARTIFACT_DIR": str(artifacts_dir(run.id)),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(pkg_dir),
        }
    )
    return env


def artifacts_dir(run_id: int) -> Path:
    path = RUN_TMP_DIR / "artifacts" / f"run_{run_id}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def prepare_params_file(run_id: int, resolved: dict) -> Path:
    tmp_dir = RUN_TMP_DIR / f"run_{run_id}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    path = tmp_dir / "params.json"
    path.write_text(json.dumps(resolved, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    # Cookie 单独落盘，方便脚本（尤其是 Playwright）直接加载
    cookies_file = tmp_dir / "cookies.json"
    cookies_file.write_text(
        json.dumps(resolved.get("_cookies") or {}, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    return path


def cleanup_tmp(run_id: int) -> None:
    shutil.rmtree(RUN_TMP_DIR / f"run_{run_id}", ignore_errors=True)


def collect_artifacts(run_id: int, limit: int = 20, max_size: int = 10 * 1024 * 1024) -> list[dict]:
    """收集脚本产出的文件（登录失败截图、报表等）。"""
    root = artifacts_dir(run_id)
    files: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.stat().st_size > max_size:
            continue
        files.append({"name": path.name, "size": path.stat().st_size, "path": path.relative_to(root).as_posix()})
        if len(files) >= limit:
            break
    return files


# --------------------------------------------------------------------------- #
# 结束任务
# --------------------------------------------------------------------------- #
def finish_run(
    db: Session,
    run: Run,
    status: str,
    *,
    exit_code: int | None = None,
    result: Any = None,
    error: str = "",
    notify: bool = True,
    auth: dict | None = None,
) -> Run:
    if run.status == "canceled" and status != "canceled":
        status = "canceled"
    # 抓取不完整（接口说 N 条、实际只抓到 M 条）不算完全成功：标 warning，
    # 看板显示黄灯并在格子里写明「接口总数 vs 实际抓取」
    if status == "success":
        payload = result if isinstance(result, dict) else (run.result if isinstance(run.result, dict) else {})
        if isinstance(payload.get("result"), dict):
            payload = payload["result"]
        if payload and payload.get("抓取完整") is False:
            status = "warning"
    run.status = status
    run.exit_code = exit_code
    if result is not None:
        run.result = result
    if error:
        run.error = error[:8000]
    # 看板只读这份小摘要，避免它去扫 result 里几十 KB 的接口原始响应
    run.result_brief = run_brief.build_brief(
        run.params, run.result, run.credential_name or "", run.pipeline_name or ""
    )
    run.finished_at = _now()
    start = run.started_at or run.claimed_at or run.queued_at
    if start:
        run.duration_ms = int((run.finished_at - start).total_seconds() * 1000)
    if status == "success":
        run.progress = 100
    try:
        path = log_path(run.id)
        run.log_file = str(path)
        run.log_size = path.stat().st_size if path.exists() else 0
    except Exception:
        pass
    db.commit()

    if run.worker_id:
        worker = db.get(Worker, run.worker_id)
        if worker:
            worker.running = max(0, (worker.running or 0) - 1)
            db.commit()

    schedule = db.query(Schedule).filter(Schedule.last_run_id == run.id).first()
    if schedule:
        schedule.last_status = status
        db.commit()

    if run.pipeline_id:
        pipeline = db.query(Pipeline).filter(Pipeline.id == run.pipeline_id).first()
        if pipeline:
            pipeline.last_run_id = run.id
            pipeline.last_run_at = run.finished_at or _now()
            pipeline.last_status = status
            if isinstance(run.result, dict):
                rows = run.result.get("提取条数") or run.result.get("入库成功") or 0
                try:
                    pipeline.last_rows = int(rows)
                except (TypeError, ValueError):
                    pipeline.last_rows = 0
            db.commit()

    # 登录 / 检测任务：把 Cookie 与登录态写回账号
    if run.kind in ("login", "check"):
        try:
            login_service.apply_result(db, run)
        except Exception as exc:  # pragma: no cover
            print(f"[login] 回写账号状态失败: {exc}")

    # 取数任务因登录态过期失败：Cookie 那套自动重登并在成功后重试；WDK 那套只能人工更新
    if auth and status == "failed":
        try:
            login_service.handle_auth_expired(db, run, auth)
        except Exception as exc:  # pragma: no cover
            print(f"[login] 登录态过期自动处理失败: {exc}")

    if notify:
        try:
            notifiers.dispatch_run_notifications(db, run)
        except Exception as exc:  # 通知失败不能影响任务结果
            run.error = (run.error or "") + f"\n[通知失败] {exc}"[:500]
            db.commit()
    return run


def _kill_tree(process: subprocess.Popen | asyncio.subprocess.Process) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
            )
        else:
            process.kill()
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 本机执行节点
# --------------------------------------------------------------------------- #
class LocalExecutor:
    """平台内置的执行节点（子进程并行）。"""

    def __init__(self) -> None:
        self._procs: dict[int, asyncio.subprocess.Process] = {}
        self._tasks: dict[int, asyncio.Task] = {}
        self._loop: asyncio.Task | None = None
        self._loop_ref: asyncio.AbstractEventLoop | None = None
        self._wake = asyncio.Event()
        self._running = False

    # ---------------- 生命周期 ----------------
    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._reap_local_zombies()
        self._loop_ref = asyncio.get_running_loop()
        self._loop = asyncio.create_task(self._dispatch_loop())

    def _reap_local_zombies(self) -> None:
        """启动时回收「本机执行节点」的历史残留。

        进程重启后，重启前 claimed 的任务不会再有人回报，会永久挂在 running：
        前端以为一直有任务在跑（任务页/看板持续高频轮询），实际上早没进程了。
        本机节点启动时 `_procs` 必然是空的，所以该节点名下所有 running 都可判为残留。
        """
        db = SessionLocal()
        try:
            worker = ensure_local_worker(db)
            runs = (
                db.query(Run)
                .filter(Run.status == "running", Run.worker_id == worker.id)
                .limit(200)
                .all()
            )
            if not runs:
                return
            for run in runs:
                if run.id in self._procs:
                    continue
                finish_run(
                    db, run, "failed",
                    error="执行节点重启，任务未回报结果，已自动标记失败（需要请重新触发）",
                    notify=False,
                )
            print(f"[executor] 已回收 {len(runs)} 个重启前残留的运行中任务")
        except Exception as exc:  # pragma: no cover
            print(f"[executor] 回收残留任务失败：{exc}")
        finally:
            db.close()

    async def stop(self) -> None:
        self._running = False
        self._wake.set()
        if self._loop:
            self._loop.cancel()
            try:
                await self._loop
            except (asyncio.CancelledError, Exception):
                pass
        for process in list(self._procs.values()):
            _kill_tree(process)

    def notify_new_task(self) -> None:
        """唤醒调度循环（可能从工作线程调用，需保证线程安全）。"""
        loop = self._loop_ref
        try:
            if loop and loop.is_running():
                loop.call_soon_threadsafe(self._wake.set)
            else:
                self._wake.set()
        except Exception:
            pass

    async def cancel(self, run_id: int) -> bool:
        process = self._procs.get(run_id)
        if not process:
            return False
        _kill_tree(process)
        return True

    # ---------------- 调度循环 ----------------
    async def _dispatch_loop(self) -> None:
        while self._running:
            try:
                await self._tick()
            except Exception as exc:  # pragma: no cover
                print(f"[executor] 调度异常: {exc}")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _tick(self) -> None:
        db = SessionLocal()
        try:
            worker = ensure_local_worker(db)
            if not worker.enabled or not runtime_config.get_effective(db, "local_worker_enabled") in ("True", "true", "1", ""):
                worker.status = "offline"
                db.commit()
                return
            worker.status = "online"
            worker.running = len(self._procs)
            worker.last_heartbeat = _now()
            db.commit()

            slots = max(0, (worker.concurrency or 1) - len(self._procs))
            if slots <= 0:
                self._reap(db)
                return
            runs = pick_queued_runs(db, worker, slots)
            for run in runs:
                self._claim_and_spawn(db, run, worker)
            self._reap(db)
        finally:
            db.close()

    def _claim_and_spawn(self, db: Session, run: Run, worker: Worker) -> None:
        script = db.get(Script, run.script_id)
        if not script or not script.enabled:
            finish_run(db, run, "failed", error="脚本不存在或已停用", notify=True)
            return
        run.status = "running"
        run.worker_id = worker.id
        run.worker_name = worker.name
        run.claimed_at = _now()
        db.commit()
        task = asyncio.create_task(self._execute(run.id))
        self._tasks[run.id] = task
        task.add_done_callback(lambda _t, rid=run.id: self._tasks.pop(rid, None))

    def _reap(self, db: Session) -> None:
        """失联任务兜底。"""
        threshold = _now().timestamp() - 300
        candidates = (
            db.query(Run)
            .filter(Run.status == "running", Run.worker_id.isnot(None))
            .limit(50)
            .all()
        )
        for run in candidates:
            worker = db.get(Worker, run.worker_id) if run.worker_id else None
            if worker is None:
                finish_run(db, run, "failed", error="执行节点已被删除，任务被判定为失败")
                continue
            if worker.name == settings.local_worker_name:
                continue
            if worker.last_heartbeat and worker.last_heartbeat.timestamp() < threshold:
                finish_run(db, run, "failed", error="执行节点失联超过 5 分钟，任务被判定为失败")

    # ---------------- 实际执行 ----------------
    async def _execute(self, run_id: int) -> None:
        db = SessionLocal()
        process: asyncio.subprocess.Process | None = None
        try:
            run = db.get(Run, run_id)
            script = db.get(Script, run.script_id)
            if not run or not script:
                return
            try:
                resolved, _used, missing = script_manager.resolve_params(db, script, run.params)
            except Exception as exc:
                finish_run(db, run, "failed", error=f"参数解析失败: {exc}")
                return
            if missing:
                finish_run(db, run, "failed", error=f"缺少凭证: {', '.join(missing)}")
                return
            resolved["_context"].update(
                {"run_id": run.id, "trigger_type": run.trigger_type, "triggered_by": run.triggered_by}
            )

            if script.type == "sql":
                await self._execute_sql(db, run, script, resolved)
                return

            pkg_dir = Path(script.package_dir or "")
            if not pkg_dir.exists():
                finish_run(db, run, "failed", error="脚本包不存在，请重新导入")
                return
            params_file = prepare_params_file(run.id, resolved)
            command, use_shell = build_command(db, script, pkg_dir, params_file, run.id)
            env = child_env(params_file, run, script, pkg_dir, resolved)

            run.started_at = _now()
            run.log_size = append_log(run.id, "")
            db.commit()

            creation = {
                "cwd": str(pkg_dir),
                "env": env,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                # 结果 / 完成标记是「超长单行」，asyncio StreamReader 默认 64KiB 会溢出
                # 并整行丢弃（表现为任务成功但拿不到结果），这里放大行缓冲上限。
                "limit": 32 * 1024 * 1024,
            }
            if use_shell:
                process = await asyncio.create_subprocess_shell(command, **creation)
            else:
                process = await asyncio.create_subprocess_exec(*command, **creation)
            self._procs[run.id] = process

            state: dict = {"status": "success", "error": "", "result": None,
                           "progress": 0, "auth": None}
            timeout = (run.timeout_seconds or 0) or script.timeout_seconds or runtime_config.default_timeout(db)
            timed_out = False

            async def pump(stream, prefix: str = "") -> None:
                while True:
                    raw = await stream.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace")
                    parse_markers(line, state)
                    # 结果 / 完成标记携带完整结果，体积极大，不入日志（否则日志被撑爆）
                    if (
                        script_manager.RESULT_MARKER not in line
                        and script_manager.DONE_MARKER not in line
                        and script_manager.AUTH_MARKER not in line
                    ):
                        append_log(run.id, (prefix + line) if prefix else line)
                try:
                    await stream.read()
                except Exception:
                    pass

            pumps = [
                asyncio.create_task(pump(process.stdout)),
                asyncio.create_task(pump(process.stderr, "[stderr] ")),
            ]
            try:
                await asyncio.wait_for(process.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                timed_out = True
                _kill_tree(process)
                try:
                    await asyncio.wait_for(process.wait(), timeout=10)
                except Exception:
                    pass
            await asyncio.gather(*pumps, return_exceptions=True)

            exit_code = process.returncode
            status = state["status"]
            error = state["error"]
            if timed_out:
                status = "timeout"
                error = f"执行超时（超过 {timeout} 秒），已强制终止"
            elif exit_code not in (0, None):
                if status == "success":
                    status = "failed"
                if not error:
                    error = f"进程退出码 {exit_code}"

            files = collect_artifacts(run.id)
            result = state["result"]
            if files:
                result = {"result": result, "files": files} if result else {"files": files}
            db.refresh(run)
            finish_run(db, run, status, exit_code=exit_code, result=result, error=error,
                       auth=state.get("auth"))
            _archive_log(db, run)
        except Exception as exc:  # pragma: no cover
            try:
                run = db.get(Run, run_id)
                if run and run.status in ("queued", "running"):
                    finish_run(db, run, "failed", error=f"执行器异常: {exc}")
            except Exception:
                pass
        finally:
            self._procs.pop(run_id, None)
            cleanup_tmp(run_id)
            db.close()

    async def _execute_sql(self, db: Session, run: Run, script: Script, resolved: dict) -> None:
        from . import db_executor

        if not script.datasource_id:
            finish_run(db, run, "failed", error="未配置数据源")
            return
        ds = db.get(DataSource, script.datasource_id)
        if not ds:
            finish_run(db, run, "failed", error="数据源不存在")
            return
        run.started_at = _now()
        db.commit()
        sql = script.sql_text or ""
        try:
            summary = await asyncio.to_thread(db_executor.execute_query, ds, sql, resolved, 5000)
            append_log(run.id, json.dumps(summary, ensure_ascii=False, indent=2)[:200_000] + "\n")
            finish_run(
                db,
                run,
                "success",
                exit_code=0,
                result={"rowcount": summary["rowcount"], "columns": summary["columns"][:50],
                        "preview": summary["rows"][:20]},
            )
        except Exception as exc:
            append_log(run.id, f"[error] {exc}\n")
            finish_run(db, run, "failed", exit_code=1, error=str(exc))


def _archive_log(db: Session, run: Run) -> None:
    try:
        path = log_path(run.id)
        run.log_size = path.stat().st_size if path.exists() else 0
        run.log_file = str(path)
        db.commit()
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 任务领取（本地与远程节点共用）
# --------------------------------------------------------------------------- #
def worker_capabilities(worker: Worker) -> set[str]:
    return {t for t in (worker.tags or []) if t}


def pick_queued_runs(db: Session, worker: Worker, limit: int) -> list[Run]:
    if limit <= 0:
        return []
    caps = worker_capabilities(worker)
    scripts = {s.id: s for s in db.query(Script).all()}
    running_counts: dict[int, int] = {}
    for row in db.query(Run.script_id).filter(Run.status == "running").all():
        running_counts[row[0]] = running_counts.get(row[0], 0) + 1

    picked: list[Run] = []
    pending = (
        db.query(Run)
        .filter(Run.status == "queued")
        .order_by(Run.priority.desc(), Run.id.asc())
        .limit(400)
        .all()
    )
    for run in pending:
        if len(picked) >= limit:
            break
        script = scripts.get(run.script_id)
        if not script:
            finish_run(db, run, "failed", error="脚本已被删除")
            continue
        if not script.enabled:
            finish_run(db, run, "failed", error="脚本已停用")
            continue
        required = set(script.worker_tags or []) | {script.type} | set(run.required_tags or [])
        if not required.issubset(caps):
            continue
        if script.concurrency_limit and running_counts.get(script.id, 0) >= script.concurrency_limit:
            continue

        # 取数前的 Cookie 预检：数据库里的 Cookie 失效时，先自动获取（自动→影刀→人工），
        # 本次业务任务判为失败并给出明确指引，避免脚本拿到过期 Cookie 白跑一趟。
        # 若同账号的获取流程已经在跑，则让任务先排队等待（上限见平台配置 cookie_wait_seconds）。
        ready, message, wait_seconds = ensure_run_credentials(db, run, script)
        if not ready:
            if run.queued_at is None:  # 兜底：没有排队时间就无法计算等待上限，补一个
                run.queued_at = _now()
                db.commit()
            elapsed = (_now() - run.queued_at).total_seconds()
            if wait_seconds > 0 and elapsed < wait_seconds:
                _notify_waiting(run.id, message)
                continue
            if wait_seconds > 0:
                message = f"等待 {int(wait_seconds)} 秒后 Cookie 仍未恢复。{message}"
            append_log(run.id, f"[平台] {message}\n")
            finish_run(db, run, "failed", error=message, notify=True)
            continue

        picked.append(run)
    return picked


CRED_REF = re.compile(r"^\{\{\s*cred\s*:\s*([^}]+?)\s*\}\}$")


def required_credentials_of(db: Session, run: Run, script: Script) -> list:
    """任务实际需要用到的平台账号（脚本声明 + 取数管道所选账号）。"""
    from ..models import Credential

    names = [str(item).strip() for item in (script.required_credentials or []) if str(item).strip()]
    params = run.params or {}
    # 运行参数里直接写的账号名（示例脚本的 account 参数）同样视为「需要的店铺账号」
    refs: list[str] = list(script_manager.credential_names_in_params(params))
    pipeline_config = params.get("_pipeline")
    if isinstance(pipeline_config, dict):
        account = (pipeline_config.get("request") or {}).get("account")
        if account:
            refs.append(str(account))
    for ref in refs:
        matched = CRED_REF.match(ref.strip()) or re.match(r"^\{\{\s*([^}]+?)\s*\}\}$", ref.strip())
        names.append((matched.group(1) if matched else ref).strip())
    names = list(dict.fromkeys(names))
    if not names:
        return []
    accounts = db.query(Credential).filter(Credential.name.in_(names)).all()
    order = {name: index for index, name in enumerate(names)}
    accounts.sort(key=lambda item: order.get(item.name, 99))
    return accounts


_WAIT_NOTIFIED: set[int] = set()


def _notify_waiting(run_id: int, message: str) -> None:
    """任务排队等待 Cookie 恢复时只提示一次，避免每轮调度都刷同一行日志。"""
    if run_id in _WAIT_NOTIFIED:
        return
    if len(_WAIT_NOTIFIED) > 500:
        _WAIT_NOTIFIED.clear()
    _WAIT_NOTIFIED.add(run_id)
    append_log(run_id, f"[平台] {message}\n")


def ensure_run_credentials(db: Session, run: Run, script: Script) -> tuple[bool, str, int]:
    """检查任务所需账号的 Cookie；失效则自动发起获取流程。

    返回 (是否就绪, 说明, 可等待秒数)：

    * 第三项 > 0：同账号已有获取流程在进行中，本次任务可以先排队等它结束（上限取平台
      配置的 cookie_wait_seconds），不必立刻判失败；
    * 第三项 = 0：没有可等待的流程，调用方应立即判失败并给出明确指引。

    login / check 任务自身不参与该检查。
    """
    if run.kind in ("login", "check") or script.builtin in ("login", "check", "yingdao_login"):
        return True, "", 0
    try:
        from . import login_service

        accounts = required_credentials_of(db, run, script)
    except Exception:
        return True, "", 0
    # 子账号（仓库）的 Cookie 由父账号登录时一并抓取，不在这里单独发起登录流程
    accounts = [a for a in accounts if not getattr(a, "is_sub", False)]
    if not accounts:
        return True, "", 0

    problems: list[str] = []
    waiting = False
    wait_seconds = 0
    for account in accounts:
        ready, why = login_service.cookie_ready(account, db=db)
        if ready:
            continue
        result = login_service.ensure_cookie(
            db,
            account,
            reason=f"任务 #{run.id}（{script.name}）需要 Cookie",
            script_id=script.id,
            pipeline_id=run.pipeline_id,
        )
        problems.append(f"「{account.name}」{result.get('message') or why}")
        if result.get("waiting"):
            waiting = True
            platform = login_service.platform_of(db, account)
            seconds = int((platform.cookie_wait_seconds if platform else 0) or 900)
            wait_seconds = seconds if not wait_seconds else min(wait_seconds, seconds)
    if not problems:
        return True, "", 0

    if waiting:
        message = (
            "账号 Cookie 不可用，正在按获取流程（自动登录 → 影刀流程 → 人工登录）获取："
            + "；".join(problems)
            + f"。本任务保持排队等待，最长等待 {wait_seconds} 秒；超时仍未恢复才会判为失败。"
        )
        return False, message[:800], wait_seconds
    message = (
        "账号 Cookie 不可用，已自动发起获取流程（自动登录 → 影刀流程 → 人工登录）："
        + "；".join(problems)
        + "。请在登录成功后重新运行本任务（或等待「平台账号」中状态变为登录有效）。"
    )
    return False, message[:800], 0


# --------------------------------------------------------------------------- #
# 全局单例
# --------------------------------------------------------------------------- #
local_executor = LocalExecutor()
