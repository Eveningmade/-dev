"""定时任务与通知配置。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import Notification, NotifyRule, Pipeline, Schedule, Script, User, now
from ..security import decrypt_json, encrypt_json
from ..services import notifiers, pipeline_service, runner, scheduler
from ._common import audit

router = APIRouter(prefix="/api", tags=["自动化"])


# --------------------------------------------------------------------------- #
# 定时任务
# --------------------------------------------------------------------------- #
def _selected_pipelines(db: Session, payload: dict) -> tuple[list[Pipeline], str]:
    """取出请求里要定时的取数管道（支持同一平台多选）并校验平台一致性。

    pipeline_ids 为多选（新），pipeline_id 为单个（兼容）。返回 (管道列表, 平台名称)。
    """
    raw = payload.get("pipeline_ids")
    ids: list[int] = []
    if isinstance(raw, list):
        for value in raw:
            try:
                if str(value).strip():
                    ids.append(int(value))
            except (TypeError, ValueError):
                continue
    if not ids and payload.get("pipeline_id"):
        ids.append(int(payload["pipeline_id"]))
    if not ids:
        return [], ""
    pipelines: list[Pipeline] = []
    for pid in dict.fromkeys(ids):
        pipeline = db.get(Pipeline, pid)
        if not pipeline:
            raise HTTPException(400, f"取数管道 #{pid} 不存在")
        pipelines.append(pipeline)
    platform = str(payload.get("platform_name") or "").strip()
    platform_map = {
        p.id: pipeline_service.account_platforms(db, pipeline_service.merge_config(None, p.config))
        for p in pipelines
    }
    known = [name for names in platform_map.values() for name in names]
    if not platform and known:
        platform = known[0]
    if platform:
        wrong = [p.name for p in pipelines
                 if platform_map[p.id] and platform not in platform_map[p.id]]
        if wrong:
            raise HTTPException(
                400,
                f"同一个定时任务只能选同一平台的接口取数（{platform}）：" + "、".join(wrong),
            )
    return pipelines, platform


@router.get("/schedules")
def list_schedules(_: User = Depends(current_user), db: Session = Depends(db_session)):
    items = db.query(Schedule).order_by(Schedule.id.desc()).all()
    scripts = {s.id: s for s in db.query(Script).all()}
    pipelines = {p.id: p for p in db.query(Pipeline).all()}
    result = []
    for item in items:
        data = item.to_dict()
        data["description"] = scheduler.describe_cron(item.cron)
        script = scripts.get(item.script_id) if item.script_id else None
        ids = [pid for pid in (item.pipeline_ids or []) if pid] or ([item.pipeline_id] if item.pipeline_id else [])
        names = []
        for pid in ids:
            target = pipelines.get(pid)
            names.append(target.name if target else f"（管道 #{pid} 已删除）")
        data["target_type"] = "pipeline" if ids else "script"
        data["script_name"] = script.name if script else ("（脚本已删除）" if item.script_id else "")
        data["script_code"] = script.code if script else ""
        data["pipeline_name"] = (
            (names[0] + (f" 等 {len(names)} 个" if len(names) > 1 else "")) if names
            else ("（管道已删除）" if item.pipeline_id else "")
        )
        data["pipeline_names"] = names
        data["pipeline_count"] = len(ids)
        data["next_fire_times"] = scheduler.next_fire_times(item.cron, 3)
        result.append(data)
    return result


@router.post("/schedules")
def create_schedule(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    # 定时对象二选一：接口取数管道（pipeline_ids / pipeline_id，可多选）或脚本（script_id）
    pipelines, platform = _selected_pipelines(db, payload)
    pipeline = pipelines[0] if pipelines else None
    script = None if pipeline else db.get(Script, int(payload.get("script_id") or 0))
    if pipeline is None and script is None:
        raise HTTPException(400, "请选择要定时的脚本或接口取数管道")
    try:
        scheduler.parse_cron(payload.get("cron") or "")
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    default_name = (pipeline.name + (f" 等 {len(pipelines)} 个取数" if len(pipelines) > 1 else "")) \
        if pipeline else script.name
    schedule = Schedule(
        name=payload.get("name") or f"{default_name} 定时任务",
        script_id=script.id if script else None,
        pipeline_id=pipeline.id if pipeline else None,
        pipeline_ids=[p.id for p in pipelines],
        platform_name=platform,
        cron=payload.get("cron") or "0 9 * * *",
        params=payload.get("params") or {},
        enabled=bool(payload.get("enabled", True)),
        concurrency_policy=payload.get("concurrency_policy") or "skip",
        timeout_seconds=int(payload.get("timeout_seconds") or 0),
        notification_rule_ids=payload.get("notification_rule_ids") or [],
        created_by=user.username,
    )
    db.add(schedule)
    db.commit()
    scheduler.upsert(db, schedule)
    audit(db, request, user.username, "新建定时任务", schedule.name, schedule.cron)
    return schedule.to_dict()


@router.put("/schedules/{schedule_id}")
def update_schedule(
    schedule_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    schedule = db.get(Schedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "定时任务不存在")
    for field in ("name", "cron", "concurrency_policy"):
        if payload.get(field) is not None:
            setattr(schedule, field, payload[field])
    # 切换定时对象：传了 pipeline_ids / pipeline_id 就跑管道（可多选），传了 script_id 就跑脚本（互斥）
    if payload.get("pipeline_ids") or payload.get("pipeline_id"):
        pipelines, platform = _selected_pipelines(db, payload)
        if not pipelines:
            raise HTTPException(400, "请至少选择一条接口取数管道")
        schedule.pipeline_id = pipelines[0].id
        schedule.pipeline_ids = [p.id for p in pipelines]
        schedule.platform_name = platform
        schedule.script_id = None
    elif payload.get("script_id"):
        script = db.get(Script, int(payload["script_id"]))
        if not script:
            raise HTTPException(400, "脚本不存在")
        schedule.script_id = script.id
        schedule.pipeline_id = None
        schedule.pipeline_ids = []
        schedule.platform_name = ""
    if payload.get("params") is not None:
        schedule.params = payload["params"]
    if payload.get("timeout_seconds") is not None:
        schedule.timeout_seconds = int(payload["timeout_seconds"])
    if payload.get("enabled") is not None:
        schedule.enabled = bool(payload["enabled"])
    if payload.get("notification_rule_ids") is not None:
        schedule.notification_rule_ids = payload["notification_rule_ids"]
    try:
        scheduler.parse_cron(schedule.cron)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    schedule.updated_at = now()
    db.commit()
    scheduler.upsert(db, schedule)
    audit(db, request, user.username, "修改定时任务", schedule.name)
    return schedule.to_dict()


@router.delete("/schedules/{schedule_id}")
def delete_schedule(
    schedule_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    schedule = db.get(Schedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "定时任务不存在")
    scheduler.remove(schedule_id)
    db.delete(schedule)
    db.commit()
    audit(db, request, user.username, "删除定时任务", schedule.name)
    return {"ok": True}


@router.post("/schedules/{schedule_id}/toggle")
def toggle_schedule(
    schedule_id: int,
    payload: dict,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    schedule = db.get(Schedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "定时任务不存在")
    schedule.enabled = bool(payload.get("enabled", not schedule.enabled))
    db.commit()
    scheduler.upsert(db, schedule)
    return schedule.to_dict()


@router.post("/schedules/{schedule_id}/run-now")
def run_now(
    schedule_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    schedule = db.get(Schedule, schedule_id)
    if not schedule:
        raise HTTPException(404, "定时任务不存在")
    if schedule.pipeline_id or schedule.pipeline_ids:
        pipelines = [p for p in scheduler.pipeline_targets(db, schedule) if p.enabled]
        if not pipelines:
            raise HTTPException(400, "取数管道不存在或已停用")
        runs = []
        for pipeline in pipelines:
            try:
                runs.extend(pipeline_service.create_account_runs(
                    db, pipeline,
                    triggered_by=f"手动触发定时任务：{schedule.name}（{user.username}）",
                    trigger_type="schedule",
                ))
            except ValueError as exc:
                raise HTTPException(400, f"管道「{pipeline.name}」运行失败：{exc}") from exc
        if not runs:
            raise HTTPException(400, "没有可运行的账号")
        schedule.last_run_id = runs[0].id
        schedule.last_run_at = now()
        schedule.last_status = "queued"
        db.commit()
        runner.local_executor.notify_new_task()
        audit(db, request, user.username, "手动触发定时任务", schedule.name,
              f"{len(pipelines)} 条管道，共 {len(runs)} 个任务")
        data = runs[0].to_dict()
        data["sub_runs"] = len(runs)
        data["pipeline_count"] = len(pipelines)
        data["batch_id"] = runs[0].batch_id
        return data
    script = db.get(Script, schedule.script_id)
    if not script:
        raise HTTPException(400, "脚本不存在")
    run = runner.create_run(
        db,
        script,
        schedule.params,
        trigger_type="schedule",
        triggered_by=f"手动触发定时任务：{schedule.name}（{user.username}）",
        timeout_seconds=schedule.timeout_seconds or None,
    )
    schedule.last_run_id = run.id
    schedule.last_run_at = now()
    schedule.last_status = "queued"
    db.commit()
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "手动触发定时任务", schedule.name)
    return run.to_dict()


@router.post("/schedules/preview")
def preview(payload: dict, _: User = Depends(current_user)):
    cron = payload.get("cron") or ""
    try:
        scheduler.parse_cron(cron)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "description": scheduler.describe_cron(cron),
        "next_fire_times": scheduler.next_fire_times(cron, 5),
    }


# --------------------------------------------------------------------------- #
# 通知通道
# --------------------------------------------------------------------------- #
@router.get("/notifications/channels")
def channels(_: User = Depends(current_user)):
    return notifiers.CHANNEL_SCHEMA


@router.get("/notifications")
def list_notifications(_: User = Depends(current_user), db: Session = Depends(db_session)):
    return [n.to_dict() for n in db.query(Notification).order_by(Notification.id.desc()).all()]


@router.post("/notifications")
def create_notification(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    if db.query(Notification).filter(Notification.name == payload.get("name")).first():
        raise HTTPException(400, "通知名称已存在")
    notification = Notification(
        name=payload.get("name") or "未命名通知",
        channel=payload.get("channel") or "wecom",
        config_enc=encrypt_json(payload.get("config") or {}),
        enabled=bool(payload.get("enabled", True)),
        remark=payload.get("remark") or "",
    )
    db.add(notification)
    db.commit()
    audit(db, request, user.username, "新建通知通道", notification.name)
    return notification.to_dict()


@router.put("/notifications/{notification_id}")
def update_notification(
    notification_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    notification = db.get(Notification, notification_id)
    if not notification:
        raise HTTPException(404, "通知不存在")
    if payload.get("name"):
        notification.name = payload["name"]
    if payload.get("channel"):
        notification.channel = payload["channel"]
    if payload.get("remark") is not None:
        notification.remark = payload["remark"]
    if payload.get("enabled") is not None:
        notification.enabled = bool(payload["enabled"])
    if payload.get("config") is not None:
        old = decrypt_json(notification.config_enc)
        incoming = payload["config"] or {}
        # 前端回传 ******** 时保留原值
        for key, value in incoming.items():
            if value == "******":
                incoming[key] = old.get(key, "")
        notification.config_enc = encrypt_json(incoming)
    db.commit()
    audit(db, request, user.username, "修改通知通道", notification.name)
    return notification.to_dict()


@router.delete("/notifications/{notification_id}")
def delete_notification(
    notification_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    notification = db.get(Notification, notification_id)
    if not notification:
        raise HTTPException(404, "通知不存在")
    db.delete(notification)
    db.commit()
    audit(db, request, user.username, "删除通知通道", notification.name)
    return {"ok": True}


@router.post("/notifications/{notification_id}/test")
def test_notification(
    notification_id: int,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    notification = db.get(Notification, notification_id)
    if not notification:
        raise HTTPException(404, "通知不存在")
    ok, message = notifiers.test_notification(db, notification)
    notification.last_test_at = now()
    notification.last_test_ok = ok
    notification.last_test_msg = message[:480]
    db.commit()
    return {"ok": ok, "message": message}


# --------------------------------------------------------------------------- #
# 通知规则
# --------------------------------------------------------------------------- #
@router.get("/notify-rules")
def list_rules(_: User = Depends(current_user), db: Session = Depends(db_session)):
    rules = db.query(NotifyRule).order_by(NotifyRule.id.desc()).all()
    scripts = {s.id: s.name for s in db.query(Script).all()}
    pipelines_map = {p.id: p.name for p in db.query(Pipeline).all()}
    notifications = {n.id: n.name for n in db.query(Notification).all()}
    result = []
    for rule in rules:
        data = rule.to_dict()
        if rule.pipeline_id:
            data["script_name"] = f"取数管道：{pipelines_map.get(rule.pipeline_id, '已删除')}"
        else:
            data["script_name"] = scripts.get(rule.script_id) if rule.script_id else "全部脚本"
        data["notification_names"] = [notifications.get(i, f"已删除#{i}") for i in rule.notification_ids or []]
        result.append(data)
    return result


@router.post("/notify-rules")
def create_rule(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    rule = NotifyRule(
        name=payload.get("name") or "新通知规则",
        script_id=int(payload["script_id"]) if payload.get("script_id") else None,
        pipeline_id=int(payload["pipeline_id"]) if payload.get("pipeline_id") else None,
        notification_ids=payload.get("notification_ids") or [],
        events=payload.get("events") or ["any"],
        include_result=bool(payload.get("include_result", True)),
        title_template=payload.get("title_template") or "",
        enabled=bool(payload.get("enabled", True)),
    )
    if not rule.notification_ids:
        raise HTTPException(400, "请至少选择一个通知通道")
    db.add(rule)
    db.commit()
    audit(db, request, user.username, "新建通知规则", rule.name)
    return rule.to_dict()


@router.put("/notify-rules/{rule_id}")
def update_rule(
    rule_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    rule = db.get(NotifyRule, rule_id)
    if not rule:
        raise HTTPException(404, "规则不存在")
    if payload.get("name") is not None:
        rule.name = payload["name"]
    if "script_id" in payload:
        rule.script_id = int(payload["script_id"]) if payload["script_id"] else None
    if "pipeline_id" in payload:
        rule.pipeline_id = int(payload["pipeline_id"]) if payload["pipeline_id"] else None
    if payload.get("notification_ids") is not None:
        rule.notification_ids = payload["notification_ids"]
    if payload.get("events") is not None:
        rule.events = payload["events"]
    if payload.get("include_result") is not None:
        rule.include_result = bool(payload["include_result"])
    if payload.get("title_template") is not None:
        rule.title_template = payload["title_template"]
    if payload.get("enabled") is not None:
        rule.enabled = bool(payload["enabled"])
    rule.updated_at = now()
    db.commit()
    audit(db, request, user.username, "修改通知规则", rule.name)
    return rule.to_dict()


@router.delete("/notify-rules/{rule_id}")
def delete_rule(
    rule_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    rule = db.get(NotifyRule, rule_id)
    if not rule:
        raise HTTPException(404, "规则不存在")
    db.delete(rule)
    db.commit()
    audit(db, request, user.username, "删除通知规则", rule.name)
    return {"ok": True}
