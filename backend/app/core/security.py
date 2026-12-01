"""脱敏工具：日志、诊断接口、配置回显时统一隐藏敏感值。

设计原则：
- 只做"展示层"脱敏，真实值仍由调用方通过 get_secret_value() 取用；
- 对 dict / 文本都能处理，避免各处手写正则。
"""
from __future__ import annotations

import re
from typing import Any

MASK = "********"

# 命中这些片段即视为敏感字段
SENSITIVE_HINTS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "api_key",
    "apikey",
    "access_key",
    "app_key",
    "app_secret",
    "private_key",
    "token",
    "cookie",
    "credential",
)

# user:password@host 形式的连接串
_URL_CRED_RE = re.compile(r"(?P<head>[a-zA-Z][\w+.-]*://[^:/@\s]+:)(?P<secret>[^@\s]+)(?P<tail>@)")
# key=value / key: value 形式（日志里常见）
_TEXT_KV_RE = re.compile(
    r"(?i)\b(password|passwd|pwd|secret|secret_key|api_key|apikey|token|app_key|app_secret)"
    r"(\s*[=:]\s*)(\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def is_sensitive_key(key: str) -> bool:
    lowered = str(key).lower()
    return any(hint in lowered for hint in SENSITIVE_HINTS)


def mask_secret(value: Any, keep: int = 0) -> str:
    """把密钥替换成掩码；keep>0 时保留末尾若干位便于核对。"""
    if value is None or value == "":
        return ""
    text = value.get_secret_value() if hasattr(value, "get_secret_value") else str(value)
    if keep > 0 and len(text) > keep:
        return MASK + text[-keep:]
    return MASK


def mask_url(url: str) -> str:
    """隐藏连接串里的密码：postgres://user:pass@host/db -> postgres://user:********@host/db"""
    if not url:
        return ""
    return _URL_CRED_RE.sub(lambda m: f"{m.group('head')}{MASK}{m.group('tail')}", str(url))


def mask_dict(data: dict, keep: int = 0) -> dict:
    """递归脱敏 dict；敏感 key 的整值替换为掩码。"""
    result: dict[str, Any] = {}
    for key, value in (data or {}).items():
        if is_sensitive_key(key):
            result[key] = mask_secret(value, keep)
        elif isinstance(value, dict):
            result[key] = mask_dict(value, keep)
        elif isinstance(value, list):
            result[key] = [mask_dict(v, keep) if isinstance(v, dict) else v for v in value]
        else:
            result[key] = value
    return result


def redact_text(text: str) -> str:
    """对日志文本做脱敏，保留结构便于排查。"""
    if not text:
        return text
    cleaned = _URL_CRED_RE.sub(lambda m: f"{m.group('head')}{MASK}{m.group('tail')}", str(text))
    return _TEXT_KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", cleaned)
