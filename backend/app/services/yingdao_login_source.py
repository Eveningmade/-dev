# -*- coding: utf-8 -*-
"""影刀流程登录通道：调用影刀流程完成登录，拿到 Cookie 并入库。

平台把下面的源码注入成内置脚本 `_builtin_yingdao_login`，作为「自动登录 → 影刀 → 人工」
降级链中的第二级通道。支持两种接入方式（平台里可切换）：

1. `openapi`（推荐）—— 影刀**开放接口**，直接调影刀云调度：
   * 鉴权：`GET {domain}/oapi/token/v2/token/create?accessKeyId=..&accessKeySecret=..` → `data.accessToken`
   * 启动任务：`POST {domain}/oapi/dispatch/v2/task/start`
     body = {scheduleUuid, idempotentUuid?, scheduleRelaParams:[{robotUuid, runTimeout?, params:[{name,value,type}]}]}
     → `data.taskUuid` + `data.jobUuidList[]`
     （也可选「直接启动应用」：`POST {domain}/oapi/dispatch/v2/job/start`，body = {accountName, robotUuid, params}）
   * 轮询结果：`POST {domain}/oapi/dispatch/v2/job/query` body = {jobUuid}
     → `data.statusName`（完成 / 异常 …）+ `data.robotParams.outputs[]`（应用输出参数，Cookie 从这里取）

2. `http` —— 通用 HTTP 调用：影刀流程（或任意服务）只要能通过 HTTP 触发并返回 Cookie 即可。

两种方式最终都把 Cookie 归一化后交给平台加密入库。
"""
from __future__ import annotations

from ..security import mask_secret

YINGDAO_LOGIN_SCRIPT_NAME = "【内置】影刀流程登录"
YINGDAO_LOGIN_SCRIPT_CODE = "_builtin_yingdao_login"

MODE_HTTP = "http"
MODE_OPENAPI = "openapi"
# 影刀云默认域名（专有云填自己的域名）
OPENAPI_DOMAIN = "https://api.yingdao.com"

SECRET_KEY_NAME = "access_key_secret"
SECRET_ENC_NAME = "access_key_secret_enc"


YINGDAO_LOGIN_SOURCE = r'''# -*- coding: utf-8 -*-
# -*- coding: utf-8 -*-
"""影刀登录通道（示例版空壳）：只校验参数，不调用影刀、不解析 Cookie。"""
import sys

try:
    import sp_sdk
except Exception:  # pragma: no cover
    sp_sdk = None

PARAMS = getattr(sp_sdk, "PARAMS", {}) or {}
CFG = PARAMS.get("_pipeline") or PARAMS
PLATFORM = CFG.get("platform") or {}
ACCOUNT = CFG.get("_account") or PARAMS.get("_account") or {}
API = CFG.get("api") or {}


def log(*args):
    print(*args)
    sys.stdout.flush()


def main():
    log("示例版：影刀登录通道未实现（账号 %s）" % (ACCOUNT.get("name") or "-"))
    log("接入方式：%s" % (API.get("mode") or "openapi"))
    log("任务 uuid：%s" % (API.get("schedule_uuid") or "-"))
    if sp_sdk is not None and hasattr(sp_sdk, "result"):
        sp_sdk.result(
            ok=False,
            manual=False,
            channel="影刀流程",
            cookies=[],
            cookie_count=0,
            cookie_string="",
            expire_at=None,
            final_url=PLATFORM.get("login_url") or "",
            username=ACCOUNT.get("username") or "",
            message="示例版未实现：影刀登录通道",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

YINGDAO_API_DEFAULT: dict = {
    "mode": MODE_OPENAPI,
    # ---- 通用 HTTP 调用（mode=http）----
    "url": "",
    "method": "POST",
    "body_type": "json",
    "headers": {"Content-Type": "application/json; charset=utf-8"},
    "body": {
        "flow": "店铺登录",
        "username": "{{username}}",
        "password": "{{password}}",
        "shop": "{{shop_name}}",
        "platform": "{{platform_code}}",
    },
    # ---- 影刀开放接口（mode=openapi）----
    "domain": OPENAPI_DOMAIN,
    "access_key_id": "",
    "access_key_secret": "",
    "start_api": "task",
    "schedule_uuid": "",
    "robot_uuid": "",
    "account_name": "",
    "params": [
        {"name": "username", "value": "{{username}}", "type": "str"},
        {"name": "password", "value": "{{password}}", "type": "str"},
        {"name": "shop_name", "value": "{{shop_name}}", "type": "str"},
        {"name": "platform_code", "value": "{{platform_code}}", "type": "str"},
    ],
    "output_path": "robotParams.outputs",
    "output_param": "",
    "poll_interval": 5,
    "run_timeout": 0,
    "idempotent": True,
    # ---- 公共 ----
    "timeout": 600,
    "retry": 1,
    "verify_ssl": True,
    "success_path": "code",
    "success_value": 0,
    "message_path": "message",
    "cookie_path": "data.cookies",
    "cookie_string_path": "data.cookie_string",
}


# --------------------------------------------------------------------------- #
# 供后端编排使用的辅助函数
# --------------------------------------------------------------------------- #
def yingdao_mode(api: dict | None) -> str:
    """配置用的是哪种接入方式：openapi（影刀开放接口）/ http（通用 HTTP）。"""
    api = api or {}
    mode = str(api.get("mode") or "").strip().lower()
    if mode in (MODE_HTTP, MODE_OPENAPI):
        return mode
    if api.get("access_key_id") or api.get("schedule_uuid") or api.get(SECRET_ENC_NAME):
        return MODE_OPENAPI
    return MODE_HTTP


def yingdao_ready(api: dict | None, global_config: dict | None = None) -> tuple[bool, str]:
    """影刀通道配置是否完整：返回 (可用, 不可用原因)。

    platform 级没填 AppKey/Secret 时，回落到「系统设置 → 集成凭据 → 影刀开放接口」的全局凭据。
    """
    api = api or {}
    global_config = global_config or {}
    if yingdao_mode(api) == MODE_OPENAPI:
        if not (api.get("access_key_id") or global_config.get("access_key_id")):
            return False, "请填写影刀开放接口的 accessKeyId（也可在「系统设置 → 集成凭据」里全局配置）"
        has_secret = bool(api.get(SECRET_ENC_NAME) or api.get(SECRET_KEY_NAME)
                          or global_config.get(SECRET_KEY_NAME))
        if not has_secret:
            return False, "请填写影刀开放接口的 accessKeySecret（也可在「系统设置 → 集成凭据」里全局配置）"
        start_api = str(api.get("start_api") or "task").strip().lower()
        if start_api == "job":
            if not api.get("robot_uuid"):
                return False, "「直接启动应用」需要填写影刀应用 robotUuid"
        elif not api.get("schedule_uuid"):
            return False, "请填写影刀任务的 scheduleUuid（控制台-任务管理-右键获取）"
        # 应用 robotUuid 可留空：按影刀任务里已编排的默认应用与参数执行
        return True, ""
    if not api.get("url"):
        return False, "请填写影刀登录流程的调用地址"
    return True, ""


def effective_api(api: dict | None, global_config: dict | None = None) -> dict:
    """执行期配置：解密平台级密钥；平台没填的 AppKey/域名回落到全局影刀凭据。"""
    from ..security import decrypt_text

    result = dict(api or {})
    cipher = str(result.pop(SECRET_ENC_NAME, "") or "")
    if cipher and not result.get(SECRET_KEY_NAME):
        secret = decrypt_text(cipher)
        if secret:
            result[SECRET_KEY_NAME] = secret
    global_config = global_config or {}
    if not result.get("access_key_id") and global_config.get("access_key_id"):
        result["access_key_id"] = global_config["access_key_id"]
        result["from_global"] = True
    if not result.get(SECRET_KEY_NAME) and global_config.get(SECRET_KEY_NAME):
        result[SECRET_KEY_NAME] = global_config[SECRET_KEY_NAME]
        result.setdefault("from_global", True)
    if not result.get("domain") and global_config.get("domain"):
        result["domain"] = global_config["domain"]
    return result


def public_api(api: dict | None) -> dict:
    """给前端/接口看的配置：去掉明文密钥，只返回是否已配置。"""
    result = dict(api or {})
    secret = str(result.pop(SECRET_KEY_NAME, "") or "")
    cipher = str(result.pop(SECRET_ENC_NAME, "") or "")
    result["access_key_secret_set"] = bool(secret or cipher)
    if secret:
        result["access_key_secret_masked"] = mask_secret(secret)
    elif cipher:
        result["access_key_secret_masked"] = "已加密保存"
    return result


def merge_api(old: dict | None, new: dict | None) -> dict:
    """保存影刀配置：明文密钥加密后落库；前端不回传密钥时沿用旧值。"""
    from ..security import encrypt_text

    result = dict(new or {})
    secret = str(result.pop(SECRET_KEY_NAME, "") or "").strip()
    if secret:
        result[SECRET_ENC_NAME] = encrypt_text(secret)
    elif not result.get(SECRET_ENC_NAME):
        # 前端没传新密钥：沿用原有密文，避免「改个超时把密钥弄丢」
        previous = str((old or {}).get(SECRET_ENC_NAME) or "")
        if previous:
            result[SECRET_ENC_NAME] = previous
    # 配置里没有开放接口的痕迹（AppKey / 任务 uuid / 显式 openapi）时，清掉遗留密钥
    if (not result.get("access_key_id") and not result.get("schedule_uuid")
            and str(result.get("mode") or "").strip().lower() != MODE_OPENAPI):
        result.pop(SECRET_ENC_NAME, None)
    return result


def runtime_api(api: dict | None) -> dict:
    """执行期用的配置：把 accessKeySecret 解密后交给内置脚本（只在运行时存在）。"""
    return effective_api(api)
