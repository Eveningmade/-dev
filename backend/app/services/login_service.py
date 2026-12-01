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
    platform = platform_of(db, credential)
    if platform is None:
        raise ValueError(f"账号「{credential.name}」还没有关联平台，请先在「平台账号」中设置")
    if not platform.enabled:
        raise ValueError(f"平台「{platform.name}」已停用")
    if not credential.username:
        raise ValueError("账号缺少登录用户名")

    # 通道优先级：显式指定 > 由 headless 推断（False=人工，True=自动）
    if channel not in DEFAULT_CHAIN:
        channel = CHANNEL_MANUAL if headless is False else CHANNEL_AUTO
    available = channel_chain(db, platform, credential)
    if not available:
        raise ValueError(
            f"平台「{platform.name}」没有可用的登录通道："
            "自动登录未配置登录步骤、影刀通道未配置凭据、人工登录又被该账号禁用"
        )
    note = ""
    if channel in set(credential.disabled_channels or []):
        # 请求的通道被该账号禁用（例如只允许走影刀/人工的店铺）：改用该账号可用的第一个通道
        note = f"{CHANNEL_TEXT.get(channel, channel)}被该账号禁用，已改用{CHANNEL_TEXT.get(available[0])}"
        channel = available[0]
    elif channel not in available:
        # 请求的通道当前不可用（例如「自动登录」还没配登录步骤、影刀还没配凭据）：
        # 不报错，按链路顺序用第一个可用通道 —— 没配置的通道就等于这一步失败，继续往后走影刀 / 人工
        note = f"{CHANNEL_TEXT.get(channel, channel)}当前不可用，已跳过并用{CHANNEL_TEXT.get(available[0])}"
        channel = available[0]
    if channel == CHANNEL_YINGDAO:
        ready, reason = yingdao_ready_for(db, platform)
        if not ready:
            raise ValueError(f"平台「{platform.name}」的影刀登录通道不可用：{reason}")
    if channel != CHANNEL_YINGDAO and not platform.login_steps and channel == CHANNEL_AUTO:
        raise ValueError(f"平台「{platform.name}」还没有配置登录步骤，无法执行自动登录")

    script_key = "yingdao_login" if channel == CHANNEL_YINGDAO else "login"
    script = builtin_scripts.builtin_script(db, script_key)
    if script is None:
        raise ValueError("内置登录器缺失，请重启平台服务以重新生成")

    if not allow_duplicate:
        existing = pending_run(db, credential.id)
        if existing:
            raise ValueError(f"该账号已有进行中的登录/检测任务（#{existing.id}），请稍后再试")

    use_headless = credential.login_headless if headless is None else headless
    if channel == CHANNEL_MANUAL:
        use_headless = False
    elif channel == CHANNEL_AUTO:
        use_headless = True
    manual_timeout = platform.manual_timeout or runtime_config.get_int(
        db, "login_manual_timeout", settings.login_manual_timeout, minimum=30
    )

    if channel == CHANNEL_YINGDAO:
        # accessKeySecret 以密文形式随参数下发，执行前由 script_manager 解密注入（不明文落库）
        api = dict(platform.yingdao_api or {})
        params = {
            "platform": platform_payload(platform),
            "api": api,
            "cookie_domains": platform.cookie_domains or [],
            "cookie_names": platform.cookie_names or [],
            "expire_minutes": int(api.get("expire_minutes") or 0),
            "_login_account_id": credential.id,
        }
        if yingdao_login_source.yingdao_mode(api) == yingdao_login_source.MODE_OPENAPI:
            # 开放接口要等流程跑完（轮询），任务超时按「等待上限 + 缓冲」来算
            wait = int(api.get("timeout") or 600)
            timeout_seconds = wait + 180
        else:
            timeout_seconds = int(api.get("timeout") or 120) * (int(api.get("retry") or 1) + 1) + 120
    else:
        warehouses = [w for w in (credential.warehouses or []) if (w.get("name") or "").strip()]
        params = {
            "platform": platform_payload(platform),
            "account_brief": account_brief(credential),
            "headless": bool(use_headless),
            "browser_channel": platform.browser_channel or "auto",
            "manual_timeout": manual_timeout,
            "fallback_manual": bool(use_headless
                                    and CHANNEL_MANUAL in channel_chain(db, platform, credential)
                                    and platform.fallback_manual_login is not False
                                    and credential.fallback_manual_login is not False),
            # 仓库切换（子账号）：登录后依次选仓 / 抓 Cookie / 清 Cookie / 重登
            "warehouses": warehouses,
            "_login_account_id": credential.id,
        }
        # 多仓库要重复登录 N 次，超时按仓库数放大
        timeout_seconds = (manual_timeout + 180) * max(1, len(warehouses))

    chain = [item for item in ((chain_state or {}).get("channels") or []) if item in DEFAULT_CHAIN]
    if not chain:
        chain = channel_chain(db, platform, credential)
    if channel not in chain:
        chain = [channel] + [item for item in chain if item != channel]
    params["_login_channel"] = channel
    params["_login_chain"] = {
        "channels": chain,
        "index": chain.index(channel),
        "origin": (chain_state or {}).get("origin") or "",
        # 通道被跳过 / 改用时的说明（例如「自动登录当前不可用，已跳过并用影刀流程登录」）
        "note": note,
    }

    # 人工登录需要在"有人看着"的机器上弹出浏览器窗口：默认限定在平台所在机器执行
    required_tags: list[str] = []
    if channel == CHANNEL_MANUAL and (platform.manual_node or "local") == "local":
        local = runner.local_worker(db)
        if local is not None and local.enabled and "browser" in (local.tags or []):
            required_tags = ["local"]

    name_prefix = {"yingdao": "影刀登录", "manual": "人工登录"}.get(channel, "登录")
    run = Run(
        batch_id=batch_id,
        kind="login",
        script_id=script.id,
        script_code=script.code,
        script_name=f"{name_prefix}：{credential.name}（{platform.name}）",
        script_type="python",
        script_version=script.version,
        platform_id=platform.id,
        platform_name=platform.name,
        credential_id=credential.id,
        credential_name=credential.name,
        status="queued",
        trigger_type=trigger_type,
        triggered_by=triggered_by,
        params=params,
        priority=5 if channel == CHANNEL_MANUAL else (3 if channel == CHANNEL_YINGDAO else 1),
        required_tags=required_tags,
        timeout_seconds=timeout_seconds,
        queued_at=_now(),
    )
    db.add(run)
    credential.login_status = "manual" if channel == CHANNEL_MANUAL else "logging"
    db.commit()
    db.refresh(run)
    # 立即唤醒本机执行节点：自动降级 / Cookie 失效自动获取的链路不必等待下一次轮询
    try:
        runner.local_executor.notify_new_task()
    except Exception:
        pass
    return run


def create_check_run(
    db: Session,
    credential: Credential,
    *,
    triggered_by: str = "manual",
    trigger_type: str = "manual",
    batch_id: str = "",
    allow_duplicate: bool = False,
) -> Run:
    platform = platform_of(db, credential)
    if platform is None:
        raise ValueError(f"账号「{credential.name}」还没有关联平台")
    if not credential.cookie_enc:
        raise ValueError("该账号还没有保存 Cookie，请先执行登录")
    script = builtin_scripts.builtin_script(db, "check")
    if script is None:
        raise ValueError("内置检测器缺失，请重启平台服务以重新生成")
    if not allow_duplicate:
        existing = pending_run(db, credential.id)
        if existing:
            raise ValueError(f"该账号已有进行中的登录/检测任务（#{existing.id}）")

    params = {
        "platform": platform_payload(platform),
        "account_brief": account_brief(credential),
        "check_config": platform.check_config or {},
        "_check_account_id": credential.id,
    }
    run = Run(
        batch_id=batch_id,
        kind="check",
        script_id=script.id,
        script_code=script.code,
        script_name=f"登录态检测：{credential.name}",
        script_type="python",
        script_version=script.version,
        platform_id=platform.id,
        platform_name=platform.name,
        credential_id=credential.id,
        credential_name=credential.name,
        status="queued",
        trigger_type=trigger_type,
        triggered_by=triggered_by,
        params=params,
        priority=0,
        timeout_seconds=300,
        queued_at=_now(),
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def batch_runs(db: Session, credentials: list[Credential], mode: str, *, headless: bool | None = None,
               triggered_by: str = "manual") -> dict:
    """批量登录 / 批量检测，返回成功创建与失败原因。"""
    batch_id = uuid.uuid4().hex
    created, failed = [], []
    for credential in credentials:
        try:
            if mode == "login":
                run = create_login_run(db, credential, headless=headless, triggered_by=triggered_by,
                                       trigger_type="manual", batch_id=batch_id)
            else:
                run = create_check_run(db, credential, triggered_by=triggered_by,
                                       trigger_type="manual", batch_id=batch_id)
            created.append(run.to_dict(with_result=False))
        except ValueError as exc:
            failed.append({"account": credential.name, "reason": str(exc)})
    return {"batch_id": batch_id, "created": created, "failed": failed}


# --------------------------------------------------------------------------- #
# 结果回写
# --------------------------------------------------------------------------- #
def _save_sub_accounts(db: Session, parent: Credential, sub_accounts, now: datetime) -> list:
    """把各仓库抓到的 Cookie 分别保存为子账号（is_sub=True，挂在父账号下）。

    子账号名全局唯一，用「父账号名-仓库名」命名；重复执行登录时按此名更新，实现幂等。
    """
    saved = []
    for sub in sub_accounts or []:
        name = (sub.get("name") or "").strip()
        cookies = sub.get("cookies") or []
        if not name:
            continue
        sub_name = "%s-%s" % (parent.name, name)
        cred = (
            db.query(Credential)
            .filter(Credential.parent_id == parent.id, Credential.name == sub_name)
            .first()
        )
        if cred is None:
            cred = Credential(
                name=sub_name,
                platform_id=parent.platform_id,
                platform=parent.platform,
                shop_name=parent.shop_name,
                parent_id=parent.id,
                is_sub=True,
                enabled=True,
            )
            db.add(cred)
        # shop_name 保留父账号的店铺名（供 {{shop_name}} 使用），仓库名单独存到 extra.warehouse
        cred.shop_name = parent.shop_name
        # 扩展字段只更新仓库相关键，其它手工维护的键（如 supplier_no）保留下来
        extra = decrypt_json(cred.extra_enc) if cred.extra_enc else {}
        if not isinstance(extra, dict):
            extra = {}
        extra["warehouse"] = name
        extra["warehouse_code"] = (sub.get("code") or "").strip() or str(extra.get("warehouse_code") or "")
        cred.extra_enc = encrypt_json(extra)
        cred.enabled = True
        if cookies:
            # 手工补进子账号的 Cookie（如门户 WDK_*）保留：同名以本次登录为准，旧里独有的键保留
            old = decrypt_json(cred.cookie_enc) if cred.cookie_enc else []
            merged, kept = _merge_keep_old(old if isinstance(old, list) else [], cookies)
            cred.cookie_enc = encrypt_json(merged)
            cred.cookie_count = len(merged)
            cred.cookie_updated_at = now
            cred.cookie_expire_at = parse_dt(sub.get("expire_at"))
            cred.login_status = "valid"
            msg = "登录成功，获取 %d 个 Cookie" % len(cookies)
            if kept:
                msg += "；保留 %d 个旧 Cookie" % kept
        else:
            cred.login_status = "invalid"
            msg = "未获取到 Cookie"
        cred.last_login_at = now
        cred.last_login_ok = bool(cookies)
        cred.last_login_msg = msg
        cred.last_check_at = now
        cred.last_check_ok = bool(cookies)
        cred.last_check_msg = msg
        saved.append({"name": sub_name, "shop_name": name, "cookie_count": len(cookies)})
    if saved:
        db.commit()
    return saved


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
    """把存储表里该账号的仓库行（sub_shop_name）补全为平台子账号。

    影刀登录流程会自己把三个仓库的 Cookie 写进存储表；这里读回来落成独立子账号，
    这样不论 Cookie 是无头浏览器抓的还是影刀流程抓的，账号下都会有三个可独立运行的账号。
    """
    from . import cookie_sink, integrations

    try:
        cfg = integrations.get(db, integrations.KEY_COOKIE)
        rows = cookie_sink.read_sub_rows(db, cfg, credential, platform_of(db, credential))
    except Exception as exc:  # 读取失败不影响登录本身
        print(f"[login] 读取仓库行失败：{exc}")
        return []
    payloads = []
    for row in rows:
        cookies = _parse_cookie_string(row.get("cookie"))
        if cookies:
            payloads.append({"name": row["sub_shop_name"], "code": "", "cookies": cookies, "expire_at": ""})
    if not payloads:
        return []
    return _save_sub_accounts(db, credential, payloads, _now())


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
    """补齐门户（营销平台）域 Cookie：WDK_SECRET / WDK_UA / WDKSESSID 等。

    这些 Cookie 挂在 .hemaos.com 上、且是 HttpOnly/分区 Cookie，影刀按页面 URL 取不到，
    但本机浏览器里是有的（见 portal_cookies 模块）。取不到就原样返回，绝不影响登录结果。
    """
    try:
        from . import portal_cookies

        merged, changed = portal_cookies.merge_into(cookies)
        if changed:
            print(f"[login] 已补齐 {changed} 个门户 Cookie（WDK_*）")
        return merged, changed
    except Exception as exc:  # noqa: BLE001
        print(f"[login] 补齐门户 Cookie 失败（忽略）：{exc}")
        return cookies, 0


def apply_result(db: Session, run: Run) -> None:
    """任务结束后把 Cookie / 登录态写回账号（由 runner.finish_run 调用）。"""
    if run.kind not in LOGIN_KINDS or not run.credential_id:
        return
    credential = db.get(Credential, run.credential_id)
    if credential is None:
        return
    result = run.result or {}
    platform = platform_of(db, credential)
    now = _now()

    if run.kind == "login":
        credential.last_login_at = now
        credential.last_login_ok = run.status == "success" and bool(result.get("ok"))
        cookies = result.get("cookies") or []
        if run.status == "success" and result.get("ok") and cookies:
            # 门户（hemaos）登录态补齐：影刀按页面 URL 取 Cookie 拿不到 WDK_*（HttpOnly/分区），
            # 这里从本机浏览器再补一次，补到就一起入库，后续接口任务直接复用，不用重新登录。
            cookies, portal_added = _with_portal_cookies(cookies)
            # 手工补进账号的 Cookie（如门户 WDK_*）不能被这次登录结果冲掉：
            # 同名以本次登录为准，本次没抓到的旧键保留。
            kept = 0
            try:
                old = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
                if isinstance(old, list) and old:
                    cookies, kept = _merge_keep_old(old, cookies)
            except Exception as exc:  # noqa: BLE001
                print(f"[login] 合并旧 Cookie 失败（按本次登录写入）：{exc}")
            credential.cookie_enc = encrypt_json(cookies)
            credential.cookie_count = len(cookies)
            credential.cookie_updated_at = now
            credential.cookie_expire_at = parse_dt(result.get("expire_at"))
            credential.login_status = "valid"
            mode_text = "人工登录成功" if result.get("manual") else "登录成功"
            credential.last_login_msg = (
                f"{mode_text}，获取 {len(cookies)} 个 Cookie（浏览器：{result.get('channel') or '-'}）"
                + (f"；补齐 {portal_added} 个门户 Cookie" if portal_added else "")
                + (f"；保留 {kept} 个旧 Cookie" if kept else "")
            )
            credential.last_check_at = now
            credential.last_check_ok = True
            credential.last_check_msg = "登录成功"
            # 完整性校验：登录成功但一个会话类 Cookie 都没有，说明可能只抓到了跟踪类 Cookie（残缺会话）
            session_info = cookie_session_info(cookies)
            if session_info["total"] and not session_info["session_present"]:
                credential.login_status = "partial"
                credential.last_check_ok = False
                warn = ("本次登录只抓到跟踪类 Cookie，缺会话类 Cookie（如 session/token/login），"
                        "登录态不完整，将按「登录态不完整」处理并自动重新登录")
                credential.last_login_msg = f"{credential.last_login_msg}；{warn}"
                credential.last_check_msg = warn
            db.commit()
            # 多仓库：把各仓库 Cookie 分别保存为子账号（父账号保留基础 Cookie）
            subs_saved = _save_sub_accounts(db, credential, result.get("sub_accounts"), now)
            # 影刀流程自己写进存储表的仓库行，同样补全为平台子账号
            imported = _import_subs_from_sink(db, credential)
            subs_total = len(subs_saved) + len(imported)
            if subs_total:
                credential.last_login_msg = (
                    "%s；已保存 %d 个仓库子账号（%s）"
                    % (credential.last_login_msg, subs_total,
                       "、".join(s["shop_name"] for s in (subs_saved + imported)))
                )[:500]
                db.commit()
            # Cookie 落库（可选，系统设置 → 集成凭据里配置）：有子账号时按仓库逐行写入
            if credential.login_status == "valid":
                cookie_sink.sync(db, integrations.get(db, integrations.KEY_COOKIE),
                                 credential, platform, cookies, result.get("cookie_string") or "")
                # 这次登录如果是「取数任务登录态过期」触发的，登录成功后把原管道重跑一遍
                _retry_after_login(db, run)
        else:
            channel = (run.params or {}).get("_login_channel") or CHANNEL_AUTO
            credential.login_status = "invalid"
            credential.last_login_msg = (result.get("error") or run.error or "登录失败")[:500]
            # 逐级降级：自动登录 → 影刀流程 → 人工登录（弹出浏览器窗口）
            next_run = _advance_channel(db, credential, platform, run)
            if next_run is not None:
                next_channel = (next_run.params or {}).get("_login_channel") or CHANNEL_AUTO
                credential.login_status = "manual" if next_channel == CHANNEL_MANUAL else "logging"
                hint = {
                    CHANNEL_YINGDAO: f"已自动改走影刀流程登录 #{next_run.id}",
                    CHANNEL_MANUAL: f"已自动转人工登录 #{next_run.id}，"
                                    f"请在平台所在机器上弹出的浏览器窗口完成登录（滑块/验证码/扫码）",
                }.get(next_channel, f"已自动重试登录 #{next_run.id}")
                credential.last_login_msg = (
                    f"{CHANNEL_TEXT.get(channel, channel)}失败，{hint}；登录成功后平台会自动抓取并保存 Cookie"
                )[:500]
            else:
                credential.last_login_msg = (
                    f"{CHANNEL_TEXT.get(channel, channel)}失败，且没有更多可用通道："
                    f"{(credential.last_login_msg or '')[:200]}"
                )[:500]
        db.commit()
        return

    valid = bool(result.get("valid")) and run.status == "success"
    credential.last_check_at = now
    credential.last_check_ok = valid
    credential.last_check_msg = (result.get("reason") or run.error or "")[:500]
    credential.login_status = "valid" if valid else "invalid"
    if result.get("expire_at"):
        credential.cookie_expire_at = parse_dt(result.get("expire_at"))
    db.commit()

    # 检测失效 -> 自动重新登录（带 10 分钟限流，避免反复登录触发风控）
    if not valid and credential.enabled and credential.auto_relogin is not False:
        if platform is not None and platform.auto_relogin and platform.login_steps and apply_minutes_guard(credential):
            try:
                auto_run = create_login_run(
                    db, credential,
                    triggered_by="登录态失效自动重登" if run.trigger_type != "auto" else "系统自动检测",
                    trigger_type="auto",
                )
                if run.error is not None or True:
                    credential.last_check_msg = (credential.last_check_msg or "") + f"；已自动发起重新登录 #{auto_run.id}"
                db.commit()
            except ValueError:
                pass


def _advance_channel(
    db: Session, credential: Credential, platform: Platform | None, run: Run
) -> Run | None:
    """当前登录通道失败后，按「自动 → 影刀 → 人工」顺序降级到下一个通道。

    防死循环：每次只降一级；同一轮链路里某通道 10 分钟内已尝试过就不再重复（换一个
    触发来源时允许重走链路）；平台/账号关闭「失败转人工」时，最后的人工通道会被跳过。
    账号关闭了「登录失效时自动重新登录」时不做自动降级（例如只放了占位账号的场景）。
    """
    if not runtime_config.get_bool(db, "login_fallback_manual", settings.login_fallback_manual):
        return None
    if platform is None or not credential.enabled:
        return None
    if credential.auto_relogin is False:
        return None
    if pending_run(db, credential.id):
        return None

    channels, current, index = chain_of_run(run)
    chain = channels or channel_chain(db, platform, credential)
    position = chain.index(current) + 1 if current in chain else len(chain)
    if position >= len(chain):
        return None
    nxt = chain[position]
    if nxt == CHANNEL_MANUAL and (platform.fallback_manual_login is False
                                  or credential.fallback_manual_login is False):
        return None

    recent = (
        db.query(Run)
        .filter(Run.credential_id == credential.id, Run.kind == "login")
        .order_by(Run.id.desc())
        .limit(10)
        .all()
    )
    origin = ((run.params or {}).get("_login_chain") or {}).get("origin") or f"任务 #{run.id}"
    for item in recent:
        if (item.params or {}).get("_login_channel") != nxt or not item.queued_at:
            continue
        # 只在同一轮链路内去重：同一轮里同一通道不重复尝试；
        # 换了一个触发来源（新的任务 / 新一轮 Cookie 获取）时允许重新走一遍链路。
        item_origin = ((item.params or {}).get("_login_chain") or {}).get("origin") or f"任务 #{item.id}"
        if item_origin != origin:
            continue
        if (_now() - item.queued_at).total_seconds() < 600:
            return None

    try:
        next_run = create_login_run(
            db,
            credential,
            channel=nxt,
            chain_state={"channels": chain, "origin": origin},
            triggered_by=f"「{CHANNEL_TEXT.get(current, current)}」失败自动改走「{CHANNEL_TEXT.get(nxt, nxt)}」",
            trigger_type="auto",
            allow_duplicate=True,
        )
    except ValueError:
        return None
    return next_run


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
    """取数流程的 Cookie 入口：先用数据库里的 Cookie，失效则按链路自动获取。

    automatic=True 表示由平台自动触发（取数任务预检 / 定时巡检）；
    由人工在界面上点击触发时传 False，此时即使账号关闭了「自动重新登录」也会执行。

    返回 {ready|started|waiting|blocked, message, login_run, channel, chain}
    """
    ready, why = cookie_ready(credential, db=db)
    if ready:
        return {"ready": True, "message": why}

    platform = platform_of(db, credential)
    if platform is None or not credential.enabled:
        return {"ready": False, "blocked": True,
                "message": "账号未关联平台或已停用，无法自动获取 Cookie"}
    if automatic and credential.auto_relogin is False:
        return {"ready": False, "blocked": True,
                "message": f"{why}；该账号已关闭「登录失效时自动重新登录」，"
                           "请在「平台账号」中手动登录或使用「按链路获取 Cookie」"}

    chain = channel_chain(db, platform, credential)
    if not chain:
        return {"ready": False, "blocked": True,
                "message": f"{why}；该账号禁用了全部登录通道，请先在「平台账号」中放开至少一个通道"}
    pending = pending_run(db, credential.id)
    if pending is not None:
        channel = (pending.params or {}).get("_login_channel") or CHANNEL_AUTO
        return {"ready": False, "waiting": True, "login_run": pending.id, "channel": channel, "chain": chain,
                "message": f"{why}；已有登录任务 #{pending.id}（{CHANNEL_TEXT.get(channel, channel)}）在进行中"}

    try:
        run = create_login_run(
            db, credential,
            channel=chain[0],
            chain_state={"channels": chain, "origin": reason or "Cookie 失效自动获取"},
            triggered_by=reason or "Cookie 失效自动获取",
            trigger_type="auto",
            allow_duplicate=True,
        )
    except ValueError as exc:
        return {"ready": False, "blocked": True, "message": str(exc)}

    if notify:
        try:
            from . import notifiers

            notifiers.notify_text(
                db,
                title=f"【Cookie 已失效】{credential.name}",
                markdown=(
                    f"> 账号：**{credential.name}**"
                    + (f"（{credential.shop_name}）" if credential.shop_name else "")
                    + f"\n> 原因：{why}"
                    + (f"\n> 触发场景：{reason}" if reason else "")
                    + f"\n> 处理：已自动按「{' → '.join(CHANNEL_TEXT.get(c, c) for c in chain)}」获取 Cookie"
                    + f"\n> 登录任务：#{run.id}"
                ),
                script_id=script_id,
                pipeline_id=pipeline_id,
            )
        except Exception:
            pass
    return {"ready": False, "started": True, "login_run": run.id, "channel": chain[0], "chain": chain,
            "message": f"{why}；已自动发起「{CHANNEL_TEXT.get(chain[0], chain[0])}」获取 Cookie"}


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
    """周期巡检：按平台配置自动检测登录态，必要时自动重新登录。"""
    now = _now()
    checked, relogin = 0, 0
    credentials = (
        db.query(Credential)
        .filter(Credential.enabled.is_(True))
        .order_by(Credential.last_check_at.asc().nullsfirst())
        .limit(200)
        .all()
    )
    for credential in credentials:
        if checked + relogin >= limit:
            break
        platform = platform_of(db, credential)
        if platform is None or not platform.enabled:
            continue
        if pending_run(db, credential.id):
            continue

        # 1) 到期检测
        if platform.auto_check_interval and platform.auto_check_interval > 0:
            due = credential.last_check_at is None or (
                now - credential.last_check_at >= timedelta(minutes=int(platform.auto_check_interval))
            )
            if due and credential.cookie_enc:
                try:
                    create_check_run(db, credential, triggered_by="系统自动检测", trigger_type="auto")
                    checked += 1
                    continue
                except ValueError:
                    continue

        # 2) 无 Cookie / 已失效 / 登录态不完整 -> 自动登录
        need_login = (not credential.cookie_enc) or credential.login_status in ("invalid", "unknown", "partial")
        if need_login and credential.auto_relogin is not False and platform.auto_relogin and platform.login_steps:
            if apply_minutes_guard(credential):
                try:
                    create_login_run(db, credential, triggered_by="系统自动登录", trigger_type="auto")
                    relogin += 1
                except ValueError:
                    continue
    return {"checked": checked, "relogin": relogin}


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
    """把处理结论写进任务错误信息，界面上直接能看到下一步该做什么。"""
    text = f"[登录态] {message}"
    run.error = ((run.error or "") + ("\n" if run.error else "") + text)[:8000]
    db.commit()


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
    """管道报「登录态过期」时按 scope 分别处理。

    * ``scope=cookie``：账号 Cookie（如电商平台A的 SCMSESSID）过期 —— 自动发起该账号的登录任务，
      登录成功后由 ``_retry_after_login`` 重跑原管道；
    * ``scope=wd``：门户 WDK（WDK_SECRET / WDK_UA / WDKSESSID）过期 —— 只能在门户人工重新登录，
      这里只补一句提示，不做任何自动动作。
    """
    scope = str((auth or {}).get("scope") or "cookie")
    host = str((auth or {}).get("host") or "")
    if scope != "cookie":
        _attach_auth_note(
            db, run,
            f"门户 WDK 登录态过期（{host or '网关接口'}）：需人工重新登录门户后更新 "
            "WDK_SECRET / WDK_UA / WDKSESSID，平台不自动重登",
        )
        return None

    credential = _credential_for_auth(db, auth)
    if credential is None:
        _attach_auth_note(db, run, "未找到对应的平台账号，无法自动重新登录")
        return None
    if credential.enabled is False or credential.auto_relogin is False:
        _attach_auth_note(
            db, run,
            f"账号「{credential.name}」已关闭「登录失效时自动重新登录」，请手动登录后再跑",
        )
        return None
    if pending_run(db, credential.id):
        _attach_auth_note(
            db, run,
            f"账号「{credential.name}」已有进行中的登录任务，等它完成后再手动重跑",
        )
        return None
    if not apply_minutes_guard(credential):
        _attach_auth_note(
            db, run,
            f"账号「{credential.name}」10 分钟内已自动登录过，本次不再重复登录（避免触发风控）",
        )
        return None
    try:
        login_run = create_login_run(
            db, credential,
            channel=_preferred_login_channel(db, credential),
            triggered_by=f"取数任务 #{run.id} 登录态过期自动重登",
            trigger_type="auto",
        )
    except ValueError as exc:
        _attach_auth_note(db, run, f"自动登录未发起：{exc}")
        return None

    params = dict(login_run.params or {})
    params["_retry_run_id"] = run.id
    # 记下登录前的 Cookie 指纹：登录完还一样，说明根本没登进去，别再白跑一遍
    params["_retry_cookie_fp"] = _cookie_fingerprint(credential)
    login_run.params = params
    db.commit()
    _attach_auth_note(
        db, run,
        f"已自动发起账号「{credential.name}」的重新登录 #{login_run.id}，登录成功后会自动重跑本管道",
    )
    return login_run


def _retry_after_login(db: Session, run: Run) -> Run | None:
    """登录成功回调：把当初因登录态过期失败的取数任务重跑一次（沿用同一账号与参数）。"""
    origin_id = (run.params or {}).get("_retry_run_id")
    if not origin_id:
        return None
    try:
        origin = db.get(Run, int(origin_id))
    except (TypeError, ValueError):
        return None
    if origin is None or origin.status != "failed" or not origin.pipeline_id:
        return None
    origin_cfg = (origin.params or {}).get("_pipeline") or {}
    retried = int(origin_cfg.get("_auth_retry") or 0)
    if retried >= 1:
        _attach_auth_note(db, origin, "已因登录态过期重试过一次，本次登录成功后不再自动重试")
        return None
    pipeline = db.get(Pipeline, origin.pipeline_id)
    if pipeline is None:
        return None

    # 登录「成功」但 Cookie 一个都没变：多半是登录步骤只打开了首页（无头状态下等于匿名访问），
    # 这种假登录重试多少次都一样，直接停下并说明原因。
    before_fp = (run.params or {}).get("_retry_cookie_fp")
    credential = db.get(Credential, run.credential_id) if run.credential_id else None
    if before_fp and credential is not None and _cookie_fingerprint(credential) == before_fp:
        _attach_auth_note(
            db, origin,
            f"登录任务 #{run.id} 已完成，但账号「{credential.name}」的 Cookie 没有任何变化，"
            "说明登录流程没真正登录（检查平台登录步骤是否只有「打开首页」，或改用影刀/人工通道），"
            "本次不自动重试",
        )
        return None

    from . import pipeline_service  # 延迟导入：pipeline_service 依赖 runner，避免循环引用

    config: dict = {"_auth_retry": retried + 1}
    request = dict(origin_cfg.get("request") or {})
    if request.get("account"):
        # 只重试原来那个账号，不要把整批账号又跑一遍
        request.pop("accounts", None)
    if request:
        config["request"] = request
    for key in ("_account_index", "_account_total"):
        if key in origin_cfg:
            config[key] = origin_cfg[key]
    try:
        retry_run = pipeline_service.create_run(
            db, pipeline, config=config, trigger_type="auto",
            triggered_by=f"登录态恢复后自动重试（原任务 #{origin.id}）",
        )
    except ValueError as exc:
        _attach_auth_note(db, origin, f"登录已恢复，但自动重试失败：{exc}")
        return None
    _attach_auth_note(db, origin, f"登录已恢复，已自动重试：任务 #{retry_run.id}")
    return retry_run
