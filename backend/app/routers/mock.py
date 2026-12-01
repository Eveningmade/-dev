"""平台内置的模拟站点：用于演示与自测「无头浏览器登录 → 保存 Cookie → 带 Cookie 取数」全流程。

- /mock/login      登录页（含 #username / #password / #login-btn）
- /mock/home       登录后页面（含 #user-info），未登录会跳转回登录页
- /mock/api/check  登录态检测接口，返回 {"login": true/false}
- /mock/api/orders 取数接口，需携带 Cookie
- /mock/yingdao/login                    模拟「影刀登录流程」的通用 HTTP 接口
- /mock/yingdao/oapi/token/v2/token/create     模拟影刀开放接口：取 accessToken
- /mock/yingdao/oapi/dispatch/v2/task/start    模拟影刀开放接口：启动任务（返回 jobUuidList）
- /mock/yingdao/oapi/dispatch/v2/job/start     模拟影刀开放接口：直接启动应用
- /mock/yingdao/oapi/dispatch/v2/job/query     模拟影刀开放接口：查询状态与输出参数

任何用户名 + 密码 123456 即可登录成功。
"""
from __future__ import annotations

import random
import time
from datetime import date, timedelta

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

router = APIRouter(prefix="/mock", tags=["演示站点"])

COOKIE_SESSION = "MOCK_SESSION"
COOKIE_SHOP = "MOCK_SHOP"
DEMO_PASSWORD = "123456"
SESSION_TTL = 8 * 3600
_SIGN_KEY = b"mock-site-sign-key"

# ---- 模拟影刀开放接口：任务 / 作业状态 ----
YD_MOCK_TOKEN = "mock-access-token"
YD_JOB_POLL_RUNNING = 1  # 前 N 次查询返回「运行中」，之后返回「完成」
_yd_jobs: dict[str, dict] = {}
_yd_seq = {"n": 0}


def _sign(payload: str) -> str:
    import base64
    import hashlib
    import hmac

    digest = hmac.new(_SIGN_KEY, payload.encode("utf-8"), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode().rstrip("=")


def _make_token(username: str, shop: str) -> str:
    """无状态签名令牌：服务重启后依然有效，便于演示与自测。"""
    import base64

    payload = f"{username}|{shop}|{int(time.time()) + SESSION_TTL}"
    raw = base64.urlsafe_b64encode(payload.encode("utf-8")).decode().rstrip("=")
    return f"{raw}.{_sign(payload)}"


def _parse_token(token: str) -> dict | None:
    import base64

    if not token or "." not in token:
        return None
    raw, signature = token.rsplit(".", 1)
    try:
        payload = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8")
    except Exception:
        return None
    if _sign(payload) != signature:
        return None
    parts = payload.split("|")
    if len(parts) != 3:
        return None
    if int(parts[2]) < time.time():
        return None
    return {"username": parts[0], "shop": parts[1]}


def _session_of(request: Request) -> dict | None:
    return _parse_token(request.cookies.get(COOKIE_SESSION, ""))


LOGIN_PAGE = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>模拟平台 - 登录</title>
<style>
 body{font-family:"Microsoft YaHei",sans-serif;background:#f4f5f7;display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
 .box{background:#fff;padding:32px 34px;border-radius:12px;box-shadow:0 12px 32px rgba(0,0,0,.12);width:340px}
 h1{font-size:18px;margin:0 0 4px}p.tip{font-size:12px;color:#888;margin:0 0 20px}
 label{display:block;font-size:12.5px;color:#555;margin-bottom:6px}
 input{width:100%;padding:9px 11px;border:1px solid #d9dce1;border-radius:8px;margin-bottom:14px;box-sizing:border-box}
 button{width:100%;padding:10px;border:0;border-radius:8px;background:#4f7cff;color:#fff;font-size:14px;cursor:pointer}
 .err{background:#fdeeee;color:#c0392b;font-size:12.5px;padding:8px 10px;border-radius:8px;margin-bottom:14px}
</style></head><body>
<form class="box" method="post" action="/mock/login">
  <h1>模拟店铺后台</h1>
  <p class="tip">演示用登录页 · 任意账号 + 密码 123456</p>
  %ERROR%
  <label>账号</label><input id="username" name="username" autocomplete="off">
  <label>密码</label><input id="password" name="password" type="password" autocomplete="off">
  <button id="login-btn" type="submit">登 录</button>
</form></body></html>"""


@router.get("/login", response_class=HTMLResponse)
def login_page(error: int = 0):
    banner = '<div class="err">账号或密码错误，请重试</div>' if error else ""
    return HTMLResponse(LOGIN_PAGE.replace("%ERROR%", banner))


@router.post("/login")
def do_login(request: Request, username: str = Form(""), password: str = Form("")):
    username = (username or "").strip()
    if not username or password != DEMO_PASSWORD:
        return RedirectResponse("/mock/login?error=1", status_code=302)
    token = _make_token(username, username)
    response = RedirectResponse("/mock/home", status_code=302)
    response.set_cookie(COOKIE_SESSION, token, max_age=SESSION_TTL, httponly=True, path="/")
    response.set_cookie(COOKIE_SHOP, username, max_age=SESSION_TTL, path="/")
    return response


@router.get("/home", response_class=HTMLResponse)
def home(request: Request):
    session = _session_of(request)
    if not session:
        return RedirectResponse("/mock/login", status_code=302)
    return HTMLResponse(f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>模拟平台 - 首页</title></head>
<body style="font-family:'Microsoft YaHei',sans-serif;padding:40px">
  <h1>模拟店铺后台</h1>
  <div id="user-info">当前登录：{session['username']}（店铺 {session['shop']}）</div>
  <p>这是一个用于验证「无头浏览器登录 + Cookie 复用」的演示页面。</p>
  <button onclick="location.href='/mock/api/orders'">查看取数接口</button>
</body></html>""")


@router.post("/yingdao/login")
async def yingdao_login(request: Request):
    """模拟「影刀登录流程」的 HTTP 接口：返回登录后的 Cookie。

    真实环境里这里换成公司已有的影刀流程调用地址即可（返回结构保持一致或改配置路径）。
    请求体里带 `delay` 时可让这个「流程」慢几秒，用于自检「链路进行中取数任务排队等待」这类时序场景。
    """
    import asyncio

    try:
        payload = await request.json()
    except Exception:
        payload = {}
    try:
        delay = min(30.0, float(payload.get("delay") or 0))
    except (TypeError, ValueError):
        delay = 0.0
    if delay > 0:
        await asyncio.sleep(delay)
    username = str(payload.get("username") or payload.get("user") or "").strip()
    password = str(payload.get("password") or "")
    shop = str(payload.get("shop") or payload.get("shop_name") or username or "").strip()
    if not username:
        return JSONResponse({"code": 400, "message": "缺少账号参数"}, status_code=200)
    if password != DEMO_PASSWORD:
        return JSONResponse({"code": 401, "message": "账号或密码错误（影刀流程登录失败）"}, status_code=200)
    token = _make_token(username, shop or username)
    cookie = {"name": COOKIE_SESSION, "value": token, "domain": "127.0.0.1", "path": "/"}
    return JSONResponse(
        {
            "code": 0,
            "message": "ok",
            "data": {
                "shop": shop or username,
                "cookies": [cookie],
                "cookie_string": f"{COOKIE_SESSION}={token}",
                "expires_in": SESSION_TTL,
            },
        },
        status_code=200,
    )


# --------------------------------------------------------------------------- #
# 模拟影刀开放接口（oapi）：用于自检「影刀流程登录通道 · 开放接口模式」
# --------------------------------------------------------------------------- #
def _yd_token_ok(request: Request) -> bool:
    header = request.headers.get("authorization") or request.headers.get("Authorization") or ""
    return header.replace("Bearer ", "").strip() == YD_MOCK_TOKEN


def _yd_make_job(params: list[dict], shop: str) -> str:
    """按影刀流程语义创建一条作业：校验账号密码，准备输出参数。

    自检用的通用约定：流程参数里带 `mock_output_rows`（JSON 数组字符串）时，
    作业完成后把它原样作为名为 `rows` 的输出参数返回，供「影刀来源」的取数管道测试。
    """
    values = {str(item.get("name")): str(item.get("value") or "") for item in params if isinstance(item, dict)}
    username = (values.get("username") or values.get("user") or "").strip()
    password = values.get("password") or ""
    mock_rows = str(values.get("mock_output_rows") or "").strip()
    _yd_seq["n"] += 1
    job_uuid = f"mock-job-{_yd_seq['n']}"
    item = {"queries": 0, "username": username, "error": ""}
    if mock_rows:
        pass  # 数据输出型流程（自检用）：不需要账号密码，直接返回 mock_output_rows
    if mock_rows:
        item["outputs"] = [{"name": "rows", "type": "str", "value": mock_rows}]
    elif not username:
        item["error"] = "缺少账号参数"
    elif password != DEMO_PASSWORD:
        item["error"] = "账号或密码错误（影刀流程登录失败）"
    else:
        session_shop = shop or username
        token = _make_token(username, session_shop)
        payload = {
            "code": 0,
            "message": "ok",
            "data": {
                "shop": session_shop,
                "cookies": [{"name": COOKIE_SESSION, "value": token, "domain": "127.0.0.1", "path": "/"}],
                "cookie_string": f"{COOKIE_SESSION}={token}",
                "expires_in": SESSION_TTL,
            },
        }
        # 真实影刀流程通常把结果作为「输出参数」返回：这里用 JSON 字符串
        item["outputs"] = [{"name": "cookies", "type": "str", "value": json_dumps(payload)}]
        if mock_rows:
            item["outputs"].append({"name": "rows", "type": "str", "value": mock_rows})
    _yd_jobs[job_uuid] = item
    return job_uuid


def json_dumps(obj) -> str:
    import json

    return json.dumps(obj, ensure_ascii=False)


@router.get("/yingdao/oapi/token/v2/token/create")
def yingdao_mock_token(accessKeyId: str = "", accessKeySecret: str = ""):
    """模拟影刀鉴权接口：accessKeyId / accessKeySecret 换成 accessToken。"""
    if not accessKeyId or not accessKeySecret:
        return JSONResponse({"code": 400, "success": False, "msg": "accessKeyId / accessKeySecret 不能为空"})
    return JSONResponse({
        "code": 200, "success": True, "msg": "ok",
        "data": {"accessToken": YD_MOCK_TOKEN, "expiresIn": 7200},
    })


@router.post("/yingdao/oapi/dispatch/v2/task/start")
async def yingdao_mock_task_start(request: Request):
    """模拟「启动任务」：按 scheduleRelaParams 里的 robotUuid + params 创建作业。"""
    if not _yd_token_ok(request):
        return JSONResponse({"code": 401, "success": False, "msg": "accessToken 无效"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not body.get("scheduleUuid"):
        return JSONResponse({"code": 400, "success": False, "msg": "scheduleUuid 不能为空"})
    jobs = []
    for rela in body.get("scheduleRelaParams") or []:
        if not isinstance(rela, dict) or not rela.get("robotUuid"):
            return JSONResponse({"code": 400, "success": False, "msg": "指定运行参数时必须指定 robotUuid"})
        jobs.append(_yd_make_job(rela.get("params") or [], ""))
    if not jobs:
        # 与真实接口一致：不带 scheduleRelaParams 时按任务里编排的默认应用执行
        jobs.append(_yd_make_job(body.get("params") or [], ""))
    return JSONResponse({
        "code": 200, "success": True, "msg": "ok",
        "data": {"taskUuid": f"mock-task-{_yd_seq['n']}", "jobUuidList": jobs, "idempotentFlag": False},
    })


@router.post("/yingdao/oapi/dispatch/v2/job/start")
async def yingdao_mock_job_start(request: Request):
    """模拟「启动应用」：直接按 accountName + robotUuid + params 创建作业。"""
    if not _yd_token_ok(request):
        return JSONResponse({"code": 401, "success": False, "msg": "accessToken 无效"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not body.get("robotUuid"):
        return JSONResponse({"code": 400, "success": False, "msg": "robotUuid 不能为空"})
    job_uuid = _yd_make_job(body.get("params") or [], "")
    return JSONResponse({"code": 200, "success": True, "msg": "ok", "data": {"jobUuid": job_uuid}})


@router.post("/yingdao/oapi/dispatch/v2/job/query")
async def yingdao_mock_job_query(request: Request):
    """模拟「查询作业」：先返回运行中，再返回完成 + 输出参数（或异常原因）。"""
    if not _yd_token_ok(request):
        return JSONResponse({"code": 401, "success": False, "msg": "accessToken 无效"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    job_uuid = str(body.get("jobUuid") or "")
    item = _yd_jobs.get(job_uuid)
    if item is None:
        return JSONResponse({"code": 404, "success": False, "msg": "jobUuid 不存在"})
    if item["error"]:
        return JSONResponse({
            "code": 200, "success": True, "msg": "ok",
            "data": {"jobUuid": job_uuid, "statusName": "异常", "errMsg": item["error"]},
        })
    item["queries"] += 1
    if item["queries"] <= YD_JOB_POLL_RUNNING:
        return JSONResponse({
            "code": 200, "success": True, "msg": "ok",
            "data": {"jobUuid": job_uuid, "statusName": "运行中", "robotParams": {"outputs": []}},
        })
    return JSONResponse({
        "code": 200, "success": True, "msg": "ok",
        "data": {
            "jobUuid": job_uuid,
            "statusName": "完成",
            "robotParams": {"inputs": [], "outputs": item.get("outputs") or []},
        },
    })


# --------------------------------------------------------------------------- #
# 模拟钉钉开放平台：用于自检「集成凭据 → 钉钉」与脚本里的 sp_sdk.dingtalk()
# --------------------------------------------------------------------------- #
DK_TOKEN = "mock-dingtalk-token"
DK_OAPI_TOKEN = "mock-dingtalk-oapi-token"
_dk_messages: list[dict] = []


@router.post("/dingtalk/v1.0/oauth2/accessToken")
async def dingtalk_mock_token(request: Request):
    """模拟企业内部应用取 accessToken。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not body.get("appKey") or not body.get("appSecret"):
        return JSONResponse({"code": "MissingParameter", "message": "appKey / appSecret 不能为空"}, status_code=400)
    return JSONResponse({"accessToken": DK_TOKEN, "expireIn": 7200})


@router.get("/dingtalk/gettoken")
def dingtalk_mock_oapi_token(appkey: str = "", appsecret: str = ""):
    """模拟旧版 oapi 取 access_token（工作通知用）。"""
    if not appkey or not appsecret:
        return JSONResponse({"errcode": 400, "errmsg": "appkey / appsecret 不能为空"})
    return JSONResponse({"errcode": 0, "errmsg": "ok", "access_token": DK_OAPI_TOKEN, "expires_in": 7200})


@router.post("/dingtalk/robot/send")
async def dingtalk_mock_robot(request: Request, access_token: str = "", timestamp: str = "", sign: str = ""):
    """模拟自定义群机器人（含加签参数校验）。"""
    if not access_token:
        return JSONResponse({"errcode": 300001, "errmsg": "access_token 不能为空"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    _dk_messages.append({"type": "robot", "timestamp": timestamp, "sign": bool(sign), "body": body})
    return JSONResponse({"errcode": 0, "errmsg": "ok"})


@router.post("/dingtalk/topapi/message/corpconversation/asyncsend_v2")
async def dingtalk_mock_work_notice(request: Request, access_token: str = ""):
    """模拟工作通知下发。"""
    if not access_token:
        return JSONResponse({"errcode": 400, "errmsg": "access_token 不能为空"})
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not body.get("agent_id") or not body.get("userid_list"):
        return JSONResponse({"errcode": 400, "errmsg": "agent_id / userid_list 不能为空"})
    _dk_messages.append({"type": "work_notice", "body": body})
    return JSONResponse({"errcode": 0, "errmsg": "ok", "task_id": len(_dk_messages)})


@router.get("/dingtalk/v1.0/doc/workbooks/{workbook_id}/sheets")
def dingtalk_mock_sheets(workbook_id: str):
    return JSONResponse({"sheets": [{"id": "Sheet1", "name": "Sheet1"}]})


@router.get("/dingtalk/v1.0/doc/workbooks/{workbook_id}/sheets/{sheet_id}/ranges/{range_address}")
def dingtalk_mock_sheet_read(workbook_id: str, sheet_id: str, range_address: str, select: str = "values"):
    """模拟读取钉钉在线表格的单元格区域。"""
    return JSONResponse({
        "rangeAddress": range_address,
        "values": [["订单号", "金额", "状态"], ["MO20261012001", 199.0, "已发货"]],
    })


@router.put("/dingtalk/v1.0/doc/workbooks/{workbook_id}/sheets/{sheet_id}/ranges/{range_address}")
async def dingtalk_mock_sheet_write(request: Request, workbook_id: str, sheet_id: str, range_address: str):
    """模拟回写钉钉在线表格。"""
    try:
        body = await request.json()
    except Exception:
        body = {}
    values = body.get("values") or []
    _dk_messages.append({"type": "sheet_write", "body": {"sheet": sheet_id, "range": range_address,
                                                        "rows": len(values)}})
    return JSONResponse({"values": values})


@router.get("/dingtalk/_messages")
def dingtalk_mock_messages():
    """自检用：查看 mock 钉钉收到过哪些消息 / 写入。"""
    return JSONResponse({"count": len(_dk_messages), "items": _dk_messages})


@router.get("/api/check")
def api_check(request: Request):
    session = _session_of(request)
    if session:
        return JSONResponse({"login": True, "user": session["username"], "shop": session["shop"]})
    return JSONResponse({"login": False, "user": None}, status_code=200)


@router.get("/api/orders")
def api_orders(request: Request, page: int = 1, size: int = 10, keyword: str = ""):
    session = _session_of(request)
    if not session:
        return JSONResponse({"code": 401, "message": "请先登录", "data": None}, status_code=200)
    today = date.today()
    orders = []
    for index in range(int(size)):
        orders.append({
            "订单号": f"MO{ (today - timedelta(days=index)).strftime('%Y%m%d') }{random.randint(10000, 99999)}",
            "店铺": session["shop"],
            "买家": f"买家{random.randint(100, 999)}",
            "金额": round(random.uniform(19.9, 2888.0), 2),
            "状态": random.choice(["待发货", "已发货", "已完成"]),
            "关键词": keyword or "全部",
            "页码": page,
        })
    return JSONResponse({
        "code": 0,
        "message": "ok",
        "data": {
            "total": 137,
            "page": page,
            "shop": session["shop"],
            "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "orders": orders,
        },
    })
