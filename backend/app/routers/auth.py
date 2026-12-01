"""登录认证与用户管理。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_admin
from ..models import User, now
from ..security import create_token, hash_password, verify_password
from ._common import audit

router = APIRouter(prefix="/api/auth", tags=["认证"])
users_router = APIRouter(prefix="/api/users", tags=["用户"])


class LoginPayload(BaseModel):
    username: str
    password: str


class PasswordPayload(BaseModel):
    old_password: str = ""
    new_password: str


class UserPayload(BaseModel):
    username: str
    password: str = ""
    display_name: str = ""
    role: str = "operator"
    is_active: bool = True


@router.post("/login")
def login(payload: LoginPayload, request: Request, db: Session = Depends(db_session)):
    user = db.query(User).filter(User.username == payload.username.strip()).first()
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(401, "用户名或密码错误")
    if not user.is_active:
        raise HTTPException(403, "账号已停用，请联系管理员")
    user.last_login_at = now()
    db.commit()
    audit(db, request, user.username, "登录", "-", "登录成功")
    token = create_token(user.username, user.role)
    return {"token": token, "user": user.to_dict()}


@router.get("/me")
def me(user: User = Depends(current_user)):
    return user.to_dict()


@router.post("/change-password")
def change_password(
    payload: PasswordPayload,
    request: Request,
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    if len(payload.new_password) < 6:
        raise HTTPException(400, "新密码至少 6 位")
    if not verify_password(payload.old_password, user.password_hash):
        raise HTTPException(400, "原密码不正确")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    audit(db, request, user.username, "修改密码", user.username)
    return {"ok": True}


@users_router.get("")
def list_users(_: User = Depends(require_admin), db: Session = Depends(db_session)):
    return [u.to_dict() for u in db.query(User).order_by(User.id).all()]


@users_router.post("")
def create_user(
    payload: UserPayload,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(400, "用户名已存在")
    if len(payload.password) < 6:
        raise HTTPException(400, "密码至少 6 位")
    user = User(
        username=payload.username.strip(),
        display_name=payload.display_name or payload.username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=payload.is_active,
    )
    db.add(user)
    db.commit()
    audit(db, request, admin.username, "新增用户", payload.username)
    return user.to_dict()


@users_router.put("/{user_id}")
def update_user(
    user_id: int,
    payload: UserPayload,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "用户不存在")
    user.display_name = payload.display_name or user.display_name
    user.role = payload.role or user.role
    user.is_active = payload.is_active
    if payload.password:
        if len(payload.password) < 6:
            raise HTTPException(400, "密码至少 6 位")
        user.password_hash = hash_password(payload.password)
    db.commit()
    audit(db, request, admin.username, "修改用户", user.username)
    return user.to_dict()


@users_router.delete("/{user_id}")
def delete_user(
    user_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    user = db.get(User, user_id)
    if not user:
        raise HTTPException(404, "用户不存在")
    if user.username == admin.username:
        raise HTTPException(400, "不能删除当前登录账号")
    db.delete(user)
    db.commit()
    audit(db, request, admin.username, "删除用户", user.username)
    return {"ok": True}
