"""脚本导入 / 导出 / 版本管理 / 影刀脚本转换。

核心思路
--------
影刀（YingDao / ShadowBot）项目导出后是"文件夹 + 流程文件 + Python 代码"的结构，
直接丢到服务器上是无法被调度器识别、也无法接收参数的。平台在导入时做一次"标准化转换"：

1. 解包并剥离外层目录，落盘到 data/packages/<脚本编码>/v<版本>/
2. 自动识别类型与入口：
   - 命中 *.ybot / project.json / flow 相关文件  -> type=yingdao
   - 命中 *.py                                  -> type=python
   - 命中 *.sql                                 -> type=sql
3. 为 python 类脚本注入运行时适配层：
   - sp_sdk.py     ：脚本里 `import sp_sdk` 即可读取参数、注入的店铺账号密码、上报结果
   - _sp_runner.py ：平台统一入口，负责设置工作目录、捕获异常、输出结构化结果标记
4. 生成 manifest.json，描述入口、参数模板、所需凭证、超时等，供调度与执行节点使用。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Credential, Platform, Script, ScriptVersion
from ..security import decrypt_json, decrypt_text

IGNORE_NAMES = {"__pycache__", ".git", ".idea", ".vscode", "node_modules", ".DS_Store"}
IGNORE_SUFFIX = {".pyc", ".pyo", ".log", ".tmp"}
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
TEXT_SUFFIX = {
    ".py", ".txt", ".json", ".md", ".yaml", ".yml", ".ini", ".cfg", ".csv", ".sql",
    ".js", ".ts", ".html", ".css", ".xml", ".bat", ".ps1", ".sh", ".log", ".env",
}

PY_ENTRY_CANDIDATES = [
    "main.py", "flow.py", "__main__.py", "app.py", "run.py", "start.py",
    "流程.py", "主流程.py", "index.py", "entry.py",
]

# 结果标记：执行节点/本机执行器据此从 stdout 抓取结构化结果
RESULT_MARKER = "##SP_RESULT##"
DONE_MARKER = "##SP_DONE##"
PROGRESS_MARKER = "##SP_PROGRESS##"
# 登录态过期标记：scope=cookie（账号 Cookie，平台可自动重登）/ wd（门户 WDK，只能人工更新）
AUTH_MARKER = "##SP_AUTH##"

SDK_FILENAME = "sp_sdk.py"
RUNNER_FILENAME = "_sp_runner.py"
MANIFEST_FILENAME = "manifest.json"


# --------------------------------------------------------------------------- #
# 通用小工具
# --------------------------------------------------------------------------- #
def slugify(text: str, fallback: str = "script") -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = re.sub(r"[^\w\u4e00-\u9fff]+", "_", text, flags=re.UNICODE).strip("_").lower()
    return text or fallback


def unique_code(db: Session, base: str, exclude_id: int | None = None) -> str:
    code = slugify(base)
    if len(code) > 48:
        code = code[:48]
    candidate = code
    index = 2
    while True:
        query = db.query(Script).filter(Script.code == candidate)
        if exclude_id:
            query = query.filter(Script.id != exclude_id)
        if not query.first():
            return candidate
        candidate = f"{code}_{index}"
        index += 1


def unique_code_for(db: Session, model, base: str, column: str = "code", fallback: str = "item") -> str:
    """为任意带唯一编码字段的模型生成不重复编码。"""
    code = (slugify(base)[:48] or fallback)
    candidate = code
    index = 2
    while db.query(model).filter(getattr(model, column) == candidate).first():
        candidate = f"{code}_{index}"
        index += 1
    return candidate


def sub_credentials_brief(db: Session) -> list[dict]:
    """平台账号下的「仓库子账号」简要信息（账号选择器里要能勾选，老管道也在用这些账号）。"""
    items = (
        db.query(Credential)
        .filter(Credential.is_sub.is_(True))
        .order_by(Credential.id.desc())
        .all()
    )
    result = []
    for item in items:
        extra = decrypt_json(item.extra_enc) or {}
        result.append({
            "id": item.id,
            "name": item.name,
            "platform": item.platform or "",
            "shop_name": item.shop_name or "",
            "warehouse": str(extra.get("warehouse") or item.name or ""),
            "parent_id": item.parent_id,
            "login_status": item.login_status or "unknown",
            "cookie_count": item.cookie_count or 0,
            "platform_id": item.platform_id,
        })
    return result


def credentials_brief(db: Session) -> list[dict]:
    """账号简要信息（用于下拉选择，不含敏感字段）。"""
    items = (
        db.query(Credential)
        .filter(Credential.is_sub.isnot(True))
        .order_by(Credential.id.desc())
        .all()
    )
    return [
        {
            "id": item.id,
            "name": item.name,
            "platform": item.platform or "",
            "shop_name": item.shop_name or "",
            "login_status": item.login_status or "unknown",
            "cookie_count": item.cookie_count or 0,
            "platform_id": item.platform_id,
        }
        for item in items
    ]


def safe_rel_path(rel: str) -> str:
    rel = (rel or "").replace("\\", "/").strip("/")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("非法路径")
    return "/".join(parts)


def resolve_in_package(script: Script, rel: str, must_exist: bool = True) -> Path:
    base = Path(script.package_dir or "")
    if not base.exists():
        raise FileNotFoundError("脚本包目录不存在，请重新导入")
    target = (base / safe_rel_path(rel)).resolve()
    if not str(target).startswith(str(base.resolve())):
        raise ValueError("非法路径")
    if must_exist and not target.exists():
        raise FileNotFoundError(f"文件不存在: {rel}")
    return target


def packages_root() -> Path:
    return settings.packages_dir


# --------------------------------------------------------------------------- #
# 注入到脚本包内的运行时文件
# --------------------------------------------------------------------------- #
SDK_SOURCE = '''# -*- coding: utf-8 -*-
"""平台注入的运行时 SDK（自动生成，请勿修改）。

在脚本中直接使用：

    import sp_sdk

    shop = sp_sdk.credential("淘宝主账号")      # 取店铺账号密码
    print(sp_sdk.get("keyword"))                # 取调用参数
    sp_sdk.log("开始抓取")
    sp_sdk.progress(50)                         # 上报进度百分比
    sp_sdk.result(订单数=12, 失败=0)            # 上报结构化结果

集成凭据（在「系统设置 → 集成凭据」里配置一次，全平台与所有脚本共用）：

    sp_sdk.dingtalk().notify_text("取数完成：共 123 条")             # 钉钉群机器人通知
    sp_sdk.dingtalk().sheet_read("workbookId", "Sheet1", "A1:D10")   # 读钉钉在线表格
    sp_sdk.yingdao().run_task(schedule_uuid="...", robot_uuid="...") # 调影刀流程
"""
import json
import os
import sys
import time

__all__ = [
    "PARAMS", "CREDENTIALS", "COOKIES", "CONTEXT", "RESULT",
    "get", "credential", "account", "context", "log", "progress", "report_progress",
    "result", "set_result", "PARAMS_FILE", "COOKIES_FILE",
    "cookies", "cookie_string", "cookie_header", "write_cookies", "session",
    "integrations", "integration", "yingdao", "dingtalk", "notify_dingtalk",
]

PARAMS_FILE = os.environ.get("SP_PARAMS_FILE", "")
COOKIES_FILE = os.environ.get("SP_COOKIES_FILE", "")


def _load_params():
    if PARAMS_FILE and os.path.exists(PARAMS_FILE):
        try:
            with open(PARAMS_FILE, "r", encoding="utf-8") as fh:
                return json.load(fh) or {}
        except Exception:
            pass
    raw = os.environ.get("SP_PARAMS", "")
    if raw:
        try:
            return json.loads(raw)
        except Exception:
            pass
    return {}


PARAMS = _load_params()
CREDENTIALS = PARAMS.get("_credentials", {}) or {}
COOKIES = PARAMS.get("_cookies", {}) or {}
CONTEXT = PARAMS.get("_context", {}) or {}
RESULT = {}


def get(key, default=None):
    """读取调用参数（业务参数与 _context 合并查找）。"""
    if key in PARAMS:
        return PARAMS[key]
    return CONTEXT.get(key, default)


def context(key=None, default=None):
    """读取平台上下文：run_id / script_code / version / triggered_by 等。"""
    return CONTEXT if key is None else CONTEXT.get(key, default)


def credential(name, field=None, default=None):
    """读取店铺账号密码。field 可为 username / password / 其它附加字段。"""
    item = CREDENTIALS.get(name) or {}
    if field is None:
        return item
    return item.get(field, default)


def log(*args):
    print("[SDK]", *args)
    sys.stdout.flush()


def progress(percent):
    """上报执行进度百分比(0-100)。"""
    try:
        percent = max(0, min(100, int(percent)))
    except Exception:
        return
    print("##SP_PROGRESS##" + json.dumps({"percent": percent}))
    sys.stdout.flush()


report_progress = progress


def result(**kwargs):
    """上报结构化执行结果（会随任务记录返回给调用方与通知）。"""
    RESULT.clear()
    RESULT.update(kwargs)
    return RESULT


set_result = result


def _emit():
    if RESULT:
        print("##SP_RESULT##" + json.dumps(RESULT, ensure_ascii=False, default=str))
        sys.stdout.flush()


def sleep(seconds):
    time.sleep(seconds)


# --------------------------------------------------------------------------- #
# 平台账号 Cookie（由「平台账号」中的无头浏览器登录获得）
# --------------------------------------------------------------------------- #
def account(name):
    """取平台账号信息：{username, password, shop_name, cookies, cookie_string, ...}"""
    return CREDENTIALS.get(name) or {}


def cookies(name=None):
    """取指定账号的 Cookie 列表；name 为 None 且只有一个账号时直接返回它的 Cookie。"""
    if name is None:
        if len(COOKIES) == 1:
            return list(next(iter(COOKIES.values())) or [])
        if len(CREDENTIALS) == 1:
            return list((next(iter(CREDENTIALS.values())) or {}).get("cookies") or [])
        return []
    if name in COOKIES:
        return list(COOKIES[name] or [])
    return list((CREDENTIALS.get(name) or {}).get("cookies") or [])


def cookie_string(name=None):
    """取 Cookie 请求头字符串，可直接放进 HTTP 请求的 Cookie 头。"""
    items = cookies(name)
    return "; ".join("%s=%s" % (c.get("name"), c.get("value")) for c in items if c.get("name"))


def cookie_header(name=None):
    """取 requests 兼容的 CookieJar 字典 {name: value}。"""
    return {c.get("name"): c.get("value") for c in cookies(name) if c.get("name")}


def write_cookies(path=None):
    """把全部账号的 Cookie 写成 JSON 文件（默认平台已提供的 cookies.json），返回路径。

    配合 Playwright 使用::

        context.add_cookies(json.load(open(sp_sdk.write_cookies())))
    """
    path = path or COOKIES_FILE or os.path.join(os.getcwd(), "cookies.json")
    directory = os.path.dirname(path)
    if directory and not os.path.exists(directory):
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(COOKIES, fh, ensure_ascii=False, indent=2, default=str)
    return path


def session(name=None, headers=None):
    """返回一个已注入 Cookie 的 requests.Session，用于直接调用取数接口。

        s = sp_sdk.session("淘宝主账号")
        data = s.get("https://xxx/api/orders", params={"page": 1}).json()
    """
    try:
        import requests
    except ImportError:
        raise RuntimeError("运行环境缺少 requests 库，请先 pip install requests")
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    })
    if headers:
        s.headers.update(headers)
    for key, value in cookie_header(name).items():
        s.cookies.set(key, value)
    if name is None and len(CREDENTIALS) == 1:
        name = next(iter(CREDENTIALS))
    info = account(name) if name else {}
    if info.get("cookie_string"):
        s.headers.setdefault("Cookie", info["cookie_string"])
    return s


# --------------------------------------------------------------------------- #
# 集成凭据（系统设置 → 集成凭据）：影刀开放接口 / 钉钉开放平台
# --------------------------------------------------------------------------- #
INTEGRATIONS = PARAMS.get("_integrations", {}) or {}


def integrations():
    """全部集成凭据（已配置的才会出现）：{"yingdao": {...}, "dingtalk": {...}}。"""
    return {key: dict(value) for key, value in INTEGRATIONS.items()}


def integration(key):
    """取某个集成凭据：sp_sdk.integration("dingtalk")。"""
    return dict(INTEGRATIONS.get(key) or {})


class _YingDaoClient:
    """影刀开放接口客户端（凭据取自「系统设置 → 集成凭据」）。

        yd = sp_sdk.yingdao()
        job = yd.run_task(schedule_uuid="任务 uuid", robot_uuid="应用 uuid",
                          params={"订单号": "A001"})       # 起任务并等到结束
        print(job["status"], job["outputs"])
    """

    def __init__(self, config=None):
        self.config = config if config is not None else integration("yingdao")
        self.domain = str(self.config.get("domain") or "https://api.yingdao.com").rstrip("/")
        self.access_key_id = str(self.config.get("access_key_id") or "")
        self.access_key_secret = str(self.config.get("access_key_secret") or "")
        self.timeout = int(self.config.get("timeout") or 60)
        self.poll_interval = float(self.config.get("poll_interval") or 5)
        self._token = ""
        self._token_at = 0.0

    # -- 底层调用 --
    def _call(self, path, payload=None, method="POST", params=None, token="", timeout=None):
        import urllib.error
        import urllib.parse
        import urllib.request

        url = self.domain + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
        data = None
        headers = {}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if token:
            headers["authorization"] = "Bearer %s" % token
        request = urllib.request.Request(url, data=data, method=method.upper())
        for key, value in headers.items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError("影刀接口 %s 返回 HTTP %s：%s" % (path, exc.code, detail[:300]))
        try:
            body = json.loads(text)
        except Exception:
            raise RuntimeError("影刀接口 %s 返回不是 JSON：%s" % (path, text[:300]))
        if isinstance(body, dict) and body.get("code") not in (200, "200", 0, "0"):
            raise RuntimeError("影刀接口 %s 调用失败：%s" % (path, body.get("msg") or body))
        return body

    def token(self, refresh=False):
        """取 accessToken（内存缓存 10 分钟）。"""
        if self._token and not refresh and time.time() - self._token_at < 600:
            return self._token
        body = self._call(
            "/oapi/token/v2/token/create", method="GET", token="",
            params={"accessKeyId": self.access_key_id, "accessKeySecret": self.access_key_secret},
        )
        value = ((body.get("data") or {}).get("accessToken")
                 or (body.get("data") or {}).get("access_token"))
        if not value:
            raise RuntimeError("影刀鉴权没有返回 accessToken：%s" % json.dumps(body, ensure_ascii=False)[:200])
        self._token = str(value)
        self._token_at = time.time()
        return self._token

    # -- 业务封装 --
    @staticmethod
    def _params_of(params):
        if not params:
            return []
        if isinstance(params, dict):
            return [{"name": str(k), "value": "" if v is None else str(v), "type": "str"}
                    for k, v in params.items()]
        return [{"name": str(item.get("name")), "value": str(item.get("value", "")),
                 "type": str(item.get("type") or "str")} for item in params if isinstance(item, dict)]

    def start_task(self, schedule_uuid, robot_uuid="", params=None, run_timeout=0, idempotent=True):
        """启动影刀调度任务，返回 jobUuidList。

        不传 robot_uuid 时不带 scheduleRelaParams：按任务里编排的默认应用与参数执行。
        """
        body = {"scheduleUuid": schedule_uuid}
        if robot_uuid:
            rela = {"robotUuid": robot_uuid, "params": self._params_of(params)}
            if run_timeout:
                rela["runTimeout"] = max(60, int(run_timeout))
            body["scheduleRelaParams"] = [rela]
        if idempotent:
            import uuid as _uuid

            body["idempotentUuid"] = str(_uuid.uuid4())
        payload = self._call("/oapi/dispatch/v2/task/start", body, token=self.token())
        jobs = (payload.get("data") or {}).get("jobUuidList") or []
        if isinstance(jobs, str):
            jobs = [jobs]
        return [str(job) for job in jobs]

    def start_app(self, robot_uuid, params=None, account_name=""):
        """直接启动影刀应用（不经过调度任务），返回 jobUuid。"""
        body = {"accountName": account_name or self.config.get("account_name") or "",
                "robotUuid": robot_uuid, "params": self._params_of(params)}
        payload = self._call("/oapi/dispatch/v2/job/start", body, token=self.token())
        job = (payload.get("data") or {}).get("jobUuid")
        return str(job) if job else ""

    def query_job(self, job_uuid):
        """查询作业状态与输出参数。"""
        payload = self._call("/oapi/dispatch/v2/job/query", {"jobUuid": job_uuid}, token=self.token())
        return payload.get("data") or payload

    @staticmethod
    def job_state(data):
        text = str((data or {}).get("statusName") or (data or {}).get("status") or "")
        if any(word in text for word in ("未完成", "运行中", "执行中", "排队", "等待", "正在", "初始化")):
            return "running"
        if any(word in text for word in ("异常", "失败", "错误", "取消", "终止", "超时")):
            return "failed"
        if any(word in text for word in ("完成", "成功")):
            return "done"
        return "running"

    @staticmethod
    def outputs(data):
        """输出参数列表：[{"name": ..., "value": ...}]。"""
        node = ((data or {}).get("robotParams") or {}).get("outputs")
        if isinstance(node, list):
            return [{"name": str(item.get("name") or ""), "value": item.get("value")}
                    for item in node if isinstance(item, dict)]
        if isinstance(node, dict):
            return [{"name": str(k), "value": v} for k, v in node.items()]
        return []

    @classmethod
    def output_dict(cls, data):
        return {item["name"]: item["value"] for item in cls.outputs(data)}

    def wait_job(self, job_uuid, interval=None, timeout=None):
        """轮询直到作业结束，返回 job/query 的 data；作业异常时抛错。"""
        deadline = time.time() + int(timeout or self.config.get("wait_timeout") or 600)
        step = float(interval or self.poll_interval or 5)
        data = {}
        while time.time() < deadline:
            data = self.query_job(job_uuid)
            state = self.job_state(data)
            if state == "done":
                return data
            if state == "failed":
                raise RuntimeError("影刀作业执行异常：%s" % (data.get("errMsg") or data.get("statusName") or data))
            time.sleep(step)
        raise RuntimeError("影刀作业等待超时（%s）：%s" % (job_uuid, data.get("statusName") or ""))

    def run_task(self, schedule_uuid, robot_uuid="", params=None, run_timeout=0,
                 interval=None, timeout=None):
        """启任务 + 等结束，返回 {"jobs": [...], "status": ..., "outputs": [...], "output": {...}}。"""
        jobs = self.start_task(schedule_uuid, robot_uuid, params, run_timeout=run_timeout)
        if not jobs:
            raise RuntimeError("影刀没有返回 jobUuidList，请检查任务 uuid 与运行参数")
        data = self.wait_job(jobs[0], interval=interval, timeout=timeout)
        return {"jobs": jobs, "status": data.get("statusName"), "data": data,
                "outputs": self.outputs(data), "output": self.output_dict(data)}


class _DingTalkClient:
    """钉钉开放平台客户端（凭据取自「系统设置 → 集成凭据」）。

        dt = sp_sdk.dingtalk()
        dt.notify_text("取数完成：共 123 条")                 # 群机器人通知
        rows = dt.sheet_read("workbookId", "Sheet1", "A1:D10")  # 读在线表格
        dt.sheet_write("workbookId", "Sheet1", "A12", [[1, 2]])  # 回写在线表格
    """

    def __init__(self, config=None):
        self.config = config if config is not None else integration("dingtalk")
        self.base = str(self.config.get("base_url") or "https://api.dingtalk.com").rstrip("/")
        self.oapi = str(self.config.get("oapi_url") or "https://oapi.dingtalk.com").rstrip("/")
        self.timeout = int(self.config.get("timeout") or 30)
        self._token = ""
        self._token_at = 0.0
        self._oapi_token = ""

    # -- 底层调用 --
    def _call(self, base, method, path, params=None, body=None, headers=None, timeout=None):
        import urllib.error
        import urllib.parse
        import urllib.request

        url = path if str(path).startswith("http") else base + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None}
            )
        data = None
        head = dict(headers or {})
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            head.setdefault("Content-Type", "application/json; charset=utf-8")
        request = urllib.request.Request(url, data=data, method=method.upper())
        for key, value in head.items():
            request.add_header(key, str(value))
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError("钉钉接口 %s 返回 HTTP %s：%s" % (path, exc.code, detail[:300]))
        try:
            return json.loads(text)
        except Exception:
            return {"_raw": text}

    def access_token(self, refresh=False):
        """企业内部应用 accessToken（内存缓存 100 分钟）。"""
        if self._token and not refresh and time.time() - self._token_at < 6000:
            return self._token
        body = self._call(self.base, "POST", "/v1.0/oauth2/accessToken",
                          body={"appKey": self.config.get("app_key") or "",
                                "appSecret": self.config.get("app_secret") or ""})
        value = (body or {}).get("accessToken") if isinstance(body, dict) else None
        if not value:
            raise RuntimeError("钉钉取 accessToken 失败：%s" % json.dumps(body, ensure_ascii=False)[:200])
        self._token = str(value)
        self._token_at = time.time()
        return self._token

    def request(self, method, path, params=None, body=None, timeout=None):
        """调用钉钉服务端接口（v1.0 风格，自动带 accessToken）。

            dt.request("POST", "/v1.0/contact/users/me")   # 例：取当前用户
        """
        token = self.access_token()
        return self._call(self.base, method, path, params=params, body=body, timeout=timeout,
                          headers={"x-acs-dingtalk-access-token": token, "authorization": "Bearer %s" % token})

    def oapi_request(self, method, path, params=None, body=None):
        """调用钉钉旧版 oapi 接口（工作通知等），自动带 oapi access_token。"""
        token = self._legacy_token()
        query = dict(params or {})
        query["access_token"] = token
        return self._call(self.oapi, method, path, params=query, body=body)

    def _legacy_token(self):
        if self._oapi_token:
            return self._oapi_token
        body = self._call(self.oapi, "GET", "/gettoken",
                          params={"appkey": self.config.get("app_key") or "",
                                  "appsecret": self.config.get("app_secret") or ""})
        token = (body or {}).get("access_token")
        if not token:
            return self.access_token()
        self._oapi_token = str(token)
        return self._oapi_token

    # -- 群机器人通知 --
    def robot_url(self):
        raw = str(self.config.get("robot_webhook") or "").strip()
        if not raw:
            return ""
        if raw.startswith("http"):
            return raw
        return "%s/robot/send?access_token=%s" % (self.oapi, raw)

    def _robot_params(self):
        secret = str(self.config.get("robot_secret") or "").strip()
        if not secret:
            return {}
        import base64
        import hashlib
        import hmac
        import urllib.parse

        moment = str(int(time.time() * 1000))
        payload = (moment + chr(10) + secret).encode("utf-8")
        digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()
        return {"timestamp": moment, "sign": urllib.parse.quote_plus(base64.b64encode(digest).decode())}

    def notify(self, msgtype, payload, at_all=False, at_user_ids=None):
        """群机器人发消息（msgtype=text/markdown/actionCard/link/feedCard）。"""
        url = self.robot_url()
        if not url:
            raise RuntimeError("没有配置钉钉群机器人 Webhook / access_token")
        body = {"msgtype": msgtype}
        body.update(payload if isinstance(payload, dict) else {})
        if msgtype in ("text", "markdown"):
            at = {"isAtAll": bool(at_all)}
            if at_user_ids:
                at["atUserIds"] = list(at_user_ids)
            body["at"] = at
        result = self._call("", "POST", url, params=self._robot_params(), body=body)
        if isinstance(result, dict) and result.get("errcode") not in (0, "0", None):
            raise RuntimeError("钉钉群消息发送失败：%s" % json.dumps(result, ensure_ascii=False)[:200])
        return result

    def notify_text(self, text, at_all=False, at_user_ids=None):
        """发文本群消息。"""
        return self.notify("text", {"text": {"content": str(text)}}, at_all=at_all, at_user_ids=at_user_ids)

    def notify_markdown(self, title, text, at_all=False):
        """发 Markdown 群消息（标题会显示在消息卡片上）。"""
        return self.notify("markdown", {"markdown": {"title": str(title), "text": str(text)}}, at_all=at_all)

    # -- 工作通知 --
    def send_work_notice(self, content, user_ids=None, agent_id=None, msg_type="text"):
        """发工作通知给企业成员（user_ids 逗号分隔或列表，默认用配置里的「默认接收人」）。"""
        ids = user_ids or self.config.get("default_user_ids") or ""
        if isinstance(ids, (list, tuple)):
            ids = ",".join(str(item) for item in ids)
        if not ids:
            raise RuntimeError("没有指定接收人：请传 user_ids 或在集成凭据里配置「默认接收人」")
        agent = agent_id or self.config.get("agent_id")
        if not agent:
            raise RuntimeError("没有配置 AgentId，无法发工作通知（集成凭据里可补）")
        body = {"agent_id": int(agent), "userid_list": ids,
                "msg": {"msgtype": msg_type, msg_type: {"content": str(content)}}}
        return self.oapi_request("POST", "/topapi/message/corpconversation/asyncsend_v2", body=body)

    # -- 在线表格（电子表格 /v1.0/doc/workbooks）--
    def sheet_list(self, workbook_id, operator_id=""):
        """列出表格里的工作表。workbookId 从钉钉表格 URL 里取。"""
        operator = operator_id or self.config.get("operator_id") or ""
        return self.request("GET", "/v1.0/doc/workbooks/%s/sheets" % workbook_id,
                            params={"operatorId": operator} if operator else None)

    def sheet_read(self, workbook_id, sheet_id, range_address, operator_id=""):
        """读一片单元格区域，返回二维数组 values。sheet_id 可用标题，range 如 A1:D10。"""
        operator = operator_id or self.config.get("operator_id") or ""
        body = self.request(
            "GET",
            "/v1.0/doc/workbooks/%s/sheets/%s/ranges/%s" % (workbook_id, sheet_id, range_address),
            params={"select": "values", "operatorId": operator} if operator else {"select": "values"},
        )
        return (body or {}).get("values") if isinstance(body, dict) else body

    def sheet_write(self, workbook_id, sheet_id, range_address, values, operator_id=""):
        """把二维数组写进单元格区域（返回接口原始响应）。"""
        operator = operator_id or self.config.get("operator_id") or ""
        return self.request(
            "PUT",
            "/v1.0/doc/workbooks/%s/sheets/%s/ranges/%s" % (workbook_id, sheet_id, range_address),
            params={"operatorId": operator} if operator else None,
            body={"values": values},
        )


def yingdao(config=None):
    """影刀开放接口客户端：sp_sdk.yingdao().run_task(...)。"""
    return _YingDaoClient(config)


def dingtalk(config=None):
    """钉钉开放平台客户端：sp_sdk.dingtalk().notify_text(...)。"""
    return _DingTalkClient(config)


def notify_dingtalk(text, title=None, at_all=False):
    """一句话发钉钉群通知（Markdown）：sp_sdk.notify_dingtalk("取数完成", title="每日取数")。"""
    client = _DingTalkClient()
    if title:
        return client.notify_markdown(title, str(text), at_all=at_all)
    return client.notify_text(text, at_all=at_all)
'''

RUNNER_SOURCE = '''# -*- coding: utf-8 -*-
"""平台统一入口（自动生成，请勿修改）。

用法: python _sp_runner.py <原始入口文件>
"""
import json
import os
import runpy
import sys
import traceback

PLATFORM = True


def _boot():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def _emit_done(status, error, result):
    payload = {"status": status, "error": error, "result": result}
    print("##SP_DONE##" + json.dumps(payload, ensure_ascii=False, default=str))
    sys.stdout.flush()


def main():
    _boot()
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(pkg_dir)
    if pkg_dir not in sys.path:
        sys.path.insert(0, pkg_dir)

    entry = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("SP_ENTRY", "")
    if not entry:
        _emit_done("failed", "未指定脚本入口文件", {})
        return 2
    entry_path = entry if os.path.isabs(entry) else os.path.join(pkg_dir, entry)
    if not os.path.exists(entry_path):
        _emit_done("failed", "入口文件不存在: %s" % entry_path, {})
        return 3

    status, error = "success", ""
    try:
        runpy.run_path(entry_path, run_name="__main__")
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code in (None, "") else 1)
        if code:
            status, error = "failed", "脚本以退出码 %s 结束" % code
    except BaseException:
        status = "failed"
        error = traceback.format_exc()[-4000:]
        print(error)
    finally:
        sdk = sys.modules.get("sp_sdk")
        result = {}
        if sdk is not None and getattr(sdk, "RESULT", None):
            result = dict(sdk.RESULT)
            try:
                sdk._emit()
            except Exception:
                print("##SP_RESULT##" + json.dumps(result, ensure_ascii=False, default=str))
        _emit_done(status, error, result)

    return 0 if status == "success" else 1


if __name__ == "__main__":
    sys.exit(main())
'''


def _write_runtime_files(pkg_dir: Path, entry_rel: str, script_type: str, manifest: dict) -> None:
    if script_type in ("python",):
        (pkg_dir / SDK_FILENAME).write_text(SDK_SOURCE, encoding="utf-8")
        (pkg_dir / RUNNER_FILENAME).write_text(RUNNER_SOURCE, encoding="utf-8")
        manifest["runner"] = RUNNER_FILENAME
        manifest["sdk"] = SDK_FILENAME
    if script_type in ("yingdao",) and entry_rel.lower().endswith(".py"):
        # 影刀里的 Python 代码同样可以走统一的运行时适配
        (pkg_dir / SDK_FILENAME).write_text(SDK_SOURCE, encoding="utf-8")
        if not (pkg_dir / RUNNER_FILENAME).exists():
            (pkg_dir / RUNNER_FILENAME).write_text(RUNNER_SOURCE, encoding="utf-8")
        manifest["runner"] = RUNNER_FILENAME
        manifest["sdk"] = SDK_FILENAME
    (pkg_dir / MANIFEST_FILENAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )


# --------------------------------------------------------------------------- #
# 解包 / 识别
# --------------------------------------------------------------------------- #
def _extract_zip_to(content: bytes, target: Path) -> list[str]:
    target.mkdir(parents=True, exist_ok=True)
    names: list[str] = []
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/")
            if info.is_dir():
                continue
            parts = [p for p in name.split("/") if p not in ("", ".")]
            if not parts or ".." in parts:
                continue
            if any(p in IGNORE_NAMES for p in parts):
                continue
            if Path(parts[-1]).suffix.lower() in IGNORE_SUFFIX:
                continue
            dest = target.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
            names.append("/".join(parts))
    # 若压缩包只有一个顶层目录，则把它"提"到根目录，方便识别入口
    entries = [p for p in target.iterdir()]
    if len(entries) == 1 and entries[0].is_dir():
        inner = entries[0]
        moved = []
        for item in list(inner.iterdir()):
            shutil.move(str(item), str(target / item.name))
            moved.append(item.name)
        if moved:
            shutil.rmtree(inner, ignore_errors=True)
            names = ["/".join(n.split("/")[1:]) for n in names if "/" in n]
    return names


def shadowbot_app(pkg_dir: Path) -> dict:
    """识别影刀应用：读取包内 package.json 的 uuid / name。

    影刀 6.x 的客户端命令行按「应用 ID」运行流程（`console task run --app-id <uuid>`），
    所以拿到 uuid 就能直接把这个流程交给影刀客户端执行。
    """
    root = Path(pkg_dir or "")
    if not root.exists():
        return {}
    for path in sorted(root.rglob("package.json")):
        if any(part in IGNORE_NAMES for part in path.parts):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict) and data.get("uuid"):
            return {
                "app_id": str(data["uuid"]).strip(),
                "app_name": str(data.get("name") or "").strip(),
                "file": path.relative_to(root).as_posix(),
            }
    return {}


def detect_package(pkg_dir: Path, preferred_entry: str = "") -> dict:
    """识别脚本类型与入口文件。"""
    files: list[str] = []
    for path in pkg_dir.rglob("*"):
        if path.is_file():
            rel = path.relative_to(pkg_dir).as_posix()
            if any(part in IGNORE_NAMES for part in rel.split("/")):
                continue
            files.append(rel)

    lower_map = {f.lower(): f for f in files}
    ybot = sorted(f for f in files if f.lower().endswith((".ybot", ".bot", ".flow")))
    pys = sorted(f for f in files if f.lower().endswith(".py") and Path(f).name not in (SDK_FILENAME, RUNNER_FILENAME))
    sqls = sorted(f for f in files if f.lower().endswith(".sql"))

    script_type = "python"
    entry = ""
    detected_by = ""

    if preferred_entry and preferred_entry.lower() in lower_map:
        entry = lower_map[preferred_entry.lower()]
        detected_by = "手工指定"
    if not entry and ybot:
        entry = ybot[0]
        detected_by = "检测到影刀流程文件"
    if not entry:
        for candidate in PY_ENTRY_CANDIDATES:
            if candidate.lower() in lower_map:
                entry = lower_map[candidate.lower()]
                detected_by = "命中常见入口文件名"
                break
    if not entry and pys:
        entry = pys[0]
        detected_by = "取第一个 Python 文件"
    if not entry and sqls:
        entry = sqls[0]
        detected_by = "取第一个 SQL 文件"

    if ybot and (entry.lower().endswith((".ybot", ".bot", ".flow"))):
        script_type = "yingdao"
    elif entry.lower().endswith(".sql"):
        script_type = "sql"
    else:
        script_type = "python"

    return {
        "type": script_type,
        "entrypoint": entry,
        "detected_by": detected_by,
        "files": files,
        "file_count": len(files),
        "has_ybot": bool(ybot),
        "python_files": pys[:50],
    }


# --------------------------------------------------------------------------- #
# 导入
# --------------------------------------------------------------------------- #
def import_package(
    db: Session,
    *,
    filename: str,
    content: bytes,
    name: str = "",
    code: str = "",
    category: str = "默认分组",
    description: str = "",
    tags: list[str] | None = None,
    entrypoint: str = "",
    script_type: str = "",
    params_template: dict | None = None,
    required_credentials: list[str] | None = None,
    worker_tags: list[str] | None = None,
    timeout_seconds: int | None = None,
    concurrency_limit: int | None = None,
    sql_text: str = "",
    datasource_id: int | None = None,
    note: str = "",
    username: str = "",
    script: Script | None = None,
) -> tuple[Script, dict]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("文件超过 200MB 上限")
    suffix = Path(filename).suffix.lower()
    display_name = (name or Path(filename).stem or "未命名脚本").strip()

    if script is None:
        script = Script(
            code=unique_code(db, code or display_name),
            name=display_name,
            created_by=username,
        )
        db.add(script)
        db.flush()
        version = 1
    else:
        version = (script.version or 1) + 1
        if name:
            script.name = display_name

    pkg_dir = packages_root() / script.code / f"v{version}"
    if pkg_dir.exists():
        shutil.rmtree(pkg_dir, ignore_errors=True)
    pkg_dir.mkdir(parents=True, exist_ok=True)

    if suffix == ".zip":
        _extract_zip_to(content, pkg_dir)
    elif suffix in (".sql",):
        (pkg_dir / (Path(filename).name or "query.sql")).write_bytes(content)
    else:
        (pkg_dir / (Path(filename).name or "main.py")).write_bytes(content)

    detected = detect_package(pkg_dir, entrypoint)
    final_type = script_type or detected["type"]
    final_entry = entrypoint or detected["entrypoint"]
    if final_type == "sql":
        final_entry = final_entry or detected["entrypoint"]

    manifest = {
        "platform": "script-platform",
        "schema": 1,
        "code": script.code,
        "name": display_name,
        "version": version,
        "type": final_type,
        "entry": final_entry,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "source_filename": filename,
        "detected": {"by": detected["detected_by"], "file_count": detected["file_count"]},
        "python_exe": "",
        "timeout_seconds": timeout_seconds or settings.default_timeout,
    }
    if final_type != "sql":
        _write_runtime_files(pkg_dir, final_entry, final_type, manifest)

    script.type = final_type
    script.entrypoint = final_entry
    script.package_dir = str(pkg_dir)
    script.version = version
    script.category = category or script.category or "默认分组"
    script.description = description or script.description or ""
    script.tags = tags if tags is not None else (script.tags or [])
    script.params_template = params_template if params_template is not None else (script.params_template or {})
    script.required_credentials = (
        required_credentials if required_credentials is not None else (script.required_credentials or [])
    )
    script.worker_tags = worker_tags if worker_tags is not None else (script.worker_tags or [])
    script.timeout_seconds = timeout_seconds or script.timeout_seconds or settings.default_timeout
    script.concurrency_limit = concurrency_limit if concurrency_limit is not None else (script.concurrency_limit or 0)
    script.source_filename = filename
    if final_type == "sql":
        from_file = _read_text(pkg_dir / final_entry) if final_entry else ""
        script.sql_text = sql_text or from_file
        script.datasource_id = datasource_id or script.datasource_id

    db.add(
        ScriptVersion(
            script_id=script.id,
            version=version,
            package_dir=str(pkg_dir),
            note=note or f"导入 {filename}",
            source_filename=filename,
            created_by=username,
        )
    )
    db.commit()
    db.refresh(script)

    return script, {
        "detected": detected,
        "package_dir": str(pkg_dir),
        "type": final_type,
        "entrypoint": final_entry,
        "version": version,
    }


def _read_text(path: Path, limit: int = 400_000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[:limit]
    except Exception:
        return ""


# --------------------------------------------------------------------------- #
# 文件管理
# --------------------------------------------------------------------------- #
def list_files(script: Script) -> list[dict]:
    base = Path(script.package_dir or "")
    if not base.exists():
        return []
    result: list[dict] = []
    for path in sorted(base.rglob("*")):
        rel = path.relative_to(base).as_posix()
        if any(part in IGNORE_NAMES for part in rel.split("/")):
            continue
        if path.is_dir():
            result.append({"path": rel, "name": path.name, "dir": True, "size": 0})
        else:
            suffix = path.suffix.lower()
            result.append(
                {
                    "path": rel,
                    "name": path.name,
                    "dir": False,
                    "size": path.stat().st_size,
                    "editable": suffix in TEXT_SUFFIX,
                    "generated": path.name in (SDK_FILENAME, RUNNER_FILENAME, MANIFEST_FILENAME),
                    "is_entry": rel == (script.entrypoint or ""),
                }
            )
    return result


def read_file(script: Script, rel: str) -> dict:
    path = resolve_in_package(script, rel)
    if path.is_dir():
        raise ValueError("目标是目录")
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("文件过大，无法在线预览（>2MB）")
    try:
        content = path.read_text(encoding="utf-8")
        binary = False
    except UnicodeDecodeError:
        content = f"<二进制文件，{path.stat().st_size} 字节>"
        binary = True
    return {"path": rel, "content": content, "binary": binary, "size": path.stat().st_size}


def write_file(script: Script, rel: str, content: str) -> dict:
    path = resolve_in_package(script, rel, must_exist=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {"path": rel, "size": path.stat().st_size}


def delete_path(script: Script, rel: str) -> None:
    path = resolve_in_package(script, rel)
    if path.name in (SDK_FILENAME, RUNNER_FILENAME, MANIFEST_FILENAME):
        raise ValueError("平台生成文件不可删除")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def rebase_manifest(script: Script) -> dict:
    """按当前设置重建 manifest（重新转换）。"""
    base = Path(script.package_dir or "")
    manifest_path = base / MANIFEST_FILENAME
    manifest = {}
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}
    detected = detect_package(base, script.entrypoint)
    manifest.update(
        {
            "platform": "script-platform",
            "schema": 1,
            "code": script.code,
            "name": script.name,
            "version": script.version,
            "type": script.type,
            "entry": script.entrypoint or detected["entrypoint"],
            "timeout_seconds": script.timeout_seconds,
            "params_template": script.params_template or {},
            "required_credentials": script.required_credentials or [],
            "regenerated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "detected": {"by": detected["detected_by"], "file_count": detected["file_count"]},
        }
    )
    if script.type != "sql":
        _write_runtime_files(base, manifest["entry"], script.type, manifest)
    else:
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def sync_runtime_files(db: Session) -> int:
    """把各脚本包里的注入文件（sp_sdk.py / _sp_runner.py）刷成当前平台版本。

    平台升级后（例如 SDK 新增集成凭据客户端、runner 协议变化），已导入的脚本无需重新导入即可用上新能力。
    """
    updated = 0
    for script in db.query(Script).filter(Script.type == "python").all():
        if not script.package_dir:
            continue
        pkg_dir = Path(script.package_dir)
        if not pkg_dir.exists():
            continue
        for name, source in ((SDK_FILENAME, SDK_SOURCE), (RUNNER_FILENAME, RUNNER_SOURCE)):
            target = pkg_dir / name
            try:
                if not target.exists() or target.read_text(encoding="utf-8") != source:
                    target.write_text(source, encoding="utf-8")
                    updated += 1
            except Exception:
                continue
    return updated


def read_manifest(script: Script) -> dict:
    base = Path(script.package_dir or "")
    manifest_path = base / MANIFEST_FILENAME
    if manifest_path.exists():
        try:
            return json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


# --------------------------------------------------------------------------- #
# 导出
# --------------------------------------------------------------------------- #
EXPORT_README = """# {name}（{code}） v{version}

由脚本运行平台导出，可直接在平台「脚本管理 → 导入脚本」中重新导入。

- 类型：{type}
- 入口：{entry}
- 超时：{timeout} 秒

## 调用参数模板

```json
{params}
```

## 所需店铺账号（凭证库中维护）

{credentials}

## 在脚本中读取参数

```python
import sp_sdk
keyword = sp_sdk.get("keyword")
account = sp_sdk.credential("凭证名称")        # {{'username': 'xx', 'password': 'xx'}}
sp_sdk.result(订单数=10)
```
"""


def export_zip(script: Script) -> bytes:
    base = Path(script.package_dir or "")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        if base.exists():
            for path in sorted(base.rglob("*")):
                rel = path.relative_to(base).as_posix()
                if path.is_dir():
                    continue
                if any(part in IGNORE_NAMES for part in rel.split("/")):
                    continue
                if path.suffix.lower() in IGNORE_SUFFIX:
                    continue
                archive.write(path, f"{script.code}/{rel}")
        readme = EXPORT_README.format(
            name=script.name,
            code=script.code,
            version=script.version,
            type=script.type,
            entry=script.entrypoint or "-",
            timeout=script.timeout_seconds,
            params=json.dumps(script.params_template or {}, ensure_ascii=False, indent=2),
            credentials="\n".join(f"- {c}" for c in (script.required_credentials or [])) or "（无）",
        )
        archive.writestr(f"{script.code}/README_导入说明.md", readme)
        archive.writestr(
            f"{script.code}/params.example.json",
            json.dumps(script.params_template or {}, ensure_ascii=False, indent=2),
        )
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# 运行参数解析（凭证引用替换）
# --------------------------------------------------------------------------- #
CRED_PATTERN = re.compile(r"\{\{\s*cred(?:ential)?\s*:\s*([^}.]+?)(?:\.([A-Za-z0-9_]+))?\s*\}\}")

# 管道「使用平台账号」也可直接引用 Cookie 存储表（cookie_store）里的一行：
# {{cookieref:cookie_store|平台名称|店铺名称|子店铺名称}}
COOKIREF_PATTERN = re.compile(r"\{\{\s*cookie(?:ref)?\s*:\s*(.+?)\s*\}\}")

# 运行参数里可以直接写平台账号名称的键（如示例脚本的 account 参数），
# 这些参数同样会被当作「需要的店铺账号」：运行前预检 Cookie、运行时注入 Cookie。
CRED_PARAM_KEYS = ("_account", "account", "credential", "credential_name")


def credential_names_in_params(params: dict | None) -> list[str]:
    """从任务参数里取出直接书写的账号名称（含 {{cred:名称}} 引用形式）。

    Cookie 存储表引用（{{cookieref:...}} / cookie_store|...）不是平台账号，跳过。
    """
    names: list[str] = []
    for key in CRED_PARAM_KEYS:
        value = (params or {}).get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        stripped = value.strip()
        if stripped.startswith("cookie_store|") or COOKIREF_PATTERN.fullmatch(stripped):
            continue
        matched = CRED_PATTERN.fullmatch(stripped)
        names.append((matched.group(1) if matched else stripped).strip())
    return [name for name in dict.fromkeys(names) if name]


def supplier_no_of_warehouse(db: Session, warehouse: str) -> str:
    """按仓库名找「供应商编码」：取同仓仓库子账号上配置的 supplier_no（没有则回退 warehouse_code）。

    仓库（供应商）编码是逐仓不同的业务号 —— 例如电商平台A营销活动接口的 supplierNo，
    商家仓 / 寄售仓 / 严选商家仓寄售 各一个；Cookie 存储表里没有这一列时靠它对上。
    """
    name = str(warehouse or "").strip()
    if not name:
        return ""
    for cred in db.query(Credential).filter(Credential.is_sub.is_(True)).all():
        extra = decrypt_json(cred.extra_enc) or {}
        local = str(extra.get("warehouse") or "").strip()
        tail = str(cred.name or "").split("-")[-1].strip()
        if name in (local, tail):
            return str(extra.get("supplier_no") or extra.get("warehouse_code") or "").strip()
    return ""


def cookie_account_payload(db: Session, ref: str) -> dict:
    """把 Cookie 存储表引用解析成运行期账号载荷（取该行的 Cookie）。"""
    from . import cookie_sink, integrations

    parsed = cookie_sink.parse_ref(ref)
    if not parsed:
        return {}
    try:
        cfg = integrations.get(db, integrations.KEY_COOKIE)
        cookie_string = cookie_sink.read_cookie(
            db, cfg, parsed["platform_name"], parsed["shop_name"], parsed["sub_shop_name"]
        )
    except Exception as exc:  # 读取失败按「无 Cookie」处理，交由运行期报错
        print(f"[cookie] 读取账号 Cookie 失败：{exc}")
        cookie_string = ""
    cookies = []
    for piece in str(cookie_string or "").split(";"):
        piece = piece.strip()
        if not piece or "=" not in piece:
            continue
        name, _, value = piece.partition("=")
        name = name.strip()
        if name:
            cookies.append({"name": name, "value": value.strip(), "domain": "", "path": "/"})
    row = {}
    try:
        # 存储表里的整行（子店铺名称、平台名称、店铺编码、供应商号…）：自定义列可直接绑定
        row = cookie_sink.read_row(db, cfg, parsed["platform_name"], parsed["shop_name"],
                                   parsed["sub_shop_name"])
    except Exception as exc:
        print(f"[cookie] 读取账号整行失败：{exc}")
    sub = parsed["sub_shop_name"]
    label = cookie_sink.account_label(parsed["platform_name"], parsed["shop_name"], sub)
    payload = {
        "id": 0,
        "name": label,
        "platform": parsed["platform_name"],
        "platform_name": parsed["platform_name"],
        # 该账号就是某个「子店铺 / 仓库」时，店铺名称直接取子店铺名称
        "shop_name": sub or parsed["shop_name"],
        "ptzh_shop_name": parsed["shop_name"],
        "sub_shop_name": sub,
        "sub_account_name": sub,
        "login_status": "valid" if cookies else "unknown",
        "cookies": cookies,
        "cookie_count": len(cookies),
        "cookie_string": cookie_string,
    }
    # 存储表的其它列（店铺编码 / 供应商号 / 仓库…）一并带进载荷：占位符 {{字段名}} 可直接引用，
    # 上面已定的字段优先，不被表里的同名列覆盖。
    for key, value in row.items():
        if key not in payload and isinstance(value, (str, int, float, bool)):
            payload[key] = value
    # 供应商编码（逐仓不同）：优先取存储表里显式写的，其次 custom_parameter_2，最后用同仓子账号上配的
    supplier_no = (str(row.get("supplier_no") or "").strip()
                   or str(row.get("custom_parameter_2") or "").strip()
                   or supplier_no_of_warehouse(db, sub))
    payload["supplier_no"] = supplier_no
    payload["warehouse"] = sub
    return payload


def credential_payload(credential: Credential, db: Session | None = None) -> dict:
    """账号运行期载荷：账号密码 + 无头登录得到的 Cookie。

    平台把 Cookie 来源配成 ``cookie_store`` 时（同一登录共用一份 Cookie 的平台，如广告平台B），
    运行时直接读「Cookie 落库」存储表里的最新一行，不再用账号自己那份 —— 运维只维护表即可。
    """
    data = {
        "id": credential.id,
        "name": credential.name,
        "platform_id": credential.platform_id,
        "platform": credential.platform,
        "shop_name": credential.shop_name,
        "username": credential.username,
        "password": decrypt_text(credential.password_enc),
        "login_status": credential.login_status or "unknown",
        "cookie_count": credential.cookie_count or 0,
        "cookie_updated_at": (
            credential.cookie_updated_at.strftime("%Y-%m-%d %H:%M:%S") if credential.cookie_updated_at else ""
        ),
    }
    extra = decrypt_json(credential.extra_enc)
    data.update(extra)
    # 仓库子账号：仓库名由登录抓取时写入 extra.warehouse
    if credential.is_sub:
        warehouse = str(extra.get("warehouse") or credential.shop_name or credential.name or "")
        # 子店铺账号：店铺名称直接就是子店铺（仓库）名称 —— 取数入库的「店铺名称」字段读它
        data["shop_name"] = warehouse
        data["ptzh_shop_name"] = credential.shop_name or ""
        data["warehouse"] = warehouse
        data["warehouse_code"] = str(extra.get("warehouse_code") or "")
        data["sub_account"] = warehouse
        data["sub_account_name"] = warehouse
        data["sub_shop_name"] = warehouse
    else:
        data["ptzh_shop_name"] = credential.shop_name or credential.name or ""
        data["warehouse"] = ""
        data["warehouse_code"] = ""
        data["sub_account"] = ""
        data["sub_account_name"] = ""
        data["sub_shop_name"] = ""
    cookies = _cookies_of(credential)
    data["cookie_source"] = "local"
    shared = _shared_cookies_of(db, credential)
    if shared:
        cookies = shared
        data["cookie_source"] = "cookie_store"
    data["cookies"] = cookies
    data["cookie_string"] = "; ".join(f"{c.get('name')}={c.get('value')}" for c in cookies)
    return data


def _shared_cookies_of(db: Session | None, credential: Credential) -> list[dict]:
    """平台配了「Cookie 来源 = Cookie 存储表」时，取表里该平台最新一行的 Cookie。"""
    if db is None or not credential.platform_id:
        return []
    platform = db.get(Platform, credential.platform_id)
    if platform is None or str(platform.cookie_source or "local") != "cookie_store":
        return []
    from . import cookie_sink, integrations

    config = integrations.get(db, integrations.KEY_COOKIE)
    raw = cookie_sink.read_platform_cookie(db, config, platform.name or credential.platform or "")
    if not raw:
        return []
    cookies = []
    for name, value in cookie_sink.cookie_pairs(raw):
        if name:
            cookies.append({"name": name, "value": value, "domain": "", "path": "/"})
    if cookies:
        print(f"[cookie] 账号「{credential.name}」使用 Cookie 存储表里的最新一份（{len(cookies)} 个键）")
    return cookies


def _cookies_of(credential: Credential) -> list[dict]:
    if not credential.cookie_enc:
        return []
    from ..security import decrypt_json as _dj

    value = _dj(credential.cookie_enc)
    return value if isinstance(value, list) else []


def resolve_params(db: Session, script: Script, params: dict | None) -> tuple[dict, dict, list[str]]:
    """把参数里的 {{cred:名称}} 引用替换为真实账号密码，并注入 _context / _credentials。

    登录 / 检测任务通过参数里的 `_login_account_id` / `_check_account_id` 指定账号，
    密码与 Cookie 只在执行时注入，不会写入数据库。
    """
    raw = dict(params or {})
    used: dict[str, dict] = {}
    missing: list[str] = []

    def load_credential(name: str) -> dict:
        name = name.strip()
        if name in used:
            return used[name]
        item = db.query(Credential).filter(Credential.name == name, Credential.enabled.is_(True)).first()
        if not item:
            missing.append(name)
            payload: dict = {}
        else:
            payload = credential_payload(item, db)
            item.last_used_at = datetime.now()
        used[name] = payload
        return payload

    def resolve_value(value):
        if isinstance(value, str):
            def _replace(match: re.Match) -> str:
                payload = load_credential(match.group(1))
                field = match.group(2)
                if field:
                    return str(payload.get(field, ""))
                return json.dumps(payload, ensure_ascii=False)

            stripped = value.strip()
            if CRED_PATTERN.fullmatch(stripped):
                # 整串就是一个凭证引用时保留原始类型
                payload = load_credential(CRED_PATTERN.fullmatch(stripped).group(1))
                return payload
            return CRED_PATTERN.sub(_replace, value)
        if isinstance(value, dict):
            return {k: resolve_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [resolve_value(v) for v in value]
        return value

    resolved = {k: resolve_value(v) for k, v in raw.items() if not k.startswith("_")}

    for name in script.required_credentials or []:
        load_credential(name)

    # 参数里直接写的账号名（如示例脚本的 account 参数）同样注入，方便一个脚本复用到多个店铺
    for name in credential_names_in_params(raw):
        load_credential(name)

    # 取数管道：配置整体透传，并把所选账号（平台账号或 Cookie 存储表引用）注入到配置里
    pipeline_config = raw.get("_pipeline")
    if isinstance(pipeline_config, dict):
        resolved["_pipeline"] = json.loads(json.dumps(pipeline_config, ensure_ascii=False, default=str))
        account_ref = raw.get("_account") or (pipeline_config.get("request") or {}).get("account") or ""
        account_name = ""
        cookie_ref = ""
        if isinstance(account_ref, str):
            stripped = account_ref.strip()
            ref_match = COOKIREF_PATTERN.fullmatch(stripped)
            if ref_match:
                cookie_ref = ref_match.group(1).strip()
            elif stripped.startswith("cookie_store|"):
                cookie_ref = stripped
            else:
                matched = CRED_PATTERN.fullmatch(stripped)
                account_name = (matched.group(1) if matched else stripped).strip()
        if cookie_ref:
            payload = cookie_account_payload(db, cookie_ref)
            if payload:
                resolved["_account"] = payload
                resolved["_pipeline"]["_account"] = payload
                used["__cookie_ref"] = payload
        elif account_name:
            payload = load_credential(account_name)
            if payload:
                resolved["_account"] = payload
                resolved["_pipeline"]["_account"] = payload
                used[f"__account_{account_name}"] = payload

    # 在线表（钉钉）凭证：从 online_table.account 解析并注入到 _pipeline.online_table._account
    _pl = resolved.get("_pipeline")
    if isinstance(_pl, dict) and isinstance(_pl.get("online_table"), dict):
        _dt_ref = _pl["online_table"].get("account") or ""
        if isinstance(_dt_ref, str) and _dt_ref.strip():
            _dt_match = CRED_PATTERN.fullmatch(_dt_ref.strip())
            _dt_name = (_dt_match.group(1) if _dt_match else _dt_ref).strip()
            if _dt_name:
                _dt_payload = load_credential(_dt_name)
                if _dt_payload:
                    _pl["online_table"]["_account"] = _dt_payload
                    used[f"__dt_{_dt_name}"] = _dt_payload

    # 影刀开放接口：accessKeySecret 落库时是密文，这里在执行前解密注入（与账号密码同一时机）；
    # 平台没填 AppKey/Secret 时，回落到「系统设置 → 集成凭据」里的全局影刀凭据。
    api_config = resolved.get("api")
    if isinstance(api_config, dict) and (
        api_config.get("access_key_secret_enc")
        or api_config.get("access_key_id")
        or api_config.get("schedule_uuid")
        or str(api_config.get("mode") or "") == "openapi"
    ):
        from .integrations import yingdao_config
        from .yingdao_login_source import effective_api

        resolved["api"] = effective_api(api_config, yingdao_config(db))

    # 集成凭据（影刀 / 钉钉）：脚本里通过 sp_sdk.dingtalk() / sp_sdk.yingdao() 使用，仅运行期存在
    from . import integrations as _integrations

    integration_payload = _integrations.for_scripts(db)
    if integration_payload:
        resolved["_integrations"] = integration_payload

    # 登录 / 检测任务：注入账号（含密码，仅运行期存在）与 Cookie
    login_id = raw.get("_login_account_id") or raw.get("_check_account_id")
    if login_id:
        account = db.get(Credential, int(login_id))
        if account is None:
            missing.append(f"账号#{login_id}")
        else:
            payload = credential_payload(account, db)
            resolved["account"] = {
                "id": payload["id"],
                "name": payload["name"],
                "username": payload["username"],
                "password": payload["password"],
                "shop_name": payload["shop_name"],
                "platform": payload["platform"],
                "extra": decrypt_json(account.extra_enc),
            }
            if raw.get("_check_account_id"):
                resolved["cookies"] = payload["cookies"]
                resolved["cookie_string"] = payload["cookie_string"]
            used[f"__account_{account.name}"] = payload

    resolved["_credentials"] = {k: v for k, v in used.items() if not k.startswith("__account_")}
    resolved["_cookies"] = {
        name: payload.get("cookies") for name, payload in used.items() if payload.get("cookies")
    }
    resolved["_context"] = {
        "run_id": None,  # 由执行器补充
        "script_id": script.id,
        "script_code": script.code,
        "script_name": script.name,
        "version": script.version,
        "triggered_by": "",
        "trigger_type": "",
    }
    if missing:
        resolved["_missing_credentials"] = missing
    return resolved, used, missing
