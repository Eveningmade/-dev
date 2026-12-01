"""登录编排：把「登录」与「登录态检测」变成平台任务，并负责 Cookie 回写与自动重登。

设计要点
--------
* 登录任务复用平台的调度 / 并行 / 日志 / 通知体系，任务类型 `kind=login` / `kind=check`；
* 账号密码不写入任务参数（数据库里只留 `_login_account_id`），执行时才解密注入；
* 登录成功后由 `apply_result` 把 Cookie 加密写回账号，业务流程运行时直接使用 Cookie。
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Credential, Pipeline, Platform, Run, Script
from ..security import decrypt_json, decrypt_text, encrypt_json
from . import (
    builtin_scripts,
    cookie_sink,
    integrations,
    runner,
    runtime_config,
    script_manager,
    yingdao_login_source,
)

LOGIN_KINDS = ("login", "check")


def _now() -> datetime:
    return datetime.now()


def parse_dt(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(value)[:19], fmt)
        except ValueError:
            continue
    return None


def platform_of(db: Session, credential: Credential) -> Platform | None:
    if credential.platform_id:
        platform = db.get(Platform, credential.platform_id)
        if platform:
            return platform
    if credential.platform:
        return db.query(Platform).filter(Platform.name == credential.platform).first()
    return None


def platform_payload(platform: Platform) -> dict:
    return {
        "id": platform.id,
        "code": platform.code,
        "name": platform.name,
        "login_url": platform.login_url,
        "home_url": platform.home_url,
        "steps": platform.login_steps or [],
        "success_check": platform.success_check or {},
        "check_config": platform.check_config or {},
        "cookie_domains": platform.cookie_domains or [],
        "cookie_names": platform.cookie_names or [],
        "manual_timeout": platform.manual_timeout or 180,
        "browser_channel": platform.browser_channel or "auto",
    }


def account_brief(credential: Credential) -> dict:
    """不含密码的账号信息，可安全落库到任务参数里。"""
    return {
        "id": credential.id,
        "name": credential.name,
        "username": credential.username,
        "shop_name": credential.shop_name,
        "platform": credential.platform,
        "login_status": credential.login_status or "unknown",
    }


def pending_run(db: Session, credential_id: int, kinds: tuple[str, ...] = LOGIN_KINDS) -> Run | None:
    return (
        db.query(Run)
        .filter(
            Run.credential_id == credential_id,
            Run.kind.in_(kinds),
            Run.status.in_(("queued", "running")),
        )
        .order_by(Run.id.desc())
        .first()
    )


# --------------------------------------------------------------------------- #
# Cookie 获取通道（逐级降级）：自动登录 → 影刀流程 → 人工登录
# --------------------------------------------------------------------------- #
CHANNEL_AUTO = "auto"
CHANNEL_YINGDAO = "yingdao"
CHANNEL_MANUAL = "manual"
DEFAULT_CHAIN: list[str] = [CHANNEL_AUTO, CHANNEL_YINGDAO, CHANNEL_MANUAL]
CHANNEL_TEXT = {
    CHANNEL_AUTO: "自动登录（无头浏览器）",
    CHANNEL_YINGDAO: "影刀流程登录（HTTP 调用）",
    CHANNEL_MANUAL: "人工登录（弹出浏览器窗口）",
}
LOGIN_STATUS_TEXT = {
    "valid": "登录有效",
    "invalid": "登录失效",
    "partial": "登录态不完整",
    "logging": "登录中",
    "manual": "等待人工登录",
    "unknown": "未登录",
}

# 会话类 Cookie 的特征词：登录成功后若一个都没抓到，说明大概率只拿到跟踪类 Cookie（残缺会话）
_SESSION_COOKIE_HINTS = (
    "sess", "token", "login", "unb", "lgc", "sid", "sn", "sg", "havana",
    "ticket", "jwt", "scm", "cookie1", "cookie2", "ctoken",
)


def cookie_session_info(cookies: list[dict]) -> dict:
    """返回 Cookie 集合里的会话情况，用于判断登录态是否完整。"""
    names = [str(c.get("name") or "") for c in cookies if isinstance(c, dict)]
    session_names = [n for n in names if any(h in n.lower() for h in _SESSION_COOKIE_HINTS)]
    return {
        "total": len(names),
        "session_names": session_names,
        "session_present": bool(session_names),
    }


def yingdao_ready_for(db: Session, platform: Platform | None) -> tuple[bool, str]:
    """影刀通道是否可用：平台级配置优先，AppKey/Secret 缺失时回落到全局集成凭据。"""
    from . import integrations

    global_config = integrations.yingdao_config(db)
    return yingdao_login_source.yingdao_ready(platform.yingdao_api if platform else None, global_config)


def channel_chain(db: Session, platform: Platform | None, credential: Credential) -> list[str]:
    """该账号可用的登录通道顺序（平台配置 + 账号级禁用 + 影刀配置可用性）。"""
    configured = [item for item in ((platform.login_channels if platform else None) or DEFAULT_CHAIN)
                  if item in DEFAULT_CHAIN]
    if not configured:
        configured = list(DEFAULT_CHAIN)
    disabled = set(credential.disabled_channels or [])
    chain = [item for item in configured if item not in disabled]
    if CHANNEL_YINGDAO in chain and not yingdao_ready_for(db, platform)[0]:
        chain = [item for item in chain if item != CHANNEL_YINGDAO]
    # 自动登录依赖平台配置的「登录步骤」：没配就视为该通道当前不可用（直接往后走影刀 / 人工，而不是报错）
    if CHANNEL_AUTO in chain and (platform is None or not platform.login_steps):
        chain = [item for item in chain if item != CHANNEL_AUTO]
    if not chain and CHANNEL_MANUAL not in disabled:
        # 平台把通道全关掉时保留人工兜底；人工也被账号禁用才算真的没有可用通道
        chain = [CHANNEL_MANUAL]
    return chain


def cookie_from_sink(db: Session, credential: Credential) -> bool:
    """平台配了「Cookie 来源 = Cookie 存储表」时，表里有 Cookie 就算就绪。

    这类平台（如广告平台B：主账号登录后切换广告主，子店铺共用同一份登录态）由运维直接
    维护存储表，账号自己那份 Cookie 可能是旧的，不能拿来判断能不能跑。
    """
    platform = platform_of(db, credential)
    if platform is None or str(platform.cookie_source or "local") != "cookie_store":
        return False
    try:
        config = integrations.get(db, integrations.KEY_COOKIE)
        raw = cookie_sink.read_platform_cookie(db, config, platform.name or credential.platform or "")
    except Exception as exc:  # noqa: BLE001
        print(f"[cookie] 读取 Cookie 存储表失败（{credential.name}）：{exc}")
        return False
    return bool(cookie_sink.cookie_pairs(raw))


def cookie_ready(credential: Credential, now: datetime | None = None,
                 db: Session | None = None) -> tuple[bool, str]:
    """判断数据库里的 Cookie 现在能不能直接用（取数流程的第一步）。"""
    moment = now or _now()
    if db is not None and cookie_from_sink(db, credential):
        return True, "使用 Cookie 存储表里的最新 Cookie"
    if not credential.cookie_enc:
        return False, "账号还没有 Cookie"
    if credential.login_status == "manual":
        return False, "正在等待人工登录"
    if credential.login_status == "logging":
        return False, "正在登录中"
    if credential.login_status != "valid":
        status = LOGIN_STATUS_TEXT.get(credential.login_status or "unknown", credential.login_status or "未知")
        return False, f"登录态为「{status}」"
    if credential.cookie_expire_at and credential.cookie_expire_at <= moment:
        return False, f"Cookie 已于 {credential.cookie_expire_at.strftime('%Y-%m-%d %H:%M')} 过期"
    return True, "Cookie 可用"


def chain_of_run(run: Run) -> tuple[list[str], str, int]:
    """读取任务上的链路信息：通道顺序、当前通道、当前下标。"""
    params = run.params or {}
    state = params.get("_login_chain") or {}
    channels = [item for item in (state.get("channels") or []) if item in DEFAULT_CHAIN]
    current = params.get("_login_channel") or CHANNEL_AUTO
    index = int(state.get("index") or 0)
    if channels and current in channels:
        index = channels.index(current)
    elif not channels:
        channels = [current]
        index = 0
    return channels, current, index


def chain_summary(run: Run) -> str:
    channels, current, index = chain_of_run(run)
    return " → ".join(
        ("【%s】" % CHANNEL_TEXT.get(item, item)) if item == current else CHANNEL_TEXT.get(item, item)
        for item in channels
    )


# --------------------------------------------------------------------------- #
# 创建任务
# --------------------------------------------------------------------------- #
def create_login_run(
    db: Session,
    credential: Credential,
    *,
    headless: bool | None = None,
    channel: str | None = None,
    chain_state: dict | None = None,
    triggered_by: str = "manual",
    trigger_type: str = "manual",
    batch_id: str = "",
    allow_duplicate: bool = False,
) -> Run:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：登录编排")


def create_check_run(
    db: Session,
    credential: Credential,
    *,
    triggered_by: str = "manual",
    trigger_type: str = "manual",
    batch_id: str = "",
    allow_duplicate: bool = False,
) -> Run:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：登录态检测")


def batch_runs(db: Session, credentials: list[Credential], mode: str, *, headless: bool | None = None,
               triggered_by: str = "manual") -> dict:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：批量登录/检测")


# --------------------------------------------------------------------------- #
# 结果回写
# --------------------------------------------------------------------------- #
def _save_sub_accounts(db: Session, parent: Credential, sub_accounts, now: datetime) -> list:
    # 示例版：核心实现已移除
    return []


def _parse_cookie_string(text) -> list[dict]:
    """把 Cookie 字符串（a=1; b=2）解析成 Cookie 列表。"""
    cookies = []
    for piece in str(text or "").split(";"):
        piece = piece.strip()
        if not piece or "=" not in piece:
            continue
        name, _, value = piece.partition("=")
        name = name.strip()
        if name:
            cookies.append({"name": name, "value": value.strip(), "domain": "", "path": "/"})
    return cookies


def _import_subs_from_sink(db: Session, credential: Credential) -> list:
    # 示例版：核心实现已移除
    return []


def _merge_keep_old(old: list[dict], new: list[dict]) -> tuple[list[dict], int]:
    """本次登录 Cookie + 账号里原有的：同名以新值为准，旧里独有的键保留。

    这样手工补进账号的门户 Cookie（WDK_*）不会被每次登录冲掉；
    想更新它们，直接再手工保存一次即可（同名覆盖）。
    """
    merged = [dict(item) for item in (new or [])]
    names = {str(item.get("name") or "") for item in merged}
    kept = 0
    for item in (old or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if not name or name in names:
            continue
        merged.append(dict(item))
        names.add(name)
        kept += 1
    return merged, kept


def _with_portal_cookies(cookies: list[dict]) -> tuple[list[dict], int]:
    # 示例版：核心实现已移除
    return (cookies, 0)


def apply_result(db: Session, run: Run) -> None:
    # 示例版：核心实现已移除
    return None


def _advance_channel(
    db: Session, credential: Credential, platform: Platform | None, run: Run
) -> Run | None:
    # 示例版：核心实现已移除
    return None


def ensure_cookie(
    db: Session,
    credential: Credential,
    *,
    reason: str = "",
    script_id: int | None = None,
    pipeline_id: int | None = None,
    notify: bool = True,
    automatic: bool = True,
) -> dict:
    # 示例版：核心实现已移除
    return {"ok": False, "message": "示例版未实现：Cookie 自动获取", "waiting": False}


def apply_minutes_guard(credential: Credential, minutes: int = 10) -> bool:
    """自动重登限流：避免短时间反复登录以致触发风控。"""
    last = credential.last_login_at
    if last is None:
        return True
    return (_now() - last) >= timedelta(minutes=minutes)


# --------------------------------------------------------------------------- #
# 定时巡检
# --------------------------------------------------------------------------- #
def scan_auto_tasks(db: Session, limit: int = 20) -> dict:
    # 示例版：核心实现已移除
    return {"checked": 0, "relogin": 0, "note": "示例版未实现"}


# --------------------------------------------------------------------------- #
def account_overview(db: Session) -> dict:
    base = db.query(Credential).filter(Credential.is_sub.isnot(True))
    total = base.count()
    valid = base.filter(Credential.login_status == "valid").count()
    invalid = base.filter(Credential.login_status == "invalid").count()
    partial = base.filter(Credential.login_status == "partial").count()
    manual = base.filter(Credential.login_status == "manual").count()
    logining = base.filter(Credential.login_status == "logging").count()
    unknown = total - valid - invalid - partial - manual - logining
    expiring = 0
    soon = _now() + timedelta(hours=24)
    for credential in base.filter(Credential.cookie_expire_at.isnot(None)).all():
        if credential.cookie_expire_at and credential.cookie_expire_at <= soon:
            expiring += 1
    return {
        "total": total,
        "valid": valid,
        "invalid": invalid,
        "partial": partial,
        "unknown": max(0, unknown),
        "expiring_soon": expiring,
        "logining": logining,
        "manual": manual,
        "fallback_enabled": runtime_config.get_bool(db, "login_fallback_manual", settings.login_fallback_manual),
    }


def cookie_summary(credential: Credential) -> dict:
    cookies = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
    names = [c.get("name") for c in cookies][:20]
    domains = sorted({(c.get("domain") or "").lstrip(".") for c in cookies})
    expire = min(
        [c["expires"] for c in cookies if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0],
        default=0,
    )
    return {
        "count": len(cookies),
        "names": names,
        "domains": domains,
        "cookie_string": "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies),
        "expire_at": datetime.fromtimestamp(expire).strftime("%Y-%m-%d %H:%M:%S") if expire else "",
        "updated_at": credential.cookie_updated_at.strftime("%Y-%m-%d %H:%M:%S") if credential.cookie_updated_at else "",
    }


def apply_runtime_account(db: Session, credential: Credential) -> dict:
    """供执行器注入：账号密码 + Cookie（运行期使用，不落库）。"""
    data = script_manager.credential_payload(credential)
    cookies = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
    data["cookies"] = cookies
    data["cookie_count"] = len(cookies)
    data["cookie_string"] = "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies)
    data["login_status"] = credential.login_status or "unknown"
    data["cookie_updated_at"] = (
        credential.cookie_updated_at.strftime("%Y-%m-%d %H:%M:%S") if credential.cookie_updated_at else ""
    )
    data["password"] = decrypt_text(credential.password_enc)
    return data


def account_for_run(db: Session, credential_id: int) -> Credential | None:
    return db.get(Credential, credential_id)


def script_of(db: Session, key: str) -> Script | None:
    return builtin_scripts.builtin_script(db, key)


# --------------------------------------------------------------------------- #
# 取数任务登录态过期：分级处理（Cookie 自动重登 + 重试 / WDK 只提示人工）
# --------------------------------------------------------------------------- #
def _attach_auth_note(db: Session, run: Run, message: str) -> None:
    # 示例版：核心实现已移除
    return None


def _cookie_fingerprint(credential: Credential) -> str:
    """当前账号 Cookie 的指纹：用来判断这次「登录」有没有真的换掉登录态。"""
    try:
        cookies = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
        text = "; ".join(f"{c.get('name')}={c.get('value')}" for c in (cookies or []))
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return ""


def _credential_by_cookie_ref(
    db: Session, platform_name: str, shop_name: str, sub_shop_name: str
) -> Credential | None:
    """按「平台 / 店铺 / 子店铺」三段反查平台账号。

    管道可以直接引用 Cookie 存储表的一行（``cookie_store|平台|店铺|子店铺``），
    这种引用没有账号 id，名称也是拼出来的标签，只能靠这三段对上 Credential。
    """
    plat = str(platform_name or "").strip()
    shop = str(shop_name or "").strip()
    sub = str(sub_shop_name or "").strip()
    credentials = db.query(Credential).filter(Credential.enabled.is_(True)).all()

    def same_platform(item: Credential) -> bool:
        return not plat or str(item.platform or "").strip() == plat

    if sub:
        for item in credentials:
            if not item.is_sub or not same_platform(item):
                continue
            if str(item.name or "").split("-")[-1].strip() != sub:
                continue
            parent = db.get(Credential, item.parent_id) if item.parent_id else None
            if shop and parent is not None and str(parent.name or "").strip() != shop:
                continue
            return parent or item
    if shop:
        for item in credentials:
            if not item.is_sub and same_platform(item) and str(item.name or "").strip() == shop:
                return item
    return None


def _credential_for_auth(db: Session, auth: dict) -> Credential | None:
    """定位要登录的账号：仓库子账号沿用父账号登录，真正要登的是主账号。"""
    auth = auth or {}
    credential = None
    raw_id = auth.get("account_id")
    try:
        if raw_id:
            credential = db.get(Credential, int(raw_id))
    except (TypeError, ValueError):
        credential = None
    if credential is None:
        name = str(auth.get("account") or "").strip()
        if name:
            credential = db.query(Credential).filter(Credential.name == name).first()
    if credential is None:
        credential = _credential_by_cookie_ref(
            db, auth.get("platform_name"), auth.get("shop_name"), auth.get("sub_shop_name"))
    if credential is None:
        return None
    if credential.is_sub and credential.parent_id:
        parent = db.get(Credential, credential.parent_id)
        if parent is not None:
            return parent
    return credential


def _preferred_login_channel(db: Session, credential: Credential) -> str | None:
    """登录态过期时的首选通道：优先用平台配好的影刀「调度任务」（它能真正完成登录），
    影刀不可用时返回 None，交给默认链路（自动 → 人工）。

    无头「自动登录」对部分站点只是打开首页（登录步骤里没有填账号密码），抓到几个
    匿名 Cookie 就判成功，属于假登录 —— 这种站点必须走影刀或人工。
    """
    platform = platform_of(db, credential)
    if platform is None:
        return None
    if CHANNEL_YINGDAO in set(credential.disabled_channels or []):
        return None
    ready, _reason = yingdao_ready_for(db, platform)
    return CHANNEL_YINGDAO if ready else None


def handle_auth_expired(db: Session, run: Run, auth: dict) -> Run | None:
    # 示例版：核心实现已移除
    return None


def _retry_after_login(db: Session, run: Run) -> Run | None:
    # 示例版：核心实现已移除
    return None
