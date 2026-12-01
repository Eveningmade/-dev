"""定时调度（cron）。"""
from __future__ import annotations

from datetime import datetime

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import Credential, Pipeline, Platform, Run, Schedule, Script, Worker
from . import login_service, pipeline_service, runner

scheduler = AsyncIOScheduler()


def job_id(schedule_id: int) -> str:
    return f"schedule_{schedule_id}"


def parse_cron(cron: str) -> CronTrigger:
    cron = (cron or "").strip()
    if not cron:
        raise ValueError("cron 表达式不能为空")
    parts = cron.split()
    if len(parts) != 5:
        raise ValueError("cron 需要 5 段：分 时 日 月 周，例如 0 9 * * 1-5")
    return CronTrigger.from_crontab(cron)


def describe_cron(cron: str) -> str:
    try:
        parts = (cron or "").split()
        if len(parts) != 5:
            return cron
        minute, hour, day, month, weekday = parts
        text = "每"
        if minute.startswith("*/"):
            text += f"{minute[2:]}分钟"
        elif minute == "*":
            text += "分钟"
        else:
            text = f"每小时的第 {minute} 分"
        if hour != "*":
            text = f"每天 {hour.zfill(2)}:{minute.zfill(2)}" if minute.isdigit() else f"{hour} 时的第 {minute} 分"
        if hour.startswith("*/"):
            text = f"每 {hour[2:]} 小时"
        if day != "*":
            text += f"，{day} 日"
        if month != "*":
            text += f"，{month} 月"
        if weekday != "*":
            text += f"，{weekday}（0=周一）"
        return text
    except Exception:
        return cron


def next_fire_times(cron: str, count: int = 3) -> list[str]:
    try:
        trigger = parse_cron(cron)
        now = datetime.now()
        times: list[str] = []
        previous = now
        for _ in range(count):
            nxt = trigger.get_next_fire_time(previous, previous)
            if not nxt:
                break
            times.append(nxt.strftime("%Y-%m-%d %H:%M:%S"))
            previous = nxt
        return times
    except Exception:
        return []


# --------------------------------------------------------------------------- #
async def _fire(schedule_id: int) -> None:
    db = SessionLocal()
    try:
        schedule = db.get(Schedule, schedule_id)
        if not schedule or not schedule.enabled:
            return
        if schedule.pipeline_id or schedule.pipeline_ids:
            _fire_pipeline(db, schedule)
            return
        script = db.get(Script, schedule.script_id)
        if not script:
            return
        if (schedule.concurrency_policy or "skip") == "skip":
            still_running = (
                db.query(Run)
                .filter(Run.script_id == script.id, Run.status.in_(("queued", "running")))
                .first()
            )
            if still_running:
                schedule.last_run_at = datetime.now()
                schedule.last_status = "skipped"
                db.commit()
                return
        run = runner.create_run(
            db,
            script,
            schedule.params,
            trigger_type="schedule",
            triggered_by=f"定时任务：{schedule.name}",
            timeout_seconds=schedule.timeout_seconds or None,
        )
        schedule.last_run_id = run.id
        schedule.last_run_at = datetime.now()
        schedule.last_status = "queued"
        _refresh_next(db, schedule)
        db.commit()
        runner.local_executor.notify_new_task()
    finally:
        db.close()


def pipeline_targets(db: Session, schedule: Schedule) -> list[Pipeline]:
    """定时任务要跑的取数管道（支持同一平台多选，兼容旧的单个 pipeline_id）。"""
    ids: list[int] = []
    for value in (schedule.pipeline_ids or []):
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    if not ids and schedule.pipeline_id:
        ids.append(int(schedule.pipeline_id))
    result: list[Pipeline] = []
    for pid in ids:
        pipeline = db.get(Pipeline, pid)
        if pipeline and not pipeline.deleted_at:  # 回收站里的管道不再触发
            result.append(pipeline)
    return result


def _fire_pipeline(db: Session, schedule: Schedule) -> None:
    """接口取数管道的定时触发：一个定时任务可含同一平台下的多条管道。"""
    pipelines = pipeline_targets(db, schedule)
    targets = [p for p in pipelines if p.enabled]
    if not targets:
        schedule.last_run_at = datetime.now()
        schedule.last_status = "skipped"
        db.commit()
        print(f"[schedule] 定时任务「{schedule.name}」的取数管道不存在或已停用，跳过本次")
        return
    if (schedule.concurrency_policy or "skip") == "skip":
        still_running = (
            db.query(Run)
            .filter(Run.pipeline_id.in_([p.id for p in targets]),
                    Run.status.in_(("queued", "running")))
            .first()
        )
        if still_running:
            schedule.last_run_at = datetime.now()
            schedule.last_status = "skipped"
            db.commit()
            return
    runs: list[Run] = []
    failed: list[str] = []
    for pipeline in targets:
        try:
            runs.extend(pipeline_service.create_account_runs(
                db, pipeline,
                triggered_by=f"定时任务：{schedule.name}",
                trigger_type="schedule",
            ))
        except ValueError as exc:
            failed.append(f"{pipeline.name}：{exc}")
            print(f"[schedule] 管道「{pipeline.name}」定时运行失败：{exc}")
    schedule.last_run_id = runs[0].id if runs else None
    schedule.last_run_at = datetime.now()
    if runs:
        schedule.last_status = "queued"
    else:
        schedule.last_status = "failed"
    _refresh_next(db, schedule)
    db.commit()
    if failed:
        print(f"[schedule] 「{schedule.name}」有 {len(failed)} 条管道未触发：{'；'.join(failed)}")
    if runs:
        runner.local_executor.notify_new_task()


def _refresh_next(db: Session, schedule: Schedule) -> None:
    try:
        trigger = parse_cron(schedule.cron)
        nxt = trigger.get_next_fire_time(datetime.now(), datetime.now())
        schedule.next_run_at = nxt
    except Exception:
        schedule.next_run_at = None


def _housekeeping() -> None:
    db = SessionLocal()
    try:
        threshold = datetime.now().timestamp() - 90
        for worker in db.query(Worker).filter(Worker.enabled.is_(True)).all():
            if worker.name == settings.local_worker_name:
                continue
            if worker.last_heartbeat and worker.last_heartbeat.timestamp() < threshold:
                worker.status = "offline"
                worker.running = 0
        db.commit()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
def platform_job_id(platform_id: int) -> str:
    return f"platform_login_{platform_id}"


async def _fire_platform_login(platform_id: int) -> None:
    """定时登录：为某平台下所有启用账号发起登录任务，刷新 Cookie。"""
    db = SessionLocal()
    try:
        platform = db.get(Platform, platform_id)
        if not platform or not platform.enabled or not platform.login_steps:
            return
        accounts = (
            db.query(Credential)
            .filter(Credential.platform_id == platform_id, Credential.enabled.is_(True))
            .all()
        )
        created = 0
        for account in accounts:
            if login_service.pending_run(db, account.id):
                continue
            try:
                login_service.create_login_run(
                    db, account,
                    triggered_by=f"定时登录：{platform.name}",
                    trigger_type="schedule",
                    allow_duplicate=True,
                )
                created += 1
            except ValueError:
                continue
        if created:
            print(f"[login] 平台「{platform.name}」定时登录：已发起 {created} 个任务")
            runner.local_executor.notify_new_task()
    except Exception as exc:  # pragma: no cover
        print(f"[login] 平台定时登录异常: {exc}")
    finally:
        db.close()


def _login_scan() -> None:
    """账号登录态巡检（自动检测 + 自动重登）。"""
    db = SessionLocal()
    try:
        result = login_service.scan_auto_tasks(db)
        if result.get("checked") or result.get("relogin"):
            print(f"[login] 自动巡检：检测 {result['checked']} 个，重新登录 {result['relogin']} 个")
            runner.local_executor.notify_new_task()
    except Exception as exc:  # pragma: no cover
        print(f"[login] 自动巡检异常: {exc}")
    finally:
        db.close()


def _purge_pipelines() -> None:
    """定时清理取数管道回收站（保留 7 天，到期彻底删除）。"""
    db = SessionLocal()
    try:
        removed = pipeline_service.purge_expired_pipelines(db)
        if removed:
            print(f"[recycle] 回收站已清理 {removed} 个到期取数管道")
    except Exception as exc:  # pragma: no cover
        print(f"[recycle] 回收站清理异常: {exc}")
    finally:
        db.close()


def upsert(db: Session, schedule: Schedule) -> None:
    schedule.next_run_at = None
    _refresh_next(db, schedule)
    db.commit()
    if not schedule.enabled:
        remove(schedule.id)
        return
    try:
        trigger = parse_cron(schedule.cron)
    except ValueError:
        return
    scheduler.add_job(
        _fire,
        trigger=trigger,
        args=[schedule.id],
        id=job_id(schedule.id),
        replace_existing=True,
        max_instances=1,
        coalesce=True,
        misfire_grace_time=120,
    )


def remove(schedule_id: int) -> None:
    try:
        scheduler.remove_job(job_id(schedule_id))
    except Exception:
        pass


def reload_all() -> None:
    """启动时把数据库里的定时任务全部装载进调度器。"""
    db = SessionLocal()
    try:
        for job in scheduler.get_jobs():
            job.remove()
        for schedule in db.query(Schedule).all():
            upsert(db, schedule)
        # 平台级定时自动登录（Cookie 续期）
        for platform in db.query(Platform).all():
            if not platform.auto_login_cron:
                continue
            try:
                trigger = parse_cron(platform.auto_login_cron)
            except ValueError:
                continue
            scheduler.add_job(
                _fire_platform_login,
                trigger=trigger,
                args=[platform.id],
                id=platform_job_id(platform.id),
                replace_existing=True,
                max_instances=1,
                coalesce=True,
                misfire_grace_time=300,
            )
        scheduler.add_job(
            _housekeeping,
            "interval",
            seconds=30,
            id="housekeeping",
            replace_existing=True,
            max_instances=1,
        )
        # 登录态自动巡检：按平台配置定期检测 Cookie，失效则自动重新登录
        scheduler.add_job(
            _login_scan,
            "interval",
            seconds=60,
            id="login_scan",
            replace_existing=True,
            max_instances=1,
        )
        # 取数管道回收站：每天 04:10 清掉超过保留期（7 天）的管道
        scheduler.add_job(
            _purge_pipelines,
            "cron",
            hour=4,
            minute=10,
            id="pipeline_purge",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=3600,
        )
    finally:
        db.close()


def start() -> None:
    if not scheduler.running:
        scheduler.start()
    reload_all()


def shutdown() -> None:
    if scheduler.running:
        scheduler.shutdown(wait=False)


def status() -> dict:
    return {
        "running": scheduler.running,
        "jobs": [
            {
                "id": job.id,
                "next_run_time": job.next_run_time.strftime("%Y-%m-%d %H:%M:%S") if job.next_run_time else None,
            }
            for job in scheduler.get_jobs()
        ],
    }
