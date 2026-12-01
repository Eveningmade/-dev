"""平台登录模板：内置常见电商平台的登录步骤与登录态检测配置。

> 各平台登录页的选择器会随版本变化，模板仅作为起点，请以实际页面为准在界面上调整；
> 滑块 / 短信验证 / 扫码登录请配置 wait_manual 步骤，并使用「人工登录」发起一次有头登录。
"""
from __future__ import annotations

from typing import Any


def _form_steps(login_url: str, user_selector: str, pwd_selector: str, submit_selector: str,
                switch_selector: str = "") -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = [{"action": "goto", "url": login_url}]
    if switch_selector:
        steps.append({"action": "click_if_exists", "selector": switch_selector, "optional": True})
    steps += [
        {"action": "fill", "selector": user_selector, "value": "{{account.username}}"},
        {"action": "fill", "selector": pwd_selector, "value": "{{account.password}}"},
        {"action": "click", "selector": submit_selector},
    ]
    return steps


def templates(base_url: str = "") -> list[dict]:
    """返回可选平台模板列表。base_url 用于演示平台指向本机内置模拟站点。"""
    base = (base_url or "http://127.0.0.1:8000").rstrip("/")
    return [
        {
            "code": "demo",
            "name": "演示平台（平台内置模拟站点）",
            "category": "演示",
            "remark": "指向平台自带的模拟登录站点，用于学习配置与验证无头登录全流程，账号 demo / 123456",
            "login_url": f"{base}/mock/login",
            "home_url": f"{base}/mock/home",
            "login_steps": [
                {"action": "goto", "url": f"{base}/mock/login"},
                {"action": "fill", "selector": "#username", "value": "{{account.username}}"},
                {"action": "fill", "selector": "#password", "value": "{{account.password}}"},
                {"action": "click", "selector": "#login-btn"},
                {"action": "wait_url", "value": "/mock/home", "timeout": 20000},
            ],
            "success_check": {"type": "element", "value": "#user-info", "timeout": 20000},
            "check_config": {"type": "http", "url": f"{base}/mock/api/check", "status": 200, "expect": "\"login\":true"},
            "cookie_domains": ["127.0.0.1"],
            "cookie_names": [],
        },
        {
            "code": "taobao",
            "name": "淘宝 / 天猫",
            "category": "电商平台",
            "remark": "密码登录常带滑块，建议使用「人工登录」发起一次有头登录",
            "login_url": "https://login.taobao.com/member/login.jhtml",
            "home_url": "https://www.taobao.com",
            "login_steps": _form_steps(
                "https://login.taobao.com/member/login.jhtml",
                "#fm-login-id", "#fm-login-password", ".fm-button",
                switch_selector=".login-switch",
            ) + [{"action": "wait_manual", "message": "如有滑块验证，请手动拖动完成", "optional": True, "timeout": 120000},
                 {"action": "wait_time", "seconds": 3}],
            "success_check": {"type": "element", "value": ".site-nav-user", "timeout": 30000},
            "check_config": {"type": "http", "url": "https://i.taobao.com/my_taobao.htm",
                             "status": 200, "not_expect": "login.taobao.com"},
            "cookie_domains": ["taobao.com", "tmall.com"],
            "cookie_names": [],
        },
        {
            "code": "jd",
            "name": "京东",
            "category": "电商平台",
            "remark": "京东登录默认支持账号密码，图形验证码请用人工登录",
            "login_url": "https://passport.jd.com/new/login.aspx",
            "home_url": "https://www.jd.com",
            "login_steps": [
                {"action": "goto", "url": "https://passport.jd.com/new/login.aspx"},
                {"action": "click_if_exists", "selector": ".login-tab-r", "optional": True},
                {"action": "fill", "selector": "#loginname", "value": "{{account.username}}"},
                {"action": "fill", "selector": "#nloginpwd", "value": "{{account.password}}"},
                {"action": "click", "selector": "#loginsubmit"},
                {"action": "wait_manual", "message": "如有图形/短信验证，请手动完成", "optional": True, "timeout": 120000},
                {"action": "wait_time", "seconds": 3},
            ],
            "success_check": {"type": "element", "value": "#ttbar-login .nickname, .nickname", "timeout": 30000},
            "check_config": {"type": "http", "url": "https://home.jd.com/", "status": 200, "not_expect": "passport.jd.com"},
            "cookie_domains": ["jd.com"],
            "cookie_names": [],
        },
        {
            "code": "pinduoduo",
            "name": "拼多多商家后台",
            "category": "电商平台",
            "remark": "商家后台登录一般需要短信验证码，推荐扫码 / 人工登录",
            "login_url": "https://mms.pinduoduo.com/login",
            "home_url": "https://mms.pinduoduo.com",
            "login_steps": [
                {"action": "goto", "url": "https://mms.pinduoduo.com/login"},
                {"action": "fill", "selector": "input[type=text]", "value": "{{account.username}}"},
                {"action": "fill", "selector": "input[type=password]", "value": "{{account.password}}"},
                {"action": "click", "selector": "button[type=submit]"},
                {"action": "wait_manual", "message": "请完成短信验证码 / 扫码登录", "timeout": 180000},
                {"action": "wait_time", "seconds": 3},
            ],
            "success_check": {"type": "url", "value": "mms.pinduoduo.com/home", "timeout": 60000},
            "check_config": {"type": "http", "url": "https://mms.pinduoduo.com/mms/api/user/info",
                             "status": 200, "not_expect": "未登录"},
            "cookie_domains": ["pinduoduo.com"],
            "cookie_names": [],
        },
        {
            "code": "douyin",
            "name": "内容平台C / 内容平台C商家后台",
            "category": "电商平台",
            "remark": "内容平台C商家后台通常使用扫码登录，请用人工登录在浏览器中扫码",
            "login_url": "https://fxg.jinritemai.com/login/common",
            "home_url": "https://fxg.jinritemai.com",
            "login_steps": [
                {"action": "goto", "url": "https://fxg.jinritemai.com/login/common"},
                {"action": "click_if_exists", "selector": "text=账号登录", "optional": True},
                {"action": "fill", "selector": "#mobile, input[placeholder*='手机号']", "value": "{{account.username}}"},
                {"action": "fill", "selector": "input[type=password]", "value": "{{account.password}}"},
                {"action": "click", "selector": "button[type=submit], .login-btn"},
                {"action": "wait_manual", "message": "请完成短信验证或扫码", "timeout": 180000},
                {"action": "wait_time", "seconds": 3},
            ],
            "success_check": {"type": "url", "value": "fxg.jinritemai.com/ffa", "timeout": 60000},
            "check_config": {"type": "http", "url": "https://fxg.jinritemai.com/api/account/info",
                             "status": 200, "not_expect": "login"},
            "cookie_domains": ["jinritemai.com", "douyin.com"],
            "cookie_names": [],
        },
        {
            "code": "alibaba1688",
            "name": "1688 商家",
            "category": "电商平台",
            "remark": "与淘宝同源，选择器相近",
            "login_url": "https://login.1688.com/member/signin.htm",
            "home_url": "https://work.1688.com",
            "login_steps": _form_steps(
                "https://login.1688.com/member/signin.htm",
                "#fm-login-id", "#fm-login-password", ".fm-button",
                switch_selector=".login-switch",
            ) + [{"action": "wait_manual", "message": "如有滑块验证请手动完成", "optional": True, "timeout": 120000},
                 {"action": "wait_time", "seconds": 3}],
            "success_check": {"type": "element", "value": ".site-nav-user, .workbench", "timeout": 30000},
            "check_config": {"type": "http", "url": "https://work.1688.com/", "status": 200, "not_expect": "login.1688.com"},
            "cookie_domains": ["1688.com"],
            "cookie_names": [],
        },
        {
            "code": "generic",
            "name": "通用表单登录",
            "category": "其他",
            "remark": "自定义站点：请把选择器改成实际登录页的元素，可先用浏览器 F12 获取",
            "login_url": "",
            "home_url": "",
            "login_steps": [
                {"action": "goto", "url": "{{platform.login_url}}"},
                {"action": "fill", "selector": "#username", "value": "{{account.username}}"},
                {"action": "fill", "selector": "#password", "value": "{{account.password}}"},
                {"action": "click", "selector": "button[type=submit], #login-btn"},
                {"action": "wait_time", "seconds": 3},
            ],
            "success_check": {"type": "url", "value": "/home", "timeout": 30000},
            "check_config": {"type": "cookie", "name": "session"},
            "cookie_domains": [],
            "cookie_names": [],
        },
        {
            "code": "dingtalk",
            "name": "钉钉（开放平台应用）",
            "category": "开放平台",
            "remark": "钉钉开放平台应用，用于连接钉钉在线表格（写数）。不通过浏览器登录，"
                      "请在账号的扩展字段里配置 appKey / appSecret / operatorId",
            "login_url": "",
            "home_url": "https://oa.dingtalk.com",
            "login_mode": "api",
            "login_steps": [],
            "success_check": {"type": "none"},
            "check_config": {},
            "cookie_domains": [],
            "cookie_names": [],
            # 该平台账号不抓 Cookie、不自动登录
            "auto_login_cron": "",
            "auto_relogin": False,
        },
    ]


def find_template(code: str, base_url: str = "") -> dict | None:
    for item in templates(base_url):
        if item["code"] == code:
            return item
    return None


def step_reference() -> list[dict]:
    """登录步骤 DSL 说明，供前端展示。"""
    return [
        {"action": "goto", "desc": "打开登录页", "fields": ["url"]},
        {"action": "fill", "desc": "清空并输入内容（最常用）", "fields": ["selector", "value"]},
        {"action": "type", "desc": "逐字输入（模拟人工，部分站点需要）", "fields": ["selector", "value", "delay"]},
        {"action": "click", "desc": "点击元素", "fields": ["selector", "timeout"]},
        {"action": "click_if_exists", "desc": "元素存在才点击（切换登录方式）", "fields": ["selector"]},
        {"action": "press", "desc": "按下按键", "fields": ["key"]},
        {"action": "wait_for", "desc": "等待元素出现", "fields": ["selector", "timeout"]},
        {"action": "wait_url", "desc": "等待地址包含指定内容", "fields": ["value", "timeout"]},
        {"action": "wait_time", "desc": "固定等待秒数", "fields": ["seconds"]},
        {"action": "check", "desc": "断言元素存在，否则报错", "fields": ["selector"]},
        {"action": "scroll", "desc": "滚动页面", "fields": ["pixels"]},
        {"action": "eval", "desc": "执行 JS", "fields": ["script", "save_as"]},
        {"action": "switch_tab", "desc": "切换标签页", "fields": ["index"]},
        {"action": "wait_manual", "desc": "等待人工处理滑块/验证码（需有头登录）", "fields": ["message", "timeout"]},
    ]
