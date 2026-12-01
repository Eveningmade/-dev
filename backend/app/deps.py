"""FastAPI 依赖项：认证、权限、数据库会话。"""
from __future__ import annotations

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from .database import get_session
from .models import User, Worker
from .security import decode_token

ROLE_LEVEL = {"viewer": 1, "operator": 2, "admin": 3}


def db_session(db: Session = Depends(get_session)) -> Session:
    return db


def _user_from_token(token: str, db: Session) -> User:
    payload = decode_token(token)
    if not payload:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "登录状态已失效，请重新登录")
    user = db.query(User).filter(User.username == payload.get("sub")).first()
    if not user or not user.is_active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "账号不存在或已停用")
    return user


def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    db: Session = Depends(db_session),
) -> User:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    token = token or request.cookies.get("sp_token", "")
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "未登录")
    return _user_from_token(token, db)


def require_role(minimum: str):
    level = ROLE_LEVEL.get(minimum, 3)

    def _checker(user: User = Depends(current_user)) -> User:
        if ROLE_LEVEL.get(user.role, 0) < level:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"需要 {minimum} 及以上权限")
        return user

    return _checker


require_admin = require_role("admin")
require_operator = require_role("operator")


def current_worker(
    x_worker_token: str | None = Header(default=None),
    db: Session = Depends(db_session),
) -> Worker:
    if not x_worker_token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "缺少 X-Worker-Token")
    worker = db.query(Worker).filter(Worker.worker_key == x_worker_token).first()
    if not worker:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "执行节点未注册或令牌无效")
    if not worker.enabled:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "执行节点已被禁用")
    return worker
