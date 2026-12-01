"""口令哈希、JWT 令牌与敏感信息对称加密。

不依赖 passlib/pyjwt，减少内网离线环境的安装成本。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .config import settings

_PBKDF2_ROUNDS = 120_000


# --------------------------------------------------------------------------- #
# 口令
# --------------------------------------------------------------------------- #
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ROUNDS)
    return "pbkdf2_sha256${}${}${}".format(
        _PBKDF2_ROUNDS,
        base64.b64encode(salt).decode(),
        base64.b64encode(dk).decode(),
    )


def verify_password(password: str, hashed: str) -> bool:
    try:
        algo, rounds, salt_b64, hash_b64 = (hashed or "").split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(rounds)
        )
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# JWT (HS256)
# --------------------------------------------------------------------------- #
def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def create_token(subject: str, role: str = "user", expires_minutes: int | None = None, **extra: Any) -> str:
    now = int(time.time())
    payload = {
        "sub": subject,
        "role": role,
        "iat": now,
        "exp": now + (expires_minutes or settings.token_expire_minutes) * 60,
    }
    payload.update({k: v for k, v in extra.items() if v is not None})
    header = {"alg": "HS256", "typ": "JWT"}
    segments = ".".join(
        _b64url_encode(json.dumps(part, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        for part in (header, payload)
    )
    signature = hmac.new(
        settings.secret_key_plain.encode("utf-8"), segments.encode("utf-8"), hashlib.sha256
    ).digest()
    return f"{segments}.{_b64url_encode(signature)}"


def decode_token(token: str) -> dict | None:
    try:
        head, payload, signature = token.split(".")
        expected = hmac.new(
            settings.secret_key_plain.encode("utf-8"), f"{head}.{payload}".encode("utf-8"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64url_decode(signature)):
            return None
        data = json.loads(_b64url_decode(payload))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        return data
    except Exception:
        return None


# --------------------------------------------------------------------------- #
# 对称加密（用于店铺账号密码、通知密钥等）
# --------------------------------------------------------------------------- #
_fernet = Fernet(
    base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key_plain.encode("utf-8")).digest())
)


def encrypt_text(plain: str) -> str:
    if plain is None or plain == "":
        return ""
    return _fernet.encrypt(plain.encode("utf-8")).decode("utf-8")


def decrypt_text(cipher: str) -> str:
    if not cipher:
        return ""
    try:
        return _fernet.decrypt(cipher.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return ""


def encrypt_json(obj: Any) -> str:
    return encrypt_text(json.dumps(obj if obj is not None else {}, ensure_ascii=False))


def decrypt_json(cipher: str) -> dict:
    if not cipher:
        return {}
    try:
        return json.loads(decrypt_text(cipher)) or {}
    except Exception:
        return {}


def random_key(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


def mask_secret(value: str, keep_head: int = 2, keep_tail: int = 2) -> str:
    if not value:
        return ""
    if len(value) <= keep_head + keep_tail:
        return "*" * len(value)
    return f"{value[:keep_head]}{'*' * 6}{value[-keep_tail:]}"
