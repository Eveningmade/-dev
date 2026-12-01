# -*- coding: utf-8 -*-
"""全局集成凭据：影刀开放接口、钉钉开放平台（一次配置，平台与脚本共用）。

* 存储：`system_settings` 里的 `integration.<key>`，整段配置用 `encrypt_json` 对称加密；
  密钥类字段（AppSecret / accessKeySecret / 机器人加签密钥）只在执行时解密，
  接口与页面只返回「是否已配置 + 掩码」。
* 用途：
  - 影刀：平台管理里的「影刀流程登录 → 开放接口」可只填任务/应用 uuid，AppKey/Secret 用全局的；
    业务脚本里也能通过 `sp_sdk.yingdao()` 直接调影刀云（启任务 / 查结果 / 拿输出参数）。
  - 钉钉：在线表读写、工作通知、群机器人消息，脚本里通过 `sp_sdk.dingtalk()` 使用。
"""
from __future__ import annotations

import json
import time
from datetime import datetime

import requests
from sqlalchemy.orm import Session

from ..models import SystemSetting
from ..security import decrypt_json, encrypt_json, mask_secret
from . import cookie_sink

PREFIX = "integration."
KEY_YINGDAO = "yingdao"
KEY_DINGTALK = "dingtalk"
KEY_COOKIE = "cookie_sink"  # Cookie 落库（公司数据库存储表）
MASK = "******"
CLEAR = "__clear__"

DEFAULT_YINGDAO_DOMAIN = "https://api.yingdao.com"
DEFAULT_DINGTALK_BASE = "https://api.dingtalk.com"
DEFAULT_DINGTALK_OAPI = "https://oapi.dingtalk.com"

SCHEMA: list[dict] = [
    {
        "key": KEY_YINGDAO,
        "name": "影刀开放接口",
        "desc": "影刀云开放接口（oapi）凭据：平台管理里的影刀登录通道、业务脚本里的影刀调用都复用这一份，"
                "填一次即可，无需每个平台重复填。",
        "fields": [
            {"key": "access_key_id", "label": "accessKeyId", "required": True,
             "placeholder": "xxxxxxxx@platform", "help": "影刀控制台 → 开放接口 里创建"},
            {"key": "access_key_secret", "label": "accessKeySecret", "type": "password", "required": True,
             "help": "加密保存，接口不回显；留空表示不修改"},
            {"key": "domain", "label": "调用域名", "placeholder": DEFAULT_YINGDAO_DOMAIN,
             "help": "专有云填自己的域名，默认 " + DEFAULT_YINGDAO_DOMAIN},
        ],
        "test_label": "测试取 accessToken",
        "test_hint": "只调鉴权接口取一次 accessToken，不会触发任何影刀任务",
    },
    {
        "key": KEY_DINGTALK,
        "name": "钉钉开放平台",
        "desc": "钉钉企业内部应用（CorpId + AppKey/AppSecret）与群机器人：用于在线表（电子表格）读写成、"
                "工作通知与群消息通知 —— 例如取数任务跑完后往群里发汇总。",
        "fields": [
            {"key": "corp_id", "label": "CorpId（企业 ID）", "required": True, "placeholder": "dingxxxxxxxxxxxxxxxx",
             "help": "钉钉开发者后台 → 企业信息 里可查"},
            {"key": "app_key", "label": "AppKey", "required": True, "placeholder": "dingxxxxxxxxxxxxxx"},
            {"key": "app_secret", "label": "AppSecret", "type": "password", "required": True,
             "help": "加密保存，接口不回显；留空表示不修改"},
            {"key": "agent_id", "label": "AgentId（发工作通知用）", "type": "number",
             "help": "应用 → 凭证与基础信息；只发群消息可不填"},
            {"key": "robot_webhook", "label": "群机器人 Webhook / access_token", "type": "password",
             "help": "完整地址 https://oapi.dingtalk.com/robot/send?access_token=xxx，或只填 access_token"},
            {"key": "robot_secret", "label": "群机器人加签密钥 secret", "type": "password",
             "help": "机器人安全设置选「加签」时填；选「自定义关键词」则留空"},
            {"key": "default_user_ids", "label": "默认接收人 userid（逗号分隔）",
             "help": "工作通知默认发给谁；留空则只做群通知"},
            {"key": "base_url", "label": "接口域名（新版 v1.0）", "placeholder": DEFAULT_DINGTALK_BASE,
             "help": "一般不用改（默认 " + DEFAULT_DINGTALK_BASE + "）：在线表、token 走这里"},
            {"key": "oapi_url", "label": "旧版域名（群机器人 / 工作通知）", "placeholder": DEFAULT_DINGTALK_OAPI,
             "help": "一般不用改（默认 " + DEFAULT_DINGTALK_OAPI + "）：群机器人与工作通知走这里"},
        ],
        "test_label": "测试取凭证并发一条测试群消息",
        "test_hint": "取一次企业内部应用 accessToken；若已配群机器人，会向该群发一条「集成凭据测试」消息",
    },
]

# Cookie 落库（公司数据库存储表）与两组凭据一起配置、一起展示
SCHEMA.append(cookie_sink.SCHEMA_ITEM)

_FIELD_NAMES: dict[str, list[str]] = {
    item["key"]: [field["key"] for field in item["fields"]] for item in SCHEMA
}
_SECRET_FIELDS: dict[str, set[str]] = {
    KEY_YINGDAO: {"access_key_secret"},
    KEY_DINGTALK: {"app_secret", "robot_secret"},
}
_REQUIRED: dict[str, tuple[str, ...]] = {
    KEY_YINGDAO: ("access_key_id", "access_key_secret"),
    KEY_DINGTALK: ("corp_id", "app_key", "app_secret"),
    KEY_COOKIE: ("datasource_id", "table"),
}
_DEFAULTS: dict[str, dict] = {
    KEY_YINGDAO: {"domain": DEFAULT_YINGDAO_DOMAIN},
    KEY_DINGTALK: {"base_url": DEFAULT_DINGTALK_BASE},
    KEY_COOKIE: cookie_sink.DEFAULTS,
}


# --------------------------------------------------------------------------- #
# 读写
# --------------------------------------------------------------------------- #
def _row(db: Session, key: str) -> SystemSetting | None:
    return db.query(SystemSetting).filter(SystemSetting.key == PREFIX + key).first()


def schema(key: str | None = None):
    if key is None:
        return SCHEMA
    return next((item for item in SCHEMA if item["key"] == key), None)


def secret_fields(key: str) -> set[str]:
    return set(_SECRET_FIELDS.get(key, set()))


def get(db: Session, key: str) -> dict:
    """解密后的配置（仅供后端与脚本执行使用）。"""
    row = _row(db, key)
    config = decrypt_json(row.value) if row and row.value else {}
    for name, value in (_DEFAULTS.get(key) or {}).items():
        config.setdefault(name, value)
    return config


def save(db: Session, key: str, config: dict) -> None:
    row = _row(db, key)
    cipher = encrypt_json(config)
    if row is None:
        db.add(SystemSetting(key=PREFIX + key, value=cipher))
    else:
        row.value = cipher
    db.commit()


def merge(db: Session, key: str, incoming: dict | None, clear: list[str] | None = None) -> dict:
    """保存配置：密钥留空/回传掩码时沿用旧值；显式 clear 时清空。"""
    config = get(db, key)
    incoming = incoming or {}
    clearing = set(clear or [])
    for name in _FIELD_NAMES.get(key, []):
        if name in clearing:
            config.pop(name, None)
            continue
        if name not in incoming:
            continue
        value = incoming.get(name)
        if name in _SECRET_FIELDS.get(key, set()):
            text = str(value or "").strip()
            if text and text != MASK:
                config[name] = text
            continue
        if name == "agent_id":
            text = str(value or "").strip()
            if text:
                config[name] = int(float(text))
            else:
                config.pop(name, None)
            continue
        text = str(value if value is not None else "").strip()
        if text:
            config[name] = text
        else:
            config.pop(name, None)
    save(db, key, config)
    return config


def public(db: Session, key: str) -> dict:
    """给页面/接口看的配置：密钥字段只返回是否已配置 + 掩码。"""
    config = get(db, key)
    row = _row(db, key)
    result: dict = {
        "key": key,
        "configured": bool(row and row.value),
        "updated_at": row.updated_at.strftime("%Y-%m-%d %H:%M:%S") if row and row.updated_at else "",
        "values": {},
    }
    for name in _FIELD_NAMES.get(key, []):
        value = config.get(name)
        if name in _SECRET_FIELDS.get(key, set()):
            result["values"][name + "_set"] = bool(value)
            result["values"][name + "_masked"] = mask_secret(str(value)) if value else ""
        else:
            result["values"][name] = "" if value is None else value
    ready, reason = is_ready(db, key)
    result["ready"] = ready
    result["reason"] = reason
    if key == KEY_COOKIE:
        result["enabled"] = cookie_sink.is_enabled(config)
        result["last"] = cookie_sink.last(db)   # 最近一次落库结果（页面展示）
    return result


def all_public(db: Session) -> list[dict]:
    return [public(db, item["key"]) for item in SCHEMA]


def missing_fields(db: Session, key: str) -> list[str]:
    config = get(db, key)
    return [name for name in _REQUIRED.get(key, ()) if not config.get(name)]


def is_ready(db: Session, key: str) -> tuple[bool, str]:
    if key == KEY_COOKIE:
        # Cookie 落库：停用时不算「缺配置」，配置完整才算就绪
        return cookie_sink.ready(get(db, key))
    missing = missing_fields(db, key)
    if missing:
        labels = {f["key"]: f["label"] for f in (schema(key) or {}).get("fields", [])}
        return False, "还没配置：" + "、".join(labels.get(name, name) for name in missing)
    return True, "已配置"


def enabled(db: Session, key: str) -> bool:
    return is_ready(db, key)[0]


# --------------------------------------------------------------------------- #
# 运行时取用
# --------------------------------------------------------------------------- #
def for_scripts(db: Session) -> dict:
    """注入给脚本的集成凭据（只放配好的，解密后明文，仅运行期存在）。"""
    data: dict = {}
    yingdao = get(db, KEY_YINGDAO)
    if yingdao.get("access_key_id") and yingdao.get("access_key_secret"):
        data[KEY_YINGDAO] = yingdao
    dingtalk = get(db, KEY_DINGTALK)
    if dingtalk.get("corp_id") and dingtalk.get("app_key") and dingtalk.get("app_secret"):
        data[KEY_DINGTALK] = dingtalk
    return data


def yingdao_config(db: Session) -> dict:
    return get(db, KEY_YINGDAO)


def dingtalk_config(db: Session) -> dict:
    return get(db, KEY_DINGTALK)


# --------------------------------------------------------------------------- #
# 自检 / 测试
# --------------------------------------------------------------------------- #
def _timeout(config: dict) -> int:
    return int(config.get("timeout") or 20)


def test_yingdao(config: dict) -> dict:
    domain = str(config.get("domain") or DEFAULT_YINGDAO_DOMAIN).rstrip("/")
    query = {"accessKeyId": config.get("access_key_id") or "", "accessKeySecret": config.get("access_key_secret") or ""}
    url = f"{domain}/oapi/token/v2/token/create"
    started = time.time()
    try:
        resp = requests.get(url, params=query, timeout=_timeout(config))
        payload = resp.json()
    except Exception as exc:
        return {"ok": False, "message": f"调用影刀鉴权接口失败：{exc}"}
    if not isinstance(payload, dict):
        return {"ok": False, "message": f"影刀返回不是 JSON：{str(payload)[:200]}"}
    if payload.get("code") not in (200, "200", 0, "0"):
        return {"ok": False, "message": f"影刀鉴权失败：{payload.get('msg') or payload}"}
    token = ((payload.get("data") or {}).get("accessToken")
             or (payload.get("data") or {}).get("access_token"))
    if not token:
        return {"ok": False, "message": f"影刀没有返回 accessToken：{json.dumps(payload, ensure_ascii=False)[:200]}"}
    # 顺便查一下这个 AppKey 能看到哪些任务，便于确认任务 uuid 填哪个（失败不影响鉴权结论）
    detail = {"domain": domain, "token_prefix": f"{str(token)[:6]}...", "cost": f"{time.time() - started:.2f}s"}
    return {"ok": True, "message": "影刀开放接口可用：已成功获取 accessToken", "detail": detail}


def _dingtalk_token(config: dict, base_url: str) -> tuple[str, str]:
    try:
        resp = requests.post(
            f"{base_url}/v1.0/oauth2/accessToken",
            json={"appKey": config.get("app_key") or "", "appSecret": config.get("app_secret") or ""},
            timeout=_timeout(config),
        )
        payload = resp.json()
    except Exception as exc:
        return "", f"调用钉钉取 accessToken 失败：{exc}"
    token = payload.get("accessToken") if isinstance(payload, dict) else None
    if not token:
        return "", f"钉钉没有返回 accessToken：{json.dumps(payload, ensure_ascii=False)[:200]}"
    return str(token), ""


def _robot_webhook_url(config: dict) -> str:
    raw = str(config.get("robot_webhook") or "").strip()
    if not raw:
        return ""
    if raw.startswith("http"):
        return raw
    return f"{DEFAULT_DINGTALK_OAPI}/robot/send?access_token={raw}"


def dingtalk_sign(secret: str, timestamp: str | None = None) -> tuple[str, str]:
    """群机器人「加签」安全设置：返回 (timestamp, sign)。"""
    import base64
    import hashlib
    import hmac
    import urllib.parse

    moment = str(timestamp or int(time.time() * 1000))
    payload = f"{moment}\n{secret}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
    return moment, urllib.parse.quote_plus(base64.b64encode(digest).decode())


def send_robot_text(config: dict, text: str, at_all: bool = False) -> tuple[bool, str]:
    """向钉钉群机器人发一条文本消息。"""
    url = _robot_webhook_url(config)
    if not url:
        return False, "没有配置群机器人 Webhook / access_token"
    params: dict = {}
    secret = str(config.get("robot_secret") or "").strip()
    if secret:
        moment, sign = dingtalk_sign(secret)
        params = {"timestamp": moment, "sign": sign}
    body = {"msgtype": "text", "text": {"content": text}, "at": {"isAtAll": bool(at_all)}}
    try:
        resp = requests.post(url, params=params, json=body, timeout=_timeout(config))
        payload = resp.json()
    except Exception as exc:
        return False, f"发送群消息失败：{exc}"
    if isinstance(payload, dict) and payload.get("errcode") in (0, "0"):
        return True, "已发送测试群消息"
    return False, f"发送群消息失败：{json.dumps(payload, ensure_ascii=False)[:200]}"


def test_dingtalk(config: dict) -> dict:
    base_url = str(config.get("base_url") or DEFAULT_DINGTALK_BASE).rstrip("/")
    token, error = _dingtalk_token(config, base_url)
    if error:
        return {"ok": False, "message": error}
    notes = [f"已成功获取 accessToken（{token[:6]}...）"]
    ok = True
    if _robot_webhook_url(config):
        sent, message = send_robot_text(
            config,
            f"【脚本运行平台】钉钉集成凭据测试\n"
            f"企业：{config.get('corp_id') or '-'}\n时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        )
        notes.append(message)
        ok = ok and sent
    else:
        notes.append("未配置群机器人，跳过了群消息测试")
    return {"ok": ok, "message": "；".join(notes), "detail": {"base_url": base_url}}
