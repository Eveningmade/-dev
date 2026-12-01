# -*- coding: utf-8 -*-
"""智能助手 API：自然语言 -> Skill -> 平台现有 RPA 能力。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import Pipeline, Run, User
from ..services import agent_skills, permissions, pipeline_service, runner

router = APIRouter(prefix="/api/agent", tags=["智能助手"])


@router.get("/skills")
def skills(user: User = Depends(current_user)):
    # 动态工具发现：只把当前用户有权限的 Skill 交给前端/大模型
    return [
        {
            "name": skill.name,
            "label": skill.label or skill.name,
            "icon": skill.icon,
            "description": skill.description,
            "examples": skill.examples,
            "departments": list(getattr(skill, "departments", ()) or ()),
        }
        for skill in agent_skills.all_skills()
        if permissions.skill_allowed(skill, user)
    ]


@router.post("/chat")
def chat(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    message = (payload.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "请输入要执行的指令")

    skill, params = agent_skills.match(message)
    if skill and not permissions.skill_allowed(skill, user):
        return {"reply": permissions.DENIED_REPLY, "skill": None, "card": None}
    if payload.get("pipeline_id"):
        target = db.get(Pipeline, int(payload["pipeline_id"]))
        if not permissions.pipeline_allowed(target, user):
            return {"reply": permissions.DENIED_REPLY, "skill": None, "card": None}
        params["pipeline_id"] = int(payload["pipeline_id"])
    if payload.get("wait_seconds") is not None:
        params["wait_seconds"] = int(payload["wait_seconds"])
    if payload.get("dry_run") is not None:
        params["dry_run"] = bool(payload["dry_run"])

    if not skill:
        examples = []
        for item in agent_skills.all_skills():
            if permissions.skill_allowed(item, user):
                examples.extend(item.examples[:2])
        return {
            "reply": "还不确定您的意图，点下面的推荐指令试试。",
            "skill": None,
            "card": {
                "type": "suggest",
                "title": "推荐指令",
                "items": [{"text": item} for item in examples[:5]],
            },
        }

    try:
        result = skill.handler(db, user, request, message, params)
    except HTTPException as exc:
        result = {"reply": f"执行失败：{exc.detail}", "card": None}
    except Exception as exc:  # noqa: BLE001 - 助手页要把异常变成可读回复，而不是 500
        result = {"reply": f"执行失败：{exc}", "card": None}

    return {
        "reply": result.get("reply") or "已处理。",
        "skill": skill.name,
        "card": result.get("card"),
    }


@router.get("/runs/{run_id}")
def run_status(run_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    data = run.to_dict()
    data["summary"] = pipeline_service.run_summary(run)
    data["progress"] = run.progress or 0
    raw_log = runner.read_log(run_id)["text"]
    lines = [
        line.strip()
        for line in raw_log.splitlines()
        if line.strip() and not line.strip().startswith("##SP_PROGRESS##")
    ]
    data["log_tail"] = "\n".join(lines[-3:])[-400:]
    return data
