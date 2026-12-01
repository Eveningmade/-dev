"""登录平台管理：一个平台一套登录规则，账号按平台归集。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import current_user, db_session, require_operator
from ..models import Credential, Platform, Run, User
from ..services import browser_env, login_service, platform_templates, runner, yingdao_login_source
from ._common import audit, split_tags

router = APIRouter(prefix="/api/platforms", tags=["平台"])

EDITABLE = (
    "name", "category", "login_url", "home_url", "login_mode", "login_steps", "success_check",
    "check_config", "cookie_domains", "cookie_names", "manual_timeout", "browser_channel",
    "auto_check_interval", "auto_relogin", "auto_login_cron", "enabled", "remark",
    "fallback_manual_login", "manual_node", "login_channels", "yingdao_api", "cookie_wait_seconds",
    "cookie_source",
)


@router.get("/meta")
def meta(_: User = Depends(current_user), db: Session = Depends(db_session)):
    """平台配置页所需的元信息：登录通道、影刀登录默认配置、可测试账号。"""
    YINGDAO_API_DEFAULT = yingdao_login_source.YINGDAO_API_DEFAULT

    return {
        "channels": [
            {
                "value": login_service.CHANNEL_AUTO,
                "label": login_service.CHANNEL_TEXT[login_service.CHANNEL_AUTO],
                "desc": "内置登录器用无头浏览器按登录步骤自动登录，适合无滑块验证的站点",
                "require": "platform.login_steps",
            },
            {
                "value": login_service.CHANNEL_YINGDAO,
                "label": login_service.CHANNEL_TEXT[login_service.CHANNEL_YINGDAO],
                "desc": "调影刀完成登录：开放接口（AppKey + 任务 uuid，推荐）或通用 HTTP 调用",
                "require": "yingdao_api（accessKeyId/Secret + 任务/应用 uuid，或 HTTP 地址）",
            },
            {
                "value": login_service.CHANNEL_MANUAL,
                "label": login_service.CHANNEL_TEXT[login_service.CHANNEL_MANUAL],
                "desc": "弹出浏览器窗口，由人工完成滑块 / 验证码 / 扫码后自动抓取 Cookie",
                "require": "",
            },
        ],
        "default_chain": login_service.DEFAULT_CHAIN,
        "yingdao_api_default": YINGDAO_API_DEFAULT,
        "accounts": [
            {
                "id": item.id,
                "name": item.name,
                "platform_id": item.platform_id,
                "platform": item.platform or "",
                "shop_name": item.shop_name or "",
                "username": item.username or "",
                "login_status": item.login_status or "unknown",
                "cookie_count": item.cookie_count or 0,
                "disabled_channels": item.disabled_channels or [],
            }
            for item in db.query(Credential)
            .filter(Credential.is_sub.isnot(True))
            .order_by(Credential.id.desc())
            .all()
        ],
        "browser": browser_env.detect(),
    }


def _get(db: Session, platform_id: int) -> Platform:
    platform = db.get(Platform, platform_id)
    if not platform:
        raise HTTPException(404, "平台不存在")
    return platform


def _code_of(db: Session, name: str, code: str = "") -> str:
    from ..services.script_manager import slugify

    base = slugify(code or name, "platform")
    candidate = base
    index = 2
    while db.query(Platform).filter(Platform.code == candidate).first():
        candidate = f"{base}_{index}"
        index += 1
    return candidate


def _account_stats(db: Session, platform_id: int) -> dict:
    accounts = (
        db.query(Credential)
        .filter(Credential.platform_id == platform_id, Credential.is_sub.isnot(True))
        .all()
    )
    return {
        "account_count": len(accounts),
        "valid": sum(1 for c in accounts if c.login_status == "valid"),
        "invalid": sum(1 for c in accounts if c.login_status == "invalid"),
        "unknown": sum(1 for c in accounts if (c.login_status or "unknown") not in ("valid", "invalid")),
    }


@router.get("")
def list_platforms(_: User = Depends(current_user), db: Session = Depends(db_session)):
    platforms = db.query(Platform).order_by(Platform.id).all()
    result = []
    for platform in platforms:
        data = platform.to_dict()
        data.update(_account_stats(db, platform.id))
        data["pending"] = (
            db.query(Run)
            .filter(Run.platform_id == platform.id, Run.status.in_(("queued", "running")))
            .count()
        )
        result.append(data)
    return result


@router.get("/templates")
def list_templates(_: User = Depends(current_user)):
    base = settings.public_host or ""
    if base and not base.startswith("http"):
        base = f"http://{base}"
    return platform_templates.templates(base)


@router.get("/step-reference")
def step_reference(_: User = Depends(current_user)):
    return {
        "steps": platform_templates.step_reference(),
        "browser": browser_env.detect(),
    }


@router.post("")
def create_platform(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请填写平台名称")
    template = None
    if payload.get("template_code"):
        template = platform_templates.find_template(payload["template_code"], _base_url())

    platform = Platform(
        code=_code_of(db, name, payload.get("code") or ""),
        name=name,
        category=payload.get("category") or (template or {}).get("category") or "电商平台",
        login_url=payload.get("login_url") or (template or {}).get("login_url") or "",
        home_url=payload.get("home_url") or (template or {}).get("home_url") or "",
        login_steps=payload.get("login_steps") or (template or {}).get("login_steps") or [],
        success_check=payload.get("success_check") or (template or {}).get("success_check") or {},
        check_config=payload.get("check_config") or (template or {}).get("check_config") or {},
        cookie_domains=payload.get("cookie_domains") or (template or {}).get("cookie_domains") or [],
        cookie_names=payload.get("cookie_names") or (template or {}).get("cookie_names") or [],
        manual_timeout=int(payload.get("manual_timeout") or 180),
        browser_channel=payload.get("browser_channel") or browser_env.default_channel(),
        auto_check_interval=int(payload.get("auto_check_interval") or 0),
        auto_relogin=bool(payload.get("auto_relogin", True)),
        auto_login_cron=(payload.get("auto_login_cron") or "").strip(),
        login_channels=payload.get("login_channels") or ["auto", "yingdao", "manual"],
        yingdao_api=yingdao_login_source.merge_api(None, payload.get("yingdao_api")),
        cookie_wait_seconds=int(payload.get("cookie_wait_seconds") or 900),
        cookie_source=(payload.get("cookie_source") or "local"),
        remark=payload.get("remark") or (template or {}).get("remark") or "",
    )
    _validate_cron(platform.auto_login_cron)
    db.add(platform)
    db.commit()
    _reload_jobs()
    audit(db, request, user.username, "新建平台", platform.name)
    return platform.to_dict()


def _validate_cron(cron: str) -> None:
    if not cron:
        return
    from ..services import scheduler

    try:
        scheduler.parse_cron(cron)
    except ValueError as exc:
        raise HTTPException(400, f"定时登录表达式有误：{exc}") from exc


def _reload_jobs() -> None:
    from ..services import scheduler

    try:
        scheduler.reload_all()
    except Exception:
        pass


@router.put("/{platform_id}")
def update_platform(
    platform_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    platform = _get(db, platform_id)
    for field in EDITABLE:
        # 影刀配置单独处理（密钥要加密保存、前端不回传密钥时沿用旧值），不能在这里直接覆盖
        if field == "yingdao_api":
            continue
        if field in payload and payload[field] is not None:
            setattr(platform, field, payload[field])
    if "auto_check_interval" in payload:
        platform.auto_check_interval = int(payload["auto_check_interval"] or 0)
    if "manual_timeout" in payload:
        platform.manual_timeout = int(payload["manual_timeout"] or 180)
    if "auto_relogin" in payload:
        platform.auto_relogin = bool(payload["auto_relogin"])
    if "enabled" in payload:
        platform.enabled = bool(payload["enabled"])
    if payload.get("auto_login_cron") is not None:
        platform.auto_login_cron = (payload.get("auto_login_cron") or "").strip()
    if "login_channels" in payload and payload["login_channels"] is not None:
        channels = [item for item in payload["login_channels"] if item in login_service.DEFAULT_CHAIN]
        platform.login_channels = channels or ["auto", "manual"]
    if isinstance(payload.get("yingdao_api"), dict):
        platform.yingdao_api = yingdao_login_source.merge_api(platform.yingdao_api, payload["yingdao_api"])
    if "cookie_wait_seconds" in payload:
        platform.cookie_wait_seconds = max(60, int(payload["cookie_wait_seconds"] or 900))
    if payload.get("cookie_source") is not None:
        source = str(payload["cookie_source"]).strip().lower()
        platform.cookie_source = source if source in ("local", "cookie_store") else "local"
    _validate_cron(platform.auto_login_cron or "")
    db.commit()
    _reload_jobs()
    audit(db, request, user.username, "修改平台", platform.name)
    return platform.to_dict()


@router.post("/{platform_id}/test-yingdao")
def test_yingdao_login(
    platform_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """测试影刀登录通道：用指定账号跑一次影刀流程登录，结果看任务日志。"""
    platform = _get(db, platform_id)
    # 与登录编排一致：平台级没填 AppKey/Secret 时回落全局集成凭据，不能只校验平台配置
    ready, reason = login_service.yingdao_ready_for(db, platform)
    if not ready:
        raise HTTPException(400, f"影刀登录通道还不可用：{reason}")
    account_id = int(payload.get("account_id") or 0)
    if not account_id:
        account = db.query(Credential).filter(Credential.platform_id == platform.id).first()
        if not account:
            raise HTTPException(400, "该平台下还没有账号，请先在「平台账号」中添加")
        account_id = account.id
    account = db.get(Credential, account_id)
    if account is None:
        raise HTTPException(404, "账号不存在")
    try:
        run = login_service.create_login_run(
            db, account,
            channel="yingdao",
            triggered_by=f"影刀通道测试（{user.username}）",
            trigger_type="manual",
            allow_duplicate=False,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "测试影刀登录通道", f"{platform.name} / {account.name}")
    data = run.to_dict()
    data["account_name"] = account.name
    return data


@router.delete("/{platform_id}")
def delete_platform(
    platform_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    platform = _get(db, platform_id)
    count = db.query(Credential).filter(Credential.platform_id == platform_id).count()
    if count:
        raise HTTPException(400, f"该平台下还有 {count} 个账号，请先转移或删除账号")
    db.delete(platform)
    db.commit()
    _reload_jobs()
    audit(db, request, user.username, "删除平台", platform.name)
    return {"ok": True}


@router.get("/{platform_id}/accounts")
def platform_accounts(platform_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    _get(db, platform_id)
    accounts = (
        db.query(Credential).filter(Credential.platform_id == platform_id).order_by(Credential.id.desc()).all()
    )
    return [c.to_dict() for c in accounts]


@router.post("/{platform_id}/login-all")
def login_all(
    platform_id: int,
    payload: dict | None = None,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """批量登录该平台下所有账号（或指定账号）。"""
    platform = _get(db, platform_id)
    payload = payload or {}
    query = db.query(Credential).filter(Credential.platform_id == platform_id, Credential.enabled.is_(True))
    if payload.get("account_ids"):
        query = query.filter(Credential.id.in_([int(i) for i in payload["account_ids"]]))
    accounts = query.all()
    if not accounts:
        raise HTTPException(400, "该平台下没有可登录的账号")
    result = login_service.batch_runs(
        db, accounts, "login",
        headless=payload.get("headless") if payload.get("headless") is not None else None,
        triggered_by=user.username,
    )
    from ..services import runner

    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "批量登录", platform.name, f"成功 {len(result['created'])} 个")
    return result


@router.post("/{platform_id}/check-all")
def check_all(
    platform_id: int,
    payload: dict | None = None,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    platform = _get(db, platform_id)
    accounts = (
        db.query(Credential)
        .filter(Credential.platform_id == platform_id, Credential.enabled.is_(True), Credential.cookie_enc != "")
        .all()
    )
    if not accounts:
        raise HTTPException(400, "该平台下没有已登录保存 Cookie 的账号")
    result = login_service.batch_runs(db, accounts, "check", triggered_by=user.username)
    from ..services import runner

    runner.local_executor.notify_new_task()
    return result


def _base_url() -> str:
    host = settings.public_host or ""
    if host and not host.startswith("http"):
        host = f"http://{host}"
    return host or f"http://127.0.0.1:{settings.port}"


def ensure_demo_platform(db: Session) -> None:
    """首次启动时写入演示平台，便于快速体验登录全流程。"""
    if db.query(Platform).count() > 0:
        return
    template = platform_templates.find_template("demo", _base_url())
    if not template:
        return
    template = dict(template)
    template["code"] = "demo"
    platform = Platform(
        code=template["code"],
        name=template["name"],
        category=template["category"],
        login_url=template["login_url"],
        home_url=template["home_url"],
        login_steps=template["login_steps"],
        success_check=template["success_check"],
        check_config=template["check_config"],
        cookie_domains=template["cookie_domains"],
        cookie_names=template["cookie_names"],
        browser_channel=browser_env.default_channel(),
        auto_check_interval=0,
        auto_relogin=True,
        remark=template["remark"],
    )
    db.add(platform)
    db.commit()


__all__ = ["router", "ensure_demo_platform"]
