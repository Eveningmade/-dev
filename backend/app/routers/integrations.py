"""集成凭据：影刀开放接口（AppKey/Secret）、钉钉开放平台（CorpId/AppSecret/群机器人）。

一次配置，平台与脚本共用：平台管理里的「影刀流程登录 → 开放接口」可以只填任务/应用 uuid，
业务脚本通过 `sp_sdk.yingdao()` / `sp_sdk.dingtalk()` 使用同一份凭据。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_admin
from ..models import User
from ..services import cookie_sink, integrations
from ._common import audit

router = APIRouter(prefix="/api/integrations", tags=["集成凭据"])


def _detail(db: Session, key: str) -> dict:
    item = dict(integrations.schema(key) or {})
    item.update(integrations.public(db, key))
    return item


@router.get("")
def list_integrations(_: User = Depends(current_user), db: Session = Depends(db_session)):
    """集成凭据列表：字段定义 + 当前配置（密钥只返回是否已配置与掩码）。"""
    return {"items": [_detail(db, item["key"]) for item in integrations.SCHEMA]}


@router.get("/{key}")
def get_integration(key: str, _: User = Depends(current_user), db: Session = Depends(db_session)):
    if integrations.schema(key) is None:
        raise HTTPException(404, "未知的集成凭据")
    return _detail(db, key)


@router.put("/{key}")
def update_integration(
    key: str,
    payload: dict,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    """保存集成凭据；密钥留空（或回传掩码）表示不修改，clear 里列出的字段会被清空。"""
    item = integrations.schema(key)
    if item is None:
        raise HTTPException(404, "未知的集成凭据")
    values = payload.get("values") if isinstance(payload.get("values"), dict) else payload
    integrations.merge(db, key, values, clear=payload.get("clear") or [])
    audit(db, request, user.username, "修改集成凭据", item["name"])
    return _detail(db, key)


@router.post("/{key}/test")
def test_integration(
    key: str,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    """测试凭据：影刀=取一次 accessToken；钉钉=取 accessToken + 发一条测试群消息（如配了机器人）。"""
    item = integrations.schema(key)
    if item is None:
        raise HTTPException(404, "未知的集成凭据")
    ready, reason = integrations.is_ready(db, key)
    if not ready:
        raise HTTPException(400, f"请先补全配置：{reason}")
    config = integrations.get(db, key)
    if key == integrations.KEY_YINGDAO:
        result = integrations.test_yingdao(config)
    elif key == integrations.KEY_COOKIE:
        result = cookie_sink.test_write(db, config)
    else:
        result = integrations.test_dingtalk(config)
    audit(db, request, user.username, "测试集成凭据", f"{item['name']}："
          f"{'成功' if result.get('ok') else '失败'}")
    return result


@router.post("/{key}/reveal")
def reveal_integration(
    key: str,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    """管理员查看明文密钥（页面上默认只显示掩码）。"""
    item = integrations.schema(key)
    if item is None:
        raise HTTPException(404, "未知的集成凭据")
    config = integrations.get(db, key)
    secrets = {name: config.get(name, "") for name in integrations.secret_fields(key)}
    audit(db, request, user.username, "查看集成凭据密钥", item["name"])
    return {"values": secrets}
