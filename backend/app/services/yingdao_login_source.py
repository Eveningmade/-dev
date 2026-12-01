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
"""影刀流程登录通道（平台内置运行器，自动生成，请勿修改）

两种模式：
  * openapi：调影刀开放接口 —— 取 token → 启动任务/应用 → 轮询 job/query → 读输出参数里的 Cookie
  * http   ：直接 HTTP 调用影刀流程接口 → 解析响应里的 Cookie
"""
import json
import re
import ssl
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlparse

try:
    import sp_sdk
except ImportError:
    class sp_sdk:  # type: ignore
        PARAMS = {}

        @staticmethod
        def log(*args):
            print(*args)

        @staticmethod
        def progress(percent):
            pass

        @staticmethod
        def result(**kwargs):
            return kwargs


def log(*args):
    print(*args)
    sys.stdout.flush()


PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")


def dig(obj, path, default=None):
    if not path:
        return obj
    current = obj
    for part in str(path).replace("[", ".").replace("]", ".").split("."):
        if part == "":
            continue
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list):
            if part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                return default
        else:
            return default
        if current is None:
            return default
    return current


def render(value, variables):
    if isinstance(value, str):
        matched = PLACEHOLDER.fullmatch(value.strip())
        if matched:
            return variables.get(matched.group(1), value)
        return PLACEHOLDER.sub(
            lambda m: "" if variables.get(m.group(1)) is None else str(variables.get(m.group(1))), value
        )
    if isinstance(value, dict):
        return {k: render(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, variables) for v in value]
    return value


# ------------------------------------------------------------------ 配置 --
PARAMS = getattr(sp_sdk, "PARAMS", {}) or {}
PLATFORM = PARAMS.get("platform") or {}
ACCOUNT = PARAMS.get("account") or {}
API = PARAMS.get("api") or {}
COOKIE_DOMAINS = PARAMS.get("cookie_domains") or []
COOKIE_NAMES = PARAMS.get("cookie_names") or []

MODE = str(API.get("mode") or "").strip().lower()
if MODE not in ("openapi", "http"):
    MODE = "openapi" if (API.get("access_key_id") or API.get("schedule_uuid")) else "http"

TIMEOUT = int(API.get("timeout") or 120)
RETRY = int(API.get("retry") or 1)
SUCCESS_PATH = API.get("success_path") or ""
SUCCESS_VALUE = API.get("success_value", 0)
COOKIE_PATH = API.get("cookie_path") or ""
COOKIE_STRING_PATH = API.get("cookie_string_path") or ""
MESSAGE_PATH = API.get("message_path") or ""

# 影刀开放接口配置
DOMAIN = str(API.get("domain") or "https://api.yingdao.com").rstrip("/")
ACCESS_KEY_ID = str(API.get("access_key_id") or "")
ACCESS_KEY_SECRET = str(API.get("access_key_secret") or "")
SCHEDULE_UUID = str(API.get("schedule_uuid") or "")
ROBOT_UUID = str(API.get("robot_uuid") or "")
FLOW_ACCOUNT = str(API.get("account_name") or "")
START_API = str(API.get("start_api") or "task").strip().lower()
RUN_TIMEOUT = int(API.get("run_timeout") or 0)
POLL_INTERVAL = float(API.get("poll_interval") or 5)
TOTAL_TIMEOUT = int(API.get("timeout") or 600)
OUTPUT_PATH = API.get("output_path") or "robotParams.outputs"
OUTPUT_PARAM = str(API.get("output_param") or "")
VERIFY_SSL = API.get("verify_ssl", True)

DONE_WORDS = ("完成", "成功", "正常结束")
FAIL_WORDS = ("异常", "失败", "错误", "取消", "终止", "超时", "中断")
RUNNING_WORDS = ("未完成", "未开始", "运行中", "执行中", "排队", "等待", "正在", "初始化")


def fail(message):
    text = str(message) or "未知错误"
    if not text.startswith("影刀登录失败"):
        text = "影刀登录失败：" + text
    log(text)
    sp_sdk.result(ok=False, error=text[:800], channel="影刀流程", need_manual=True)
    raise RuntimeError(text)


def variables():
    extra = ACCOUNT.get("extra") or {}
    data = {
        "username": ACCOUNT.get("username") or "",
        "password": ACCOUNT.get("password") or "",
        "shop_name": ACCOUNT.get("shop_name") or "",
        "account_name": ACCOUNT.get("name") or "",
        "account_id": ACCOUNT.get("id") or 0,
        "platform": PLATFORM.get("name") or "",
        "platform_code": PLATFORM.get("code") or "",
        "login_url": PLATFORM.get("login_url") or "",
        "timestamp": int(time.time()),
    }
    for key, value in extra.items():
        data["extra.%s" % key] = value
    return data


# ------------------------------------------------------------ 通用 HTTP 通道 --
def http_call():
    url = render(API.get("url") or "", variables())
    if not url:
        fail("未配置影刀流程调用地址")
    method = (API.get("method") or "POST").upper()
    headers = render(API.get("headers") or {}, variables())
    body = render(API.get("body"), variables())
    body_type = (API.get("body_type") or "json").lower()
    verify_ssl = API.get("verify_ssl", True)

    data = None
    if body not in (None, "", {}):
        if body_type == "form":
            data = urllib.parse.urlencode(body, doseq=True).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif body_type == "raw":
            data = str(body).encode("utf-8")
        else:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")

    log("调用影刀流程：%s %s" % (method, url))
    if body not in (None, "", {}):
        log("请求体：%s" % (json.dumps(body, ensure_ascii=False)[:600] if isinstance(body, dict) else str(body)[:600]))

    attempt = 0
    last_error = ""
    while attempt <= max(0, RETRY):
        attempt += 1
        request = urllib.request.Request(url, data=data, method=method)
        for key, value in headers.items():
            if value is None or value == "":
                continue
            request.add_header(str(key), str(value))
        context = None if verify_ssl else ssl._create_unverified_context()
        started = time.time()
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT, context=context) as resp:
                raw = resp.read()
                text = raw.decode("utf-8", errors="replace")
                set_cookies = resp.headers.get_all("Set-Cookie") or []
                log("影刀接口返回 HTTP %s，耗时 %.2fs" % (resp.status, time.time() - started))
                log("returns: %s" % text[:1500])
                return resp.status, text, set_cookies
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            last_error = "HTTP %s：%s" % (exc.code, text[:300])
            if exc.code < 500:
                fail(last_error)
        except Exception as exc:
            last_error = str(exc)
        if attempt <= max(0, RETRY):
            log("调用异常（第 %d 次）：%s，2 秒后重试" % (attempt, last_error))
            time.sleep(2)
    fail("调用影刀流程失败：%s" % last_error)


# ---------------------------------------------------------- 影刀开放接口通道 --
def api_ok(payload):
    """影刀开放接口统一用 code=200 表示成功。"""
    if not isinstance(payload, dict):
        return False, "返回不是 JSON：%s" % str(payload)[:200]
    code = payload.get("code")
    success = payload.get("success")
    if code in (200, "200", 0, "0") or success is True:
        return True, ""
    return False, str(payload.get("msg") or payload.get("message") or payload)[:300]


def mask_key_in_text(text):
    """请求路径里可能带着 accessKeySecret（鉴权接口用 query 传密钥），写日志前先打码。"""
    text = str(text)
    for secret in (ACCESS_KEY_SECRET,):
        if secret and len(secret) >= 6:
            text = text.replace(secret, secret[:2] + "*" * (len(secret) - 4) + secret[-2:])
    return text


def openapi_request(path, payload=None, method="POST", token="", timeout=None):
    url = DOMAIN + path
    shown = mask_key_in_text(path)
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["authorization"] = "Bearer %s" % token
    request = urllib.request.Request(url, data=data, method=method)
    for key, value in headers.items():
        request.add_header(key, value)
    context = None if VERIFY_SSL else ssl._create_unverified_context()
    started = time.time()
    try:
        with urllib.request.urlopen(request, timeout=timeout or 60, context=context) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        fail("影刀接口 %s 返回 HTTP %s：%s" % (shown, exc.code, detail[:300]))
    except Exception as exc:
        fail("调用影刀接口 %s 失败：%s" % (shown, exc))
    try:
        parsed = json.loads(text)
    except Exception:
        fail("影刀接口 %s 返回不是 JSON：%s" % (shown, text[:300]))
    ok, message = api_ok(parsed)
    if not ok:
        fail("影刀接口 %s 调用失败：%s" % (shown, message))
    log("影刀接口 %s 调用成功（%.2fs）" % (shown, time.time() - started))
    return parsed


def get_access_token():
    query = urllib.parse.urlencode({"accessKeyId": ACCESS_KEY_ID, "accessKeySecret": ACCESS_KEY_SECRET})
    log("获取影刀 accessToken：GET %s/oapi/token/v2/token/create" % DOMAIN)
    payload = openapi_request("/oapi/token/v2/token/create?" + query, payload=None, method="GET")
    token = dig(payload, "data.accessToken") or dig(payload, "data.access_token")
    if not token:
        fail("影刀鉴权未返回 accessToken：%s" % json.dumps(payload, ensure_ascii=False)[:300])
    return str(token)


def flow_params():
    """传给影刀应用（流程）的运行参数：name/value/type，值支持 {{username}} 等占位符。

    没配置「应用运行参数」时给一套登录流程最常用的默认参数；显式配成 [] 表示不传参数。
    """
    items = API.get("params")
    if items is None:
        items = [
            {"name": "username", "value": "{{username}}", "type": "str"},
            {"name": "password", "value": "{{password}}", "type": "str"},
            {"name": "shop_name", "value": "{{shop_name}}", "type": "str"},
            {"name": "platform_code", "value": "{{platform_code}}", "type": "str"},
        ]
    if not isinstance(items, list):
        items = []
    values = variables()
    result = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        rendered = render(item.get("value"), values)
        result.append({
            "name": name,
            "value": "" if rendered is None else str(rendered),
            "type": str(item.get("type") or "str"),
        })
    # 单次调用参数总量有限制（影刀建议 8000 以内），超了直接提示，避免静默截断
    total = sum(len(item["name"]) + len(item["value"]) for item in result)
    if total > 7000:
        log("警告：本次运行参数合计 %d 字符，接近影刀 8000 限制，建议改走文件参数" % total)
    return result


def start_task(token):
    """启动影刀任务（调度任务）或直接启动应用，返回等待的业务 uuid 列表。

    没填「应用 robotUuid」时不带 scheduleRelaParams：按影刀任务里已编排的默认应用与参数执行
    （影刀要求「指定运行参数时必须指定 robotUuid」，所以两者要么都不传，要么一起传）。
    """
    params = flow_params() if ROBOT_UUID else []
    if START_API == "job":
        body = {"accountName": FLOW_ACCOUNT, "robotUuid": ROBOT_UUID, "params": flow_params()}
        log("启动影刀应用：robotUuid=%s，参数 %s" % (ROBOT_UUID, [i["name"] for i in body["params"]]))
        payload = openapi_request("/oapi/dispatch/v2/job/start", body, token=token)
        job_uuid = dig(payload, "data.jobUuid") or dig(payload, "data.jobUuidList.0")
        if not job_uuid:
            fail("影刀未返回 jobUuid：%s" % json.dumps(payload, ensure_ascii=False)[:300])
        log("影刀应用已启动：jobUuid=%s" % job_uuid)
        return [str(job_uuid)]

    body = {"scheduleUuid": SCHEDULE_UUID}
    if ROBOT_UUID:
        rela = {"robotUuid": ROBOT_UUID, "params": params}
        if RUN_TIMEOUT:
            rela["runTimeout"] = max(60, int(RUN_TIMEOUT))
        body["scheduleRelaParams"] = [rela]
    else:
        log("未配置应用 uuid：按影刀任务里编排的默认应用与运行参数执行")
    if API.get("idempotent", True):
        body["idempotentUuid"] = str(uuid.uuid4())
    log("启动影刀任务：scheduleUuid=%s，robotUuid=%s，参数 %s"
        % (SCHEDULE_UUID, ROBOT_UUID or "（任务默认）", [i["name"] for i in params]))
    payload = openapi_request("/oapi/dispatch/v2/task/start", body, token=token)
    jobs = dig(payload, "data.jobUuidList") or []
    if isinstance(jobs, str):
        jobs = [jobs]
    task_uuid = dig(payload, "data.taskUuid") or ""
    log("影刀任务已启动：taskUuid=%s，jobUuidList=%s" % (task_uuid, jobs))
    if not jobs:
        fail("影刀未返回 jobUuidList：%s" % json.dumps(payload, ensure_ascii=False)[:300])
    return [str(item) for item in jobs]


def status_state(status):
    text = str(status or "").strip()
    if not text:
        return "running"
    if any(word in text for word in RUNNING_WORDS):
        return "running"
    if any(word in text for word in FAIL_WORDS):
        return "fail"
    if any(word in text for word in DONE_WORDS):
        return "done"
    return "running"


def job_error(data):
    if not isinstance(data, dict):
        return ""
    for path in ("errMsg", "errorMsg", "error", "message", "msg", "remark", "reason"):
        value = dig(data, path)
        if value:
            return str(value)[:300]
    outputs = outputs_of(data)
    for item in outputs:
        if item.get("name") in ("error", "message", "msg", "errMsg") and item.get("value"):
            return str(item["value"])[:300]
    return ""


def query_jobs(token, jobs):
    """轮询 job/query 直到全部结束，返回 {job_uuid: data}。"""
    deadline = time.time() + TOTAL_TIMEOUT
    pending = list(jobs)
    results = {}
    while pending and time.time() < deadline:
        for job_uuid in list(pending):
            payload = openapi_request("/oapi/dispatch/v2/job/query", {"jobUuid": job_uuid}, token=token)
            data = dig(payload, "data") or payload
            status = dig(data, "statusName") or dig(data, "status") or ""
            state = status_state(status)
            log("影刀任务 %s 状态：%s" % (job_uuid, status or "未知"))
            if state == "done":
                results[job_uuid] = data
                pending.remove(job_uuid)
            elif state == "fail":
                results[job_uuid] = {"__failed__": job_error(data) or str(status)}
                pending.remove(job_uuid)
        if pending:
            time.sleep(POLL_INTERVAL)
    if pending:
        fail("影刀流程等待超时（%d 秒）仍未完成：%s" % (TOTAL_TIMEOUT, ", ".join(pending)))
    return results


def outputs_of(data):
    node = dig(data, OUTPUT_PATH)
    items = []
    if isinstance(node, list):
        for item in node:
            if isinstance(item, dict):
                items.append({"name": str(item.get("name") or item.get("key") or ""),
                              "value": item.get("value") if "value" in item else item.get("Value")})
            else:
                items.append({"name": "", "value": item})
    elif isinstance(node, dict):
        items = [{"name": str(k), "value": v} for k, v in node.items()]
    return items


PREFER_NAMES = ("cookies", "cookie", "cookie_string", "cookiestring", "data", "result", "json", "output")


def cookies_from_value(value, host):
    """输出参数的值可能是：Cookie 字符串 / Cookie 数组 / 包着 Cookie 的 JSON 字符串。"""
    if isinstance(value, (dict, list)):
        payload = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        payload = None
        if text[:1] in ("{", "["):
            try:
                payload = json.loads(text)
            except Exception:
                payload = None
        if payload is None:
            return from_string(text, host) if "=" in text else []
    else:
        return []

    if isinstance(payload, list):
        return normalize_cookies(payload, host)
    # dict：先按配置的路径找，再按常见字段名找，最后整块兜底
    for path in (COOKIE_PATH, COOKIE_STRING_PATH):
        if not path:
            continue
        cookies = normalize_node(dig(payload, path), host)
        if cookies:
            return cookies
    for key in PREFER_NAMES:
        if key not in payload:
            continue
        cookies = normalize_node(payload.get(key), host)
        if cookies:
            return cookies
    return normalize_node(payload, host)


def normalize_node(node, host):
    """把一段值还原成 Cookie 列表：数组 / Cookie 字符串 / 名字→值小字典 / 包一层的对象。"""
    if isinstance(node, list):
        return normalize_cookies(node, host)
    if isinstance(node, dict):
        # 只有「清一色标量值」的字典才当作 名字→值 的 Cookie 表，
        # 否则（里面还嵌着 dict/list）只认 cookies/cookie/cookie_string 这几个键，避免把响应体字段当 Cookie
        if node and all(not isinstance(value, (dict, list)) for value in node.values()):
            return normalize_cookies([{"name": k, "value": v} for k, v in node.items()], host)
        for key in ("cookies", "cookie", "cookie_string", "cookieString"):
            if key in node:
                cookies = normalize_node(node.get(key), host)
                if cookies:
                    return cookies
        return []
    if isinstance(node, str):
        text = node.strip()
        # 影刀有时把 Cookie 列表当字符串输出：[{'name': 'WDK_SECRET', 'value': '...'}, ...]
        if text.startswith(("[", "{")):
            parsed = None
            try:
                parsed = json.loads(text)
            except Exception:
                try:
                    import ast

                    parsed = ast.literal_eval(text)
                except Exception:
                    parsed = None
            if parsed is not None:
                return normalize_node(parsed, host)
        if "=" in node:
            return from_string(node, host)
    return []


def merge_cookie_sets(sets):
    """多份 Cookie 合并成一份：同名只保留先出现的那份（靠前的当主登录态）。"""
    merged = {}
    order = []
    for cookies in sets:
        for item in cookies:
            key = item.get("name")
            if not key or key in merged:
                continue
            merged[key] = item
            order.append(key)
    return [merged[key] for key in order]


def cookies_from_jobs(results, host):
    """把影刀各输出参数里的 Cookie 合并成一份（主登录态在前，同名保留先解析到的那份）。

    流程有时把两套登录态分开输出 —— 例如 cookies = 登录站、cookie2 = 营销平台/网关；
    以前只取第一个能解析出 Cookie 的字段，后面的会被直接丢掉，于是调网关接口时缺
    WDK_SECRET / WDK_UA / WDKSESSID 而返回 500。这里额外把「名字以 cookie 开头」的
    输出字段也一并合并（其他普通输出字段不会被误当成 Cookie）。
    """
    primary = []
    extras = []
    for job_uuid, data in results.items():
        if isinstance(data, dict) and "__failed__" in data:
            continue
        items = outputs_of(data)
        if OUTPUT_PARAM:
            items = [i for i in items if i["name"] == OUTPUT_PARAM] + [i for i in items if i["name"] != OUTPUT_PARAM]
        else:
            ranked = [i for i in items if i["name"].lower() in PREFER_NAMES]
            ranked += [i for i in items if i["name"].lower() not in PREFER_NAMES]
            items = ranked
        for item in items:
            cookies = cookies_from_value(item["value"], host)
            if not cookies:
                continue
            field = str(item.get("name") or "").strip()
            if not primary:
                primary = cookies
                log("从影刀任务 %s 的输出参数「%s」解析到 %d 个 Cookie（主登录态）"
                    % (job_uuid, field or "-", len(cookies)))
            elif field.lower().startswith("cookie"):
                extras.append((job_uuid, field, cookies))
    for job_uuid, field, cookies in extras:
        log("从影刀任务 %s 的输出参数「%s」解析到 %d 个 Cookie（一并合并）"
            % (job_uuid, field, len(cookies)))
    return merge_cookie_sets([primary] + [c for _, _, c in extras])


def describe_outputs(results):
    """影刀跑完却没取到 Cookie 时，把实际返回的输出参数摊开：区分「流程没赋值」与「名字配错」。"""
    parts = []
    for job_uuid, data in results.items():
        if isinstance(data, dict) and "__failed__" in data:
            continue
        items = outputs_of(data)
        if not items:
            parts.append("任务 %s 的 %s 为空（流程没有声明输出参数）" % (job_uuid, OUTPUT_PATH or "outputs"))
            continue
        for item in items:
            value = item.get("value")
            if value is None:
                size = 0
            elif isinstance(value, (str, list, dict)):
                size = len(value)
            else:
                size = len(str(value))
            parts.append("任务 %s 的输出参数「%s」长度为 %d%s"
                         % (job_uuid, item.get("name") or "-", size, "（空值，流程没有赋值）" if size == 0 else ""))
    return "；".join(parts)


def run_openapi():
    if not ACCESS_KEY_ID or not ACCESS_KEY_SECRET:
        fail("未配置影刀开放接口的 accessKeyId / accessKeySecret")
    if START_API == "job":
        if not ROBOT_UUID:
            fail("未配置要启动的影刀应用 robotUuid")
    elif not SCHEDULE_UUID:
        fail("未配置影刀任务的 scheduleUuid（控制台-任务管理-右键可获取）")

    sp_sdk.progress(5)
    token = get_access_token()
    sp_sdk.progress(20)
    jobs = start_task(token)
    sp_sdk.progress(40)
    results = query_jobs(token, jobs)
    sp_sdk.progress(80)

    failures = [data["__failed__"] for data in results.values()
                if isinstance(data, dict) and "__failed__" in data]
    host = urlparse(PLATFORM.get("login_url") or "").netloc or "localhost"
    cookies = cookies_from_jobs(results, host)
    if not cookies:
        if failures:
            fail("影刀流程执行异常：%s" % failures[0])
        detail = describe_outputs(results)
        if detail:
            log("影刀返回的输出参数：%s" % detail)
        fail("影刀流程已完成，但输出参数里没有 Cookie。%s请确认流程真的把 Cookie 赋值给输出参数"
             "（可在「输出参数名」里指定），或让流程输出 JSON 字符串（含 cookies / cookie_string）"
             % ((detail + "。") if detail else ""))
    return cookies


def run_http():
    status, text, set_cookies = http_call()
    payload = None
    try:
        payload = json.loads(text)
    except Exception:
        payload = None

    if SUCCESS_PATH:
        actual = dig(payload, SUCCESS_PATH) if payload is not None else None
        expected = SUCCESS_VALUE
        # 不能用 is 比较 0/1 与 False/True（0 == False 但 0 is not False），
        # 否则「code=0 表示成功」这种最常见的配置会被误判为失败。
        if isinstance(expected, bool):
            ok = bool(actual) is expected
        elif isinstance(actual, bool):
            ok = bool(actual) is bool(expected)
        else:
            ok = str(actual).strip() == str(expected).strip()
        if not ok:
            message = dig(payload, MESSAGE_PATH) if MESSAGE_PATH else ""
            fail("影刀流程返回失败（%s=%s）%s" % (SUCCESS_PATH, actual, ("：" + str(message)) if message else ""))

    host = urlparse(PLATFORM.get("login_url") or API.get("url") or "").netloc or "localhost"
    sets = []
    if payload is not None:
        if COOKIE_PATH:
            part = normalize_node(dig(payload, COOKIE_PATH), host)
            if part:
                sets.append(part)
        if COOKIE_STRING_PATH:
            part = normalize_node(dig(payload, COOKIE_STRING_PATH), host)
            if part:
                sets.append(part)
        # 响应体里所有像 Cookie 的字段（cookies / cookie / cookie2 / data.cookies ...）一并合并
        sets.extend(payload_cookie_sets(payload, host))
        if not sets:
            # 兜底：老的常见字段名顺序 / 整个响应体
            for key in ("cookies", "cookie", "data", "result", "output", "json"):
                node = payload.get(key) if isinstance(payload, dict) else None
                cookies = normalize_node(node, host)
                if cookies:
                    sets.append(cookies)
                    break
                if isinstance(node, dict):
                    for inner in ("cookies", "cookie", "cookie_string"):
                        cookies = normalize_node(node.get(inner), host)
                        if cookies:
                            break
                if cookies:
                    sets.append(cookies)
                    break
            if not sets:
                cookies = normalize_node(payload, host)
                if cookies:
                    sets.append(cookies)
    cookies = merge_cookie_sets(sets)
    if not cookies and set_cookies:
        cookies = from_set_cookie(set_cookies, host)
    return cookies


def payload_cookie_sets(payload, host):
    """HTTP 模式：把响应体里所有像 Cookie 的字段都取出来（cookies / cookie / cookie2 / data.cookies ...）。"""
    sets = []
    if not isinstance(payload, dict):
        return sets

    def is_cookie_key(name):
        text = str(name).strip().lower()
        return text in ("cookies", "cookie", "cookie_string", "cookiestring") or text.startswith("cookie")

    def take(node):
        cookies = normalize_node(node, host)
        if cookies:
            sets.append(cookies)

    for key, value in payload.items():
        if is_cookie_key(key):
            take(value)
        elif str(key).strip().lower() in ("data", "result", "output", "outputs", "json") and isinstance(value, dict):
            for inner, inner_value in value.items():
                if is_cookie_key(inner):
                    take(inner_value)
    return sets


# ------------------------------------------------------------ Cookie 归一化 --
def normalize_cookies(items, host):
    cookies = []
    for item in items:
        if isinstance(item, str):
            piece = item.split(";")[0]
            if "=" not in piece:
                continue
            name, value = piece.split("=", 1)
            cookies.append({"name": name.strip(), "value": value.strip(), "domain": host, "path": "/"})
            continue
        if not isinstance(item, dict):
            continue
        name = item.get("name") or item.get("key") or item.get("Name")
        value = item.get("value") if "value" in item else item.get("Value")
        if not name or value is None:
            continue
        cookie = {
            "name": str(name),
            "value": str(value),
            "domain": str(item.get("domain") or item.get("Domain") or host),
            "path": str(item.get("path") or item.get("Path") or "/"),
        }
        expire = item.get("expires") if "expires" in item else item.get("expiry") or item.get("Expires")
        if expire:
            cookie["expires"] = expire
        cookies.append(cookie)
    return cookies


def from_string(text, host):
    cookies = []
    for piece in str(text).split(";"):
        if "=" not in piece:
            continue
        name, value = piece.split("=", 1)
        name = name.strip()
        if not name:
            continue
        cookies.append({"name": name, "value": value.strip(), "domain": host, "path": "/"})
    return cookies


def from_set_cookie(headers, host):
    cookies = []
    for raw in headers:
        first = raw.split(";")[0]
        if "=" not in first:
            continue
        name, value = first.split("=", 1)
        cookie = {"name": name.strip(), "value": value.strip(), "domain": host, "path": "/"}
        for part in raw.split(";")[1:]:
            part = part.strip()
            if part.lower().startswith("expires="):
                cookie["expires"] = part.split("=", 1)[1]
        cookies.append(cookie)
    return cookies


def filter_cookies(cookies):
    result = []
    for cookie in cookies:
        if COOKIE_NAMES and cookie["name"] not in COOKIE_NAMES:
            continue
        if COOKIE_DOMAINS:
            domain = str(cookie.get("domain") or "")
            if not any(domain.endswith(item.lstrip(".")) for item in COOKIE_DOMAINS):
                continue
        result.append(cookie)
    return result


def expire_at_of(cookies):
    stamps = []
    for cookie in cookies:
        value = cookie.get("expires")
        if isinstance(value, (int, float)) and value > 0:
            stamps.append(float(value))
        elif isinstance(value, str) and value.strip():
            text = value.strip()
            try:
                if text.isdigit():
                    stamps.append(float(text))
                else:
                    stamps.append(datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").timestamp())
            except Exception:
                continue
    if not stamps:
        return None
    return datetime.fromtimestamp(min(stamps)).isoformat(timespec="seconds")


def main():
    account_name = ACCOUNT.get("name") or "-"
    log("影刀流程登录：账号 %s（%s），接入方式 %s"
        % (account_name, ACCOUNT.get("username") or "-", "开放接口" if MODE == "openapi" else "通用 HTTP"))
    if MODE == "openapi":
        cookies = run_openapi()
    else:
        cookies = run_http()

    cookies = filter_cookies(cookies)
    if not cookies:
        fail("影刀流程已执行，但没有解析到 Cookie。请检查「Cookie 路径」配置"
             "（例如 data.cookies 或 data.cookie_string），或让影刀流程直接把 Cookie 返回在响应体 / 输出参数里")

    expire_at = expire_at_of(cookies)
    if not expire_at:
        minutes = int(PARAMS.get("expire_minutes") or 0)
        if minutes:
            expire_at = (datetime.now() + timedelta(minutes=minutes)).isoformat(timespec="seconds")

    sp_sdk.progress(100)
    log("影刀流程登录成功，解析到 %d 个 Cookie" % len(cookies))
    sp_sdk.result(
        ok=True,
        manual=False,
        channel="影刀流程",
        cookies=cookies,
        cookie_count=len(cookies),
        cookie_string="; ".join("%s=%s" % (c["name"], c["value"]) for c in cookies),
        expire_at=expire_at,
        final_url=PLATFORM.get("login_url") or "",
        username=ACCOUNT.get("username") or "",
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
