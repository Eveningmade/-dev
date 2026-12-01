# -*- coding: utf-8 -*-
"""组织架构与权限矩阵：应用标签 / 用户部门 / Skill 可见范围。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_admin
from ..models import Pipeline, User
from ..services import agent_skills, permissions as perm_service

router = APIRouter(prefix="/api/permissions", tags=["权限矩阵"])


@router.get("/matrix")
def matrix(_: User = Depends(require_admin), db: Session = Depends(db_session)):
    pipelines = (
        db.query(Pipeline)
        .filter(Pipeline.deleted_at.is_(None))
        .order_by(Pipeline.id)
        .all()
    )
    users = db.query(User).order_by(User.id).all()
    return {
        "departments": list(perm_service.DEPARTMENTS),
        "pipelines": [
            {
                "id": row.id,
                "name": row.name,
                "code": row.code,
                "enabled": row.enabled,
                "app_tags": row.app_tags or [],
            }
            for row in pipelines
        ],
        "skills": [
            {
                "name": skill.name,
                "label": skill.label or skill.name,
                "description": skill.description,
                "departments": list(getattr(skill, "departments", ()) or ()),
            }
            for skill in agent_skills.all_skills()
        ],
        "users": [
            {
                "id": row.id,
                "username": row.username,
                "display_name": row.display_name,
                "role": row.role,
                "department": row.department or "",
            }
            for row in users
        ],
    }


@router.put("/pipelines/{pipeline_id}/tags")
def update_pipeline_tags(
    pipeline_id: int,
    payload: dict,
    _: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    pipeline = db.get(Pipeline, pipeline_id)
    if not pipeline:
        raise HTTPException(404, "任务不存在")
    tags = payload.get("tags")
    if not isinstance(tags, list) or any(not isinstance(tag, str) for tag in tags):
        raise HTTPException(400, "tags 必须是字符串数组")
    pipeline.app_tags = sorted({tag.strip() for tag in tags if tag.strip()})
    db.commit()
    return {"id": pipeline.id, "app_tags": pipeline.app_tags or []}


@router.put("/users/{user_id}/department")
def update_user_department(
    user_id: int,
    payload: dict,
    _: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "用户不存在")
    department = str(payload.get("department") or "").strip()
    user.department = department
    db.commit()
    return {"id": user.id, "department": user.department}


@router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(db_session)):
    return {
        "username": user.username,
        "role": user.role,
        "department": user.department or "",
        "skills": [
            skill.name
            for skill in agent_skills.all_skills()
            if perm_service.skill_allowed(skill, user)
        ],
        "pipeline_ids": [row.id for row in perm_service.allowed_pipelines(db, user)],
    }
