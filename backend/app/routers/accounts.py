"""平台账号的登录 / 登录态检测 / Cookie 管理。"""
from __future__ import annotations

import io
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import Credential, Run, User, Worker
from ..services import browser_env, login_service, runner
from ._common import audit, content_disposition

router = APIRouter(prefix="/api/accounts", tags=["平台账号"])


def _get(db: Session, account_id: int) -> Credential:
    credential = db.get(Credential, account_id)
    if not credential:
        raise HTTPException(404, "账号不存在")
    return credential


@router.get("/overview")
def overview(_: User = Depends(current_user), db: Session = Depends(db_session)):
    data = login_service.account_overview(db)
    data["browser"] = browser_env.detect()
    workers = db.query(Worker).filter(Worker.enabled.is_(True)).all()
    names = [w.name for w in workers if "browser" in (w.tags or [])]
    data["browser_node_names"] = names
    data["browser_node_count"] = len(names)
    return data


@router.post("/batch-login")
def batch_login(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ids = payload.get("account_ids") or []
    if not ids:
        raise HTTPException(400, "请选择要登录的账号")
    accounts = db.query(Credential).filter(Credential.id.in_([int(i) for i in ids])).all()
    result = login_service.batch_runs(
        db, accounts, "login",
        headless=payload.get("headless") if payload.get("headless") is not None else None,
        triggered_by=user.username,
    )
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "批量登录账号", f"{len(result['created'])} 个",
          json.dumps(result["failed"], ensure_ascii=False))
    return result


@router.post("/batch-check")
def batch_check(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ids = payload.get("account_ids") or []
    if not ids:
        raise HTTPException(400, "请选择要检测的账号")
    accounts = db.query(Credential).filter(Credential.id.in_([int(i) for i in ids])).all()
    result = login_service.batch_runs(db, accounts, "check", triggered_by=user.username)
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "批量检测登录态", f"{len(result['created'])} 个")
    return result


@router.get("/{account_id}")
def get_account(
    account_id: int,
    reveal: str = "0",
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    credential = _get(db, account_id)
    data = credential.to_dict(reveal=reveal == "1", with_cookie=reveal == "1", with_subs=True)
    platform = login_service.platform_of(db, credential)
    data["platform_name"] = platform.name if platform else ""
    return data


@router.put("/{account_id}/warehouses")
def update_warehouses(
    account_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """配置该账号的仓库切换（子账号）清单：[{name, code, switch:[步骤...]}]。"""
    credential = _get(db, account_id)
    if credential.is_sub:
        raise HTTPException(400, "子账号不能配置仓库切换")
    warehouses = []
    for item in payload.get("warehouses") or []:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        switch = item.get("switch") or []
        warehouses.append({
            "name": name,
            "code": (item.get("code") or "").strip(),
            "switch": [switch] if isinstance(switch, dict) else list(switch or []),
        })
    credential.warehouses = warehouses
    db.commit()
    audit(db, request, user.username, "配置仓库切换", credential.name, f"{len(warehouses)} 个仓库")
    return credential.to_dict(with_subs=True)


@router.post("/{account_id}/subs/{sub_id}/cookie")
def set_sub_cookie(
    account_id: int,
    sub_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """手动保存某个仓库子账号的 Cookie（自动切换不方便时的兜底）。

    payload: {"cookies": [{name,value,domain,...}]} 或 {"cookie_string": "a=1; b=2"}
    默认「补充」：同名 Cookie 覆盖、其余保留（例如只贴网关所需的 WDK_SECRET/WDK_UA/WDKSESSID，
    不会把账号原有的淘宝登录态冲掉）；传 {"replace": true} 才整体替换。
    """
    parent = _get(db, account_id)
    sub = db.get(Credential, sub_id)
    if not sub or sub.parent_id != parent.id:
        raise HTTPException(404, "子账号不存在")
    from ..security import decrypt_json, encrypt_json

    cookies = payload.get("cookies")
    if not cookies:
        raw = (payload.get("cookie_string") or "").strip()
        cookies = []
        for pair in raw.split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            name, _, value = pair.partition("=")
            cookies.append({"name": name.strip(), "value": value.strip(), "domain": "", "path": "/"})
    if not cookies:
        raise HTTPException(400, "请提供 Cookie（cookies 或 cookie_string）")

    replace = str(payload.get("replace") or "").lower() in ("1", "true", "yes")
    if replace:
        final = cookies
        note = "手动保存 %d 个 Cookie（整体替换）" % len(final)
    else:
        existing = decrypt_json(sub.cookie_enc) if sub.cookie_enc else []
        final = [dict(item) for item in (existing if isinstance(existing, list) else []) if item.get("name")]
        index = {item["name"]: item for item in final}
        fresh = 0
        for item in cookies:
            name = item.get("name")
            if not name:
                continue
            if name in index:
                index[name]["value"] = item.get("value")
                for key, value in item.items():
                    if key != "name" and value not in (None, ""):
                        index[name].setdefault(key, value)
            else:
                final.append(item)
                index[name] = item
                fresh += 1
        note = "手动补充 %d 个 Cookie（新增 %d 个，现共 %d 个）" % (len(cookies), fresh, len(final))

    sub.cookie_enc = encrypt_json(final)
    sub.cookie_count = len(final)
    sub.cookie_updated_at = login_service._now()
    sub.login_status = "valid"
    sub.last_login_ok = True
    sub.last_login_msg = note
    sub.last_check_at = login_service._now()
    sub.last_check_ok = True
    db.commit()
    audit(db, request, user.username, "保存子账号 Cookie", f"{parent.name} → {sub.shop_name or sub.name}")
    return sub.to_dict()


@router.delete("/{account_id}/subs/{sub_id}")
def delete_sub(
    account_id: int,
    sub_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    parent = _get(db, account_id)
    sub = db.get(Credential, sub_id)
    if not sub or sub.parent_id != parent.id:
        raise HTTPException(404, "子账号不存在")
    name = sub.shop_name or sub.name
    db.delete(sub)
    db.commit()
    audit(db, request, user.username, "删除仓库子账号", f"{parent.name} → {name}")
    return {"ok": True}


@router.post("/{account_id}/sync-subs")
def sync_subs(
    account_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """从 Cookie 存储表把该账号的仓库行（sub_shop_name）同步为独立子账号。

    影刀登录流程会把三个仓库的 Cookie 直接写进存储表；点这里即可把它们补成平台账号。
    """
    credential = _get(db, account_id)
    if credential.is_sub:
        raise HTTPException(400, "子账号不支持该操作")
    saved = login_service._import_subs_from_sink(db, credential)
    audit(db, request, user.username, "同步仓库子账号", credential.name, f"{len(saved)} 个")
    return credential.to_dict(with_subs=True)


@router.post("/{account_id}/login")
def login_account(
    account_id: int,
    payload: dict | None = None,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """发起登录任务：无头浏览器登录并抓取 Cookie。

    传 headless=false 可在服务器上弹出浏览器窗口，用于人工处理滑块 / 验证码 / 扫码。
    """
    credential = _get(db, account_id)
    payload = payload or {}
    headless = payload.get("headless")
    if headless is None and payload.get("manual"):
        headless = False
    # channel 可显式指定：auto（无头自动）/ yingdao（影刀流程）/ manual（人工）
    channel = payload.get("channel") or None
    try:
        run = login_service.create_login_run(
            db, credential,
            headless=bool(headless) if headless is not None else None,
            channel=channel,
            triggered_by=user.username,
            trigger_type="manual",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    used_channel = (run.params or {}).get("_login_channel") or "auto"
    audit(db, request, user.username, "登录账号", credential.name,
          f"通道：{login_service.CHANNEL_TEXT.get(used_channel, used_channel)}")
    data = run.to_dict()
    data["channel"] = used_channel
    data["chain"] = (run.params or {}).get("_login_chain", {}).get("channels") or []
    data["chain_text"] = login_service.chain_summary(run)
    if run.required_tags and "local" in (run.required_tags or []):
        local = runner.local_worker(db)
        data["target_hint"] = f"浏览器窗口将在「{local.name if local else '平台所在机器'}」上弹出，请到该机器完成登录"
    elif used_channel == "manual":
        data["target_hint"] = "浏览器窗口将在领取该任务的执行节点上弹出"
    else:
        data["target_hint"] = ""
    if used_channel != "manual":
        data["target_hint"] = (
            (data["target_hint"] + "；" if data["target_hint"] else "")
            + f"失败后将依次降级：{' → '.join(login_service.CHANNEL_TEXT.get(c, c) for c in data['chain'])}"
        )
    return data


@router.post("/{account_id}/ensure-cookie")
def ensure_cookie(
    account_id: int,
    payload: dict | None = None,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """按链路获取 Cookie：先看数据库里的 Cookie，失效则自动/影刀/人工逐级获取。"""
    payload = payload or {}
    credential = _get(db, account_id)
    result = login_service.ensure_cookie(
        db,
        credential,
        reason=payload.get("reason") or f"{user.username} 手动获取 Cookie",
        automatic=False,
    )
    if result.get("login_run"):
        runner.local_executor.notify_new_task()
    audit(db, request, user.username, "获取 Cookie", credential.name, result.get("message", "")[:200])
    data = credential.to_dict()
    data["result"] = result
    return data


@router.post("/{account_id}/check")
def check_account(
    account_id: int,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = _get(db, account_id)
    try:
        run = login_service.create_check_run(db, credential, triggered_by=user.username)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "检测登录态", credential.name)
    return run.to_dict()


@router.get("/{account_id}/cookie")
def get_cookie(
    account_id: int,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = _get(db, account_id)
    summary = login_service.cookie_summary(credential)
    summary["account"] = credential.name
    summary["login_status"] = credential.login_status
    return summary


@router.get("/{account_id}/cookie/export")
def export_cookie(
    account_id: int,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = _get(db, account_id)
    from ..security import decrypt_json

    cookies = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
    payload = json.dumps(cookies, ensure_ascii=False, indent=2)
    return StreamingResponse(
        io.BytesIO(payload.encode("utf-8")),
        media_type="application/json",
        headers={"Content-Disposition": content_disposition(f"cookies_{credential.name}.json")},
    )


@router.post("/{account_id}/clear-cookie")
def clear_cookie(
    account_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = _get(db, account_id)
    credential.cookie_enc = ""
    credential.cookie_count = 0
    credential.cookie_updated_at = None
    credential.cookie_expire_at = None
    credential.login_status = "unknown"
    credential.last_check_ok = None
    credential.last_check_msg = ""
    db.commit()
    audit(db, request, user.username, "清空账号 Cookie", credential.name)
    return {"ok": True}


@router.get("/{account_id}/runs")
def account_runs(
    account_id: int,
    limit: int = 20,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _get(db, account_id)
    runs = (
        db.query(Run)
        .filter(Run.credential_id == account_id, Run.kind.in_(("login", "check")))
        .order_by(Run.id.desc())
        .limit(max(1, min(100, limit)))
        .all()
    )
    return [r.to_dict(with_result=False) for r in runs]
