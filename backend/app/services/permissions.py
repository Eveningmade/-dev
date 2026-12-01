# -*- coding: utf-8 -*-
"""应用权限：数据层 + 路由层硬隔离，不依赖 Prompt 约束。

设计约定：
- `users.department` 表示用户部门（财务 / 电商 / 运营…）。
- `pipelines.app_tags` 表示可访问该任务的部门白名单；已分配部门的用户只能看到白名单内的任务。
- 管理员绕过所有限制；未设置部门的老账号保持原有可见范围，避免升级后突然不可用。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Pipeline, User

DEPARTMENTS = ("电商", "财务", "运营")
DENIED_REPLY = "抱歉，您当前账号暂无跨部门数据查询权限，如需请申请。"


def user_tags(user: User | None) -> set[str] | None:
    """返回用户可见标签；None 表示全部可见。"""
    if not user:
        return set()
    if user.role == "admin":
        return None
    department = (getattr(user, "department", "") or "").strip()
    if not department:
        return None  # 旧账号未分配部门：保持兼容
    return {department, "通用"}


def pipeline_allowed(pipeline: Pipeline | None, user: User | None) -> bool:
    if not pipeline:
        return False
    tags = user_tags(user)
    if tags is None:
        return True
    required = getattr(pipeline, "app_tags", None) or []
    # 已分配部门的用户走白名单：未勾选任何部门的普通任务对其不可见
    return bool(set(required) & tags)


def allowed_pipelines(db: Session, user: User | None) -> list[Pipeline]:
    rows = (
        db.query(Pipeline)
        .filter(Pipeline.deleted_at.is_(None), Pipeline.enabled.is_(True))
        .order_by(Pipeline.id)
        .all()
    )
    return [row for row in rows if pipeline_allowed(row, user)]


def skill_allowed(skill, user: User | None) -> bool:
    """Skill 级权限：departments 为空表示所有部门可用。"""
    required = getattr(skill, "departments", None) or ()
    if not required:
        return True
    if user and user.role == "admin":
        return True
    department = (getattr(user, "department", "") or "").strip() if user else ""
    if not department:
        return True
    return department in required
