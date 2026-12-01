"""平台内置脚本：无头浏览器登录器、登录态检测器、接口取数管道。

登录/取数本身也是一个"任务"，因此可以复用平台的调度、日志、取消、通知能力；
它们作为内置脚本下发到执行节点（本地或远程 Agent）运行。
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from ..models import Script
from . import script_manager
from .pipeline_source import (
    PIPELINE_SCRIPT_CODE,
    PIPELINE_SCRIPT_NAME,
    PIPELINE_SOURCE,
)
from .yingdao_login_source import (
    YINGDAO_LOGIN_SCRIPT_CODE,
    YINGDAO_LOGIN_SCRIPT_NAME,
    YINGDAO_LOGIN_SOURCE,
)

LOGIN_CODE = "_builtin_login"
CHECK_CODE = "_builtin_check"
LOGIN_FILENAME = "login_runner.py"
CHECK_FILENAME = "check_runner.py"


# --------------------------------------------------------------------------- #
# 登录器源码（在节点上运行，读取 platform/account 参数，输出 Cookie）
# --------------------------------------------------------------------------- #
LOGIN_RUNNER_SOURCE = '''# -*- coding: utf-8 -*-
"""平台内置：无头浏览器登录器（自动生成，请勿手工修改）。

输入参数（由平台注入）::

    {
      "platform": {"name": "淘宝", "login_url": "...", "steps": [...], "success_check": {...},
                   "cookie_domains": [], "cookie_names": [], "manual_timeout": 180},
      "account":  {"username": "...", "password": "...", "shop_name": "...", "extra": {...}},
      "headless": true,
      "browser_channel": "auto"
    }

输出结果：``sp_sdk.result(ok=True, cookies=[...], cookie_string="...", expire_at="...")``
"""
import json
import os
import sys
import time
import traceback
from datetime import datetime

import sp_sdk

PARAMS = dict(sp_sdk.PARAMS or {})
PLATFORM = dict(PARAMS.get("platform") or {})
ACCOUNT = dict(PARAMS.get("account") or {})
EXTRA = dict(ACCOUNT.get("extra") or {})
STEPS = list(PLATFORM.get("steps") or [])
SUCCESS_CHECK = dict(PLATFORM.get("success_check") or {})
COOKIE_DOMAINS = [d for d in (PLATFORM.get("cookie_domains") or []) if d]
COOKIE_NAMES = [n for n in (PLATFORM.get("cookie_names") or []) if n]
HEADLESS = bool(PARAMS.get("headless", True))
FALLBACK_MANUAL = bool(PARAMS.get("fallback_manual", True))
CHANNEL = PARAMS.get("browser_channel") or "auto"
MANUAL_TIMEOUT = int(PARAMS.get("manual_timeout") or PLATFORM.get("manual_timeout") or 180)
STEP_TIMEOUT = int(PARAMS.get("step_timeout") or 30000)
# 仓库切换（子账号）配置：登录成功后依次「选仓 → 抓 Cookie → 清 Cookie → 重登」，
# 每个仓库的 Cookie 分别作为子账号保存。元素：
#   [{"name": "商家仓", "code": "syjj", "switch": [{"action": "click", "selector": "..."}]}, ...]
WAREHOUSES = [w for w in (PARAMS.get("warehouses") or []) if (w.get("name") or "").strip()]
ARTIFACT_DIR = os.environ.get("SP_ARTIFACT_DIR") or os.getcwd()
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(*args):
    print("[登录器]", *args, flush=True)


def artifact(name):
    try:
        os.makedirs(ARTIFACT_DIR, exist_ok=True)
        return os.path.join(ARTIFACT_DIR, name)
    except Exception:
        return os.path.join(os.getcwd(), name)


def render(value):
    """替换步骤里的模板变量：{{account.username}} / {{account.extra.xxx}} 等。"""
    if not isinstance(value, str):
        return value
    ctx = {
        "account.username": ACCOUNT.get("username", ""),
        "account.password": ACCOUNT.get("password", ""),
        "account.shop_name": ACCOUNT.get("shop_name", ""),
        "account.name": ACCOUNT.get("name", ""),
        "platform.name": PLATFORM.get("name", ""),
        "platform.login_url": PLATFORM.get("login_url", ""),
        "platform.home_url": PLATFORM.get("home_url", ""),
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "timestamp": str(int(time.time() * 1000)),
    }
    for key, val in EXTRA.items():
        ctx["account.extra.%s" % key] = val
    out = value
    for key, val in ctx.items():
        out = out.replace("{{" + key + "}}", "" if val is None else str(val))
    return out


def launch_browser(playwright):
    candidates = [None] if CHANNEL in ("auto", "chromium") else []
    if CHANNEL in ("auto", "msedge", "chrome"):
        for extra in ("msedge", "chrome"):
            if extra not in candidates:
                candidates.append(extra)
    if CHANNEL not in ("auto", "chromium") and CHANNEL not in candidates:
        candidates.insert(0, CHANNEL)

    errors = []
    for channel in candidates:
        try:
            browser = playwright.chromium.launch(
                channel=channel,
                headless=HEADLESS,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--no-first-run",
                    "--no-default-browser-check",
                ],
            )
            return browser, (channel or "chromium")
        except Exception as exc:
            errors.append("%s: %s" % (channel or "chromium", str(exc).splitlines()[0][:160]))
    raise RuntimeError("浏览器启动失败，请检查 Playwright / 浏览器是否安装：\\n  " + "\\n  ".join(errors))


def build_context(browser):
    context = browser.new_context(
        user_agent=UA,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1440, "height": 900},
    )
    context.add_init_script(
        "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
    )
    context.set_default_timeout(STEP_TIMEOUT)
    return context


def context_with_cookies(browser):
    """检测/续期场景：带上已有 Cookie 打开浏览器。"""
    context = build_context(browser)
    cookies = PARAMS.get("cookies") or []
    if cookies:
        cleaned = []
        for item in cookies:
            cookie = {k: item.get(k) for k in ("name", "value", "domain", "path", "httpOnly", "secure", "sameSite")}
            cookie = {k: v for k, v in cookie.items() if v not in (None, "")}
            expires = item.get("expires")
            if isinstance(expires, (int, float)) and expires and expires > 0:
                cookie["expires"] = expires
            if cookie.get("name") and cookie.get("domain"):
                cleaned.append(cookie)
        if cleaned:
            try:
                context.add_cookies(cleaned)
            except Exception as exc:
                log("已有 Cookie 注入失败（忽略）:", exc)
    return context


def check_success(page, context, timeout=None):
    """判断是否登录成功，返回 (是否成功, 说明)。"""
    timeout = timeout or SUCCESS_CHECK.get("timeout") or STEP_TIMEOUT
    kind = (SUCCESS_CHECK.get("type") or "none").lower()
    value = SUCCESS_CHECK.get("value") or ""
    if kind == "none" or not value:
        return True, "未配置成功判定，默认按步骤执行完成处理"
    try:
        if kind == "element":
            page.wait_for_selector(value, timeout=timeout, state="attached")
            return True, "已出现标识元素 %s" % value
        if kind == "url":
            deadline = time.time() + timeout / 1000.0
            while time.time() < deadline:
                if value in page.url:
                    return True, "已跳转到 %s" % page.url
                page.wait_for_timeout(500)
            return False, "等待跳转到包含 %s 的地址超时（当前 %s）" % (value, page.url)
        if kind == "cookie":
            names = [c.get("name") for c in context.cookies()]
            return (value in names), ("存在 Cookie %s" % value if value in names else "未找到 Cookie %s" % value)
        if kind == "eval":
            result = page.evaluate(value)
            return bool(result), "表达式返回 %s" % result
    except Exception as exc:
        return False, str(exc).splitlines()[0][:200]
    return True, ""


def do_step(page, context, browser, step):
    action = (step.get("action") or "").strip().lower()
    timeout = int(step.get("timeout") or STEP_TIMEOUT)
    selector = render(step.get("selector") or "")
    value = render(step.get("value") or "")
    url = render(step.get("url") or "")

    if action in ("goto", "open"):
        if not url:
            raise RuntimeError("goto 步骤缺少 url")
        page.goto(url, timeout=max(timeout, 30000), wait_until="domcontentloaded")
    elif action == "fill":
        page.fill(selector, value, timeout=timeout)
    elif action == "type":
        page.type(selector, value, delay=int(step.get("delay") or 30), timeout=timeout)
    elif action == "click":
        page.click(selector, timeout=timeout)
    elif action == "click_if_exists":
        try:
            page.click(selector, timeout=int(step.get("timeout") or 3000))
        except Exception:
            log("  未出现可点击元素（忽略）:", selector)
    elif action == "press":
        page.keyboard.press(step.get("key") or "Enter")
    elif action == "wait_for":
        page.wait_for_selector(selector, timeout=timeout)
    elif action == "wait_url":
        deadline = time.time() + timeout / 1000.0
        while time.time() < deadline:
            if value in page.url:
                return
            page.wait_for_timeout(400)
        raise RuntimeError("等待地址包含 %s 超时（当前 %s）" % (value, page.url))
    elif action in ("wait_time", "sleep"):
        page.wait_for_timeout(int(float(step.get("seconds") or 1) * 1000))
    elif action == "check":
        assert page.query_selector(selector), "页面未出现元素 %s" % selector
    elif action == "scroll":
        page.mouse.wheel(0, int(step.get("pixels") or 600))
    elif action == "eval":
        script = render(step.get("script") or "")
        result = page.evaluate(script)
        if step.get("save_as"):
            log("  表达式结果 %s = %s" % (step["save_as"], result))
    elif action == "switch_tab":
        pages = context.pages
        index = int(step.get("index") or (len(pages) - 1))
        if 0 <= index < len(pages):
            pages[index].bring_to_front()
    elif action == "wait_manual":
        message = step.get("message") or "请在弹出的浏览器中完成滑块验证 / 短信验证 / 扫码登录"
        wait_seconds = int(step.get("timeout") or MANUAL_TIMEOUT * 1000) / 1000.0
        if HEADLESS:
            raise RuntimeError("该平台登录需要人工介入（滑块/验证码/扫码），请使用「人工登录」按钮重新发起。")
        log("=" * 60)
        log("需要人工介入：%s" % message)
        log("请在 %d 秒内完成，完成后无需操作，程序会自动继续。" % int(wait_seconds))
        log("=" * 60)
        deadline = time.time() + wait_seconds
        while time.time() < deadline:
            ok, _reason = check_success(page, context, timeout=1000)
            if ok:
                log("检测到登录成功，继续后续步骤。")
                return
            page.wait_for_timeout(2000)
        raise RuntimeError("人工介入等待超时（%d 秒）" % int(wait_seconds))
    else:
        raise RuntimeError("不支持的步骤类型: %s" % action)


def filter_cookies(cookies):
    result = []
    for item in cookies:
        domain = item.get("domain") or ""
        name = item.get("name") or ""
        if COOKIE_DOMAINS and not any(d.lower().lstrip(".") in domain.lower() for d in COOKIE_DOMAINS):
            continue
        if COOKIE_NAMES and name not in COOKIE_NAMES:
            continue
        result.append({
            "name": name,
            "value": item.get("value"),
            "domain": domain,
            "path": item.get("path") or "/",
            "expires": item.get("expires"),
            "httpOnly": bool(item.get("httpOnly")),
            "secure": bool(item.get("secure")),
            "sameSite": item.get("sameSite"),
        })
    result.sort(key=lambda c: (c["domain"], c["name"]))
    return result


def cookie_string_for(cookies, host):
    picked = []
    for item in cookies:
        domain = (item.get("domain") or "").lstrip(".")
        if not host or host.endswith(domain) or domain.endswith(host.split(":")[0]):
            picked.append("%s=%s" % (item.get("name"), item.get("value")))
    if not picked:
        picked = ["%s=%s" % (c.get("name"), c.get("value")) for c in cookies]
    return "; ".join(picked)


def fail(page, message, need_manual=False):
    """统一失败处理：保存现场截图 + 输出结构化失败信息 + 抛出可读异常。"""
    text = str(message) or "未知错误"
    if not text.startswith("登录失败"):
        text = "登录失败：" + text
    if need_manual:
        text += "（人工登录未完成：请在浏览器窗口中完成登录后重试）"
    elif FALLBACK_MANUAL:
        text += "（平台将自动转人工登录，请留意浏览器窗口）"
    shot_name = ""
    try:
        shot = artifact("login_failed_%s.png" % datetime.now().strftime("%H%M%S"))
        page.screenshot(path=shot, full_page=True)
        shot_name = os.path.basename(shot)
        log("已保存失败截图：%s" % shot)
    except Exception:
        pass
    try:
        final_url = page.url if page else ""
    except Exception:
        final_url = ""  # 页面 / 浏览器已被关闭时取不到地址，不能因此盖掉真正的失败原因
    sp_sdk.result(
        ok=False,
        error=text[:800],
        final_url=final_url,
        need_manual=need_manual,
        manual=not HEADLESS,
        fallback=bool(FALLBACK_MANUAL) and not need_manual,
        screenshot=shot_name,
    )
    raise RuntimeError(text)


def run_login_steps(page, context, browser, steps, progress_offset=0):
    """执行一遍登录步骤并做成功判定（含人工等待）。返回 (是否成功, 说明)。

    抽成独立函数以便「仓库切换」场景下：抓完一个仓库的 Cookie 后清空浏览器 Cookie，
    再原样重跑登录流程（重新登录）去切下一个仓库。
    """
    total = len(steps)
    for index, step in enumerate(steps, 1):
        action = (step.get("action") or "").strip()
        if not action:
            continue
        sp_sdk.progress(progress_offset + int(index / max(1, total) * 80))
        payload = {k: v for k, v in step.items() if k not in ("action", "optional")}
        log("[%d/%d] %s %s" % (index, total, action, json.dumps(payload, ensure_ascii=False)))
        try:
            do_step(page, context, browser, step)
        except Exception as exc:
            if step.get("optional"):
                log("  可选步骤失败，已跳过：%s" % exc)
            elif HEADLESS:
                fail(page, "第 %d 步「%s」执行失败：%s" % (index, action, exc))
            else:
                # 有头模式：滑块/验证码/二次确认常导致步骤失败，此时交给人工在窗口里继续
                log("  第 %d 步「%s」失败：%s" % (index, action, exc))
                log("  → 人工模式：跳过剩余步骤，等待人工在浏览器窗口中完成登录")
                break
    page.wait_for_timeout(1200)

    ok, reason = check_success(page, context)
    if not ok and not HEADLESS:
        log("暂未判定为登录成功（%s），等待人工完成，最长 %d 秒…" % (reason, MANUAL_TIMEOUT))
        log("  → 请在浏览器窗口中完成登录（滑块/验证码/扫码），完成后平台会自动继续")
        deadline = time.time() + MANUAL_TIMEOUT
        waited = 0
        while time.time() < deadline:
            try:
                ok, reason = check_success(page, context, timeout=1500)
                if ok:
                    log("检测到登录成功，正在抓取 Cookie …")
                    break
                page.wait_for_timeout(2000)
            except Exception as exc:
                # 人工把浏览器窗口关了 / 页面被关掉：给一句可读结论，而不是把 Playwright 异常抛给用户
                fail(page, "人工登录等待期间浏览器窗口被关闭或页面不可用：%s"
                     % str(exc).splitlines()[0][:160], need_manual=True)
            waited += 2
            sp_sdk.progress(min(95, 80 + int(waited / max(1, MANUAL_TIMEOUT) * 15)))
            if waited % 20 == 0:
                log("  已等待 %d 秒（剩余约 %d 秒），当前页面：%s"
                    % (waited, max(0, int(deadline - time.time())), page.url))
    return ok, reason


def _run_switch(page, context, browser, switch):
    """执行一个仓库的「切换」步骤（与登录步骤共用同一套 DSL）。"""
    steps = [switch] if isinstance(switch, dict) else list(switch or [])
    for s in steps:
        try:
            do_step(page, context, browser, s)
        except Exception as exc:
            if s.get("optional"):
                log("  仓库切换可选步骤失败，已跳过：%s" % exc)
            else:
                log("  仓库切换步骤失败（继续抓取当前 Cookie）：%s" % exc)


def _expire_at_of(cookies):
    expires = [c["expires"] for c in cookies
               if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0]
    return datetime.fromtimestamp(min(expires)).strftime("%Y-%m-%d %H:%M:%S") if expires else ""


def main():
    from urllib.parse import urlparse

    # 没配置登录步骤时：无头模式没法自动登录（直接给出说明），有头模式仍然可以人工登录 —— 打开登录页等人操作
    steps = list(STEPS)
    if not steps:
        if HEADLESS:
            raise RuntimeError(
                "该平台还没有配置登录步骤，无法自动登录；请到「平台管理」补登录步骤，"
                "或改用影刀流程 / 人工登录通道。"
            )
        login_url = PLATFORM.get("login_url") or PLATFORM.get("home_url") or ""
        if not login_url:
            raise RuntimeError("该平台既没有配置登录步骤，也没有登录页地址，无法进行人工登录。")
        log("该平台没有配置登录步骤：直接打开登录页 %s，交给人工完成登录" % login_url)
        steps = [{"action": "goto", "url": login_url}]

    log("账号 %s / 店铺 %s / 平台 %s" % (
        ACCOUNT.get("username") or "-", ACCOUNT.get("shop_name") or "-", PLATFORM.get("name") or "-"))
    log("模式：%s，浏览器通道：%s" % ("有头（可人工介入）" if not HEADLESS else "无头", CHANNEL))
    if WAREHOUSES:
        log("仓库切换：将依次登录并抓取 %d 个仓库的 Cookie（%s）"
            % (len(WAREHOUSES), "、".join(w["name"] for w in WAREHOUSES)))

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("执行节点未安装 Playwright，请执行: pip install playwright（可用系统 Edge/Chrome，无需下载内核）")

    with sync_playwright() as playwright:
        browser, channel_used = launch_browser(playwright)
        log("浏览器已启动：%s" % channel_used)
        if not HEADLESS:
            log("=" * 64)
            log("【人工模式】浏览器窗口已弹出，请在弹出的窗口中完成登录：")
            log("  滑块验证 / 短信验证码 / 扫码 / 二次确认 等，登录成功后无需任何操作")
            log("平台会自动检测登录结果并抓取 Cookie，最长等待 %d 秒" % MANUAL_TIMEOUT)
            if len(WAREHOUSES) > 1:
                log("注意：已配置 %d 个仓库，将需要你完成 %d 次登录（每个仓库一次）。"
                    % (len(WAREHOUSES), len(WAREHOUSES)))
            log("=" * 64)
        context = context_with_cookies(browser) if PARAMS.get("cookies") else build_context(browser)
        page = context.pages[0] if context.pages else context.new_page()
        try:
            ok, reason = run_login_steps(page, context, browser, steps)
            if not ok:
                fail(page, reason, need_manual=not HEADLESS)

            host = urlparse(PLATFORM.get("home_url") or PLATFORM.get("login_url") or page.url).netloc
            base_cookies = filter_cookies(context.cookies())
            if not base_cookies:
                fail(page, "登录流程执行完成，但未获取到 Cookie，请检查成功判定与 Cookie 过滤规则")

            if not WAREHOUSES:
                # 单账号（无仓库切换）：按原有逻辑返回
                expire_at = _expire_at_of(base_cookies)
                sp_sdk.progress(100)
                log("%s登录成功，共获取 %d 个 Cookie，最早过期时间 %s"
                    % ("人工" if not HEADLESS else "", len(base_cookies), expire_at or "会话级"))
                sp_sdk.result(
                    ok=True,
                    manual=not HEADLESS,
                    cookies=base_cookies,
                    cookie_count=len(base_cookies),
                    cookie_string=cookie_string_for(base_cookies, host),
                    expire_at=expire_at,
                    final_url=page.url,
                    username=ACCOUNT.get("username") or "",
                    channel=channel_used,
                )
                return

            # ---- 多仓库：依次选仓 / 抓 Cookie / 清 Cookie / 重登，分别保存 ----
            sub_accounts = []
            for i, wh in enumerate(WAREHOUSES, 1):
                name = wh["name"]
                if i > 1:
                    # 移除浏览器 Cookie，再重新登录，切到下一个仓库
                    try:
                        page.close()
                    except Exception:
                        pass
                    try:
                        context.clear_cookies()
                    except Exception as exc:
                        log("  清除浏览器 Cookie 失败（忽略）：%s" % exc)
                    log("── 仓库 %d/%d「%s」：已清除 Cookie，正在重新登录 ──" % (i, len(WAREHOUSES), name))
                    page = context.new_page()
                    ok2, reason2 = run_login_steps(page, context, browser, steps)
                    if not ok2:
                        fail(page, "切换仓库「%s」时重新登录失败：%s" % (name, reason2))
                else:
                    log("── 仓库 1/%d「%s」：在当前登录态中选择仓库 ──" % (len(WAREHOUSES), name))
                _run_switch(page, context, browser, wh.get("switch"))
                page.wait_for_timeout(1500)
                cookies = filter_cookies(context.cookies())
                sub_accounts.append({
                    "name": name,
                    "code": (wh.get("code") or "").strip(),
                    "cookies": cookies,
                    "cookie_count": len(cookies),
                    "cookie_string": cookie_string_for(cookies, host),
                    "expire_at": _expire_at_of(cookies),
                    "login_status": "valid" if cookies else "invalid",
                })
                log("  仓库「%s」获取 %d 个 Cookie%s"
                    % (name, len(cookies),
                       ("，最早过期 " + _expire_at_of(cookies)) if cookies and _expire_at_of(cookies) else ""))

            sp_sdk.progress(100)
            log("多仓库登录完成：父账号基础 Cookie %d 个，另抓取 %d 个仓库子账号（%s）"
                % (len(base_cookies), len(sub_accounts), "、".join(s["name"] for s in sub_accounts)))
            sp_sdk.result(
                ok=True,
                manual=not HEADLESS,
                cookies=base_cookies,
                cookie_count=len(base_cookies),
                cookie_string=cookie_string_for(base_cookies, host),
                expire_at=_expire_at_of(base_cookies),
                final_url=page.url,
                username=ACCOUNT.get("username") or "",
                channel=channel_used,
                sub_accounts=sub_accounts,
                warehouse_count=len(sub_accounts),
            )
        finally:
            try:
                context.close()
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:
        print(traceback.format_exc())
        existing = {}
        try:
            existing = dict(sp_sdk.RESULT or {})
        except Exception:
            existing = {}
        if not existing:
            detail = str(exc)
            if "has been closed" in detail or "Target closed" in detail:
                detail = ("登录失败：浏览器窗口被关闭或页面不可用"
                          + ("（人工登录未完成：请重新发起登录）" if not HEADLESS else "")
                          + "：" + detail)
            sp_sdk.result(ok=False, error=detail[:1000], need_manual=not HEADLESS, manual=not HEADLESS)
        raise
'''


# --------------------------------------------------------------------------- #
# 登录态检测器源码
# --------------------------------------------------------------------------- #
CHECK_RUNNER_SOURCE = '''# -*- coding: utf-8 -*-
"""平台内置：登录态检测器（自动生成，请勿手工修改）。

通过 HTTP 请求或浏览器访问，判断保存下来的 Cookie 是否仍然有效。

检测配置（platform.check_config）::

    {"type": "http",    "url": "https://...", "status": 200, "expect": "店铺名", "not_expect": "请登录"}
    {"type": "browser", "url": "https://...", "selector": ".user-name", "expect_url": "/home"}
    {"type": "cookie",  "name": "session"}
"""
import json
import time
import traceback
from datetime import datetime

import sp_sdk

PARAMS = dict(sp_sdk.PARAMS or {})
PLATFORM = dict(PARAMS.get("platform") or {})
ACCOUNT = dict(PARAMS.get("account") or {})
CONFIG = dict((PARAMS.get("check_config") if "check_config" in PARAMS else PLATFORM.get("check_config")) or {})
COOKIES = list(PARAMS.get("cookies") or [])
COOKIE_STRING = PARAMS.get("cookie_string") or "; ".join(
    "%s=%s" % (c.get("name"), c.get("value")) for c in COOKIES if c.get("name")
)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(*args):
    print("[检测器]", *args, flush=True)


def expired_cookies():
    now = time.time()
    return [c for c in COOKIES if isinstance(c.get("expires"), (int, float)) and 0 < c["expires"] < now]


def check_cookie():
    if not COOKIES:
        return False, "本地没有保存 Cookie，需要先登录"
    dead = expired_cookies()
    if dead and len(dead) == len(COOKIES):
        return False, "全部 Cookie 均已过期"
    names = CONFIG.get("name")
    if names:
        have = {c.get("name") for c in COOKIES}
        missing = [n for n in ([names] if isinstance(names, str) else names) if n not in have]
        if missing:
            return False, "缺少关键 Cookie：%s" % ", ".join(missing)
    return True, "Cookie 存在且未过期（共 %d 个）" % len(COOKIES)


def check_http():
    import urllib.error
    import urllib.request

    url = CONFIG.get("url") or PLATFORM.get("home_url")
    if not url:
        return False, "未配置检测地址"
    request = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Cookie": COOKIE_STRING,
        "Accept": "text/html,application/json,*/*",
    })
    try:
        with urllib.request.urlopen(request, timeout=int(CONFIG.get("timeout") or 20)) as resp:
            status = resp.status
            body = resp.read(200000).decode("utf-8", errors="replace")
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read(50000).decode("utf-8", errors="replace")
        final_url = url
    except Exception as exc:
        return False, "请求失败: %s" % str(exc)[:160]

    expect_status = CONFIG.get("status")
    if expect_status and int(expect_status) != int(status):
        return False, "HTTP 状态码 %s，期望 %s" % (status, expect_status)
    if status >= 400:
        return False, "HTTP 状态码 %s" % status
    # 被重定向到登录页 = Cookie 已失效。登录页本身也返回 200，所以不能只看状态码
    lowered = (final_url or "").lower()
    for mark in ("/login", "login.tmall.com", "login.taobao.com", "login.oceanengine.com",
                 "passport.", "/signin", "/sso/login"):
        if mark in lowered:
            return False, "被重定向到登录页（%s），Cookie 已失效" % (final_url or url)
    not_expect = CONFIG.get("not_expect")
    if not_expect and not_expect in body:
        return False, "页面命中失效特征「%s」" % not_expect
    expect = CONFIG.get("expect")
    if expect and expect not in body:
        return False, "页面未出现预期内容「%s」" % expect
    log("HTTP 检测通过，最终地址 %s，状态码 %s" % (final_url, status))
    return True, "HTTP 检测通过（状态码 %s）" % status


def check_browser():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "执行节点未安装 Playwright，无法使用浏览器检测"

    url = CONFIG.get("url") or PLATFORM.get("home_url")
    selector = CONFIG.get("selector")
    expect_url = CONFIG.get("expect_url")
    with sync_playwright() as playwright:
        browser = None
        for channel in (None, "msedge", "chrome"):
            try:
                browser = playwright.chromium.launch(channel=channel, headless=True)
                break
            except Exception:
                continue
        if browser is None:
            return False, "浏览器启动失败"
        try:
            context = browser.new_context(user_agent=UA, locale="zh-CN")
            if COOKIES:
                cleaned = []
                for item in COOKIES:
                    cookie = {k: item.get(k) for k in ("name", "value", "domain", "path", "httpOnly", "secure", "sameSite")}
                    cookie = {k: v for k, v in cookie.items() if v not in (None, "")}
                    if cookie.get("name") and cookie.get("domain"):
                        cleaned.append(cookie)
                try:
                    context.add_cookies(cleaned)
                except Exception:
                    pass
            page = context.new_page()
            page.goto(url, timeout=45000, wait_until="domcontentloaded")
            page.wait_for_timeout(2500)
            if expect_url and expect_url not in page.url:
                return False, "被重定向到 %s（期望包含 %s），登录态已失效" % (page.url, expect_url)
            if selector:
                if page.query_selector(selector):
                    return True, "已找到登录标识元素 %s" % selector
                return False, "未找到登录标识元素 %s（当前地址 %s）" % (selector, page.url)
            return True, "页面可正常打开（%s）" % page.url
        finally:
            try:
                browser.close()
            except Exception:
                pass


def main():
    kind = (CONFIG.get("type") or "http").lower()
    log("平台 %s / 账号 %s，检测方式 %s" % (PLATFORM.get("name") or "-", ACCOUNT.get("username") or "-", kind))
    if kind == "http":
        valid, reason = check_http()
    elif kind == "browser":
        valid, reason = check_browser()
    else:
        valid, reason = check_cookie()

    expire_at = ""
    future = [c["expires"] for c in COOKIES if isinstance(c.get("expires"), (int, float)) and c["expires"] > time.time()]
    if future:
        expire_at = datetime.fromtimestamp(min(future)).strftime("%Y-%m-%d %H:%M:%S")

    log(("检测结果：%s（%s）" % ("有效" if valid else "失效", reason)))
    sp_sdk.result(
        valid=bool(valid),
        reason=reason,
        kind=kind,
        cookie_count=len(COOKIES),
        expire_at=expire_at,
        checked_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    )


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        print(traceback.format_exc())
        sp_sdk.result(valid=False, reason="检测器执行异常")


# 供调试参考：检测配置示例
CHECK_CONFIG_EXAMPLE = {"type": "http", "url": "https://example.com/home", "status": 200, "not_expect": "请登录"}
'''


PIPELINE_FILENAME = "_pipeline_runner.py"
YINGDAO_LOGIN_FILENAME = "_yingdao_login_runner.py"


def ensure_builtin_scripts(db: Session) -> dict[str, Script]:
    """创建/更新内置脚本（登录器、检测器），返回 {builtin_key: Script}。"""
    specs = {
        "login": {
            "code": LOGIN_CODE,
            "name": "【内置】无头浏览器登录器",
            "filename": LOGIN_FILENAME,
            "source": LOGIN_RUNNER_SOURCE,
            "description": "使用无头浏览器按平台登录步骤登录，成功后回传 Cookie 并保存到账号",
            "timeout": 900,
        },
        "check": {
            "code": CHECK_CODE,
            "name": "【内置】登录态检测器",
            "filename": CHECK_FILENAME,
            "source": CHECK_RUNNER_SOURCE,
            "description": "检查账号 Cookie 是否仍然有效，失效可自动触发重新登录",
            "timeout": 300,
        },
        "pipeline": {
            "code": PIPELINE_SCRIPT_CODE,
            "name": PIPELINE_SCRIPT_NAME,
            "filename": PIPELINE_FILENAME,
            "source": PIPELINE_SOURCE,
            "description": "接口取数管道：分页请求接口 → 提取 JSON 字段 → 可选 Python 处理 → 按映射写入数据库",
            # 逐行往返写远程库约 15 行/秒，4 万多行入库要 50 分钟上下，1 小时会被截断
            "timeout": 7200,
            "worker_tags": ["pipeline"],
            "tags": ["内置", "取数"],
        },
        "yingdao_login": {
            "code": YINGDAO_LOGIN_SCRIPT_CODE,
            "name": YINGDAO_LOGIN_SCRIPT_NAME,
            "filename": YINGDAO_LOGIN_FILENAME,
            "source": YINGDAO_LOGIN_SOURCE,
            "description": "影刀流程登录通道：通过 HTTP 调用公司已配置的影刀登录流程并取回 Cookie",
            "timeout": 600,
            "worker_tags": ["python"],
            "tags": ["内置", "登录"],
        },
    }
    result: dict[str, Script] = {}
    for key, spec in specs.items():
        script = db.query(Script).filter(Script.code == spec["code"]).first()
        if script is None:
            script = Script(
                code=spec["code"], name=spec["name"], created_by="system",
                category="平台内置", type="python",
            )
            db.add(script)
            db.flush()
        script.name = spec["name"]
        script.type = "python"
        script.category = "平台内置"
        script.description = spec["description"]
        script.entrypoint = spec["filename"]
        script.builtin = key
        script.enabled = True
        script.timeout_seconds = spec["timeout"]
        script.concurrency_limit = 0
        script.worker_tags = spec.get("worker_tags") or ["browser"]
        script.params_template = {}
        script.required_credentials = []
        script.tags = spec.get("tags") or ["内置", "检测"]

        pkg_dir = _builtin_package_dir(spec["code"])
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / spec["filename"]).write_text(spec["source"], encoding="utf-8")
        manifest = {
            "platform": "script-platform",
            "schema": 1,
            "code": spec["code"],
            "name": spec["name"],
            "version": 1,
            "type": "python",
            "entry": spec["filename"],
            "builtin": key,
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        script_manager._write_runtime_files(pkg_dir, spec["filename"], "python", manifest)  # noqa: SLF001
        script.package_dir = str(pkg_dir)
        result[key] = script
    db.commit()
    for script in result.values():
        db.refresh(script)
    return result


def _builtin_package_dir(code: str) -> Path:
    from ..config import settings

    return settings.packages_dir / code / "current"


def builtin_script(db: Session, key: str) -> Script | None:
    return db.query(Script).filter(Script.builtin == key).first()


def builtin_info() -> list[dict]:
    return [
        {"key": "login", "code": LOGIN_CODE, "filename": LOGIN_FILENAME,
         "actions": ["goto", "fill", "type", "click", "click_if_exists", "press", "wait_for",
                     "wait_url", "wait_time", "check", "scroll", "eval", "switch_tab", "wait_manual"]},
        {"key": "check", "code": CHECK_CODE, "filename": CHECK_FILENAME,
         "types": ["http", "browser", "cookie"]},
        {"key": "pipeline", "code": PIPELINE_SCRIPT_CODE, "filename": PIPELINE_FILENAME,
         "paging_modes": ["none", "page", "offset", "cursor", "date"]},
    ]


def dump_steps(platform: dict) -> str:
    return json.dumps(platform.get("login_steps") or [], ensure_ascii=False, indent=2)
