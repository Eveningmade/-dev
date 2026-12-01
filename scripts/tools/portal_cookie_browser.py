# -*- coding: utf-8 -*-
"""用浏览器自动化读门户 Cookie（WDK_*）——复刻“打开门户页 + 读浏览器 Cookie”的做法。

为什么用浏览器而不是读 Cookie 库：
    门户登录态挂在 .hemaos.com 域、是 HttpOnly（多数还是分区 Cookie）。浏览器内核能读到，
    但 Chrome 127+ 的 Cookie 库是 v20（App-Bound）加密，纯 Python 解不开；
    而 Playwright 走的是浏览器内核接口，能拿到 HttpOnly / 分区 Cookie。

两种连法（按顺序尝试）：
    1) CDP：Chrome 带 --remote-debugging-port=9222 启动时，直接连上去读（最稳、最快，不影响现有窗口）
    2) 持久化用户目录：Chrome 已关闭时，用它的用户数据目录起一个无头浏览器，
       打开门户页（复用已登录状态）→ 读 Cookie → 关闭。注意会占用该目录，Chrome 必须先关掉。

用法（影刀里用「执行命令行」调，或「执行Python代码」贴函数）：
    python portal_cookie_browser.py                     # 自动：先 CDP，再持久化
    python portal_cookie_browser.py --cdp               # 只走 CDP
    python portal_cookie_browser.py --profile "C:\\Users\\xx\\AppData\\Local\\Google\\Chrome\\User Data"
    python portal_cookie_browser.py --headless false    # 持久化时显示窗口（便于肉眼看是否已登录）
    python portal_cookie_browser.py --debug

输出：一行 cookie 字符串（WDK_SECRET=..; WDK_UA=..; WDKSESSID=..），没取到则输出空行并在 stderr 说明。
依赖：playwright（pip install playwright && playwright install chromium 或使用系统 Chrome）
"""
import argparse
import json
import os
import sys

PORTAL = ("https://txcs.portal.tmall.com/mmc-market-across/pages/"
          "TmallActivityHomePage/index.html?role=supplier#/")
HOST_HINT = "hemaos"
WANT = ("WDK_SECRET", "WDK_UA", "WDKSESSID")


def log(*args):
    print("[portal-cookie]", *args, file=sys.stderr)


def pick(items):
    return [i for i in items if HOST_HINT in str(i.get("domain") or "")]


def via_cdp(ports=(9222, 9223, 9224, 9225), debug=False):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as player:
        for port in ports:
            try:
                browser = player.chromium.connect_over_cdp("http://127.0.0.1:%d" % port, timeout=3000)
            except Exception as exc:
                log("CDP 端口", port, "不可用:", str(exc)[:80])
                continue
            try:
                found = []
                for context in browser.contexts:
                    try:
                        found.extend(pick(context.cookies()))
                    except Exception as exc:
                        log("读 Cookie 失败:", str(exc)[:80])
                if debug:
                    log("CDP", port, "读到门户 Cookie", len(found), "个")
                if found:
                    return found
            finally:
                try:
                    browser.close()      # 只断开连接，不会关掉用户的窗口
                except Exception:
                    pass
    return []


def default_profile():
    local = os.environ.get("LOCALAPPDATA") or ""
    return os.path.join(local, "Google", "Chrome", "User Data")


def via_profile(user_data_dir, headless=True, debug=False):
    """用真实用户目录起无头浏览器，打开门户页后读 Cookie（要求 Chrome 已关闭）。"""
    from playwright.sync_api import sync_playwright

    if not os.path.isdir(user_data_dir):
        log("用户目录不存在:", user_data_dir)
        return []
    with sync_playwright() as player:
        context = None
        for channel in ("chrome", None):
            try:
                context = player.chromium.launch_persistent_context(
                    user_data_dir,
                    channel=channel,
                    headless=headless,
                    args=["--no-first-run", "--no-default-browser-check"],
                    timeout=30000,
                )
                break
            except Exception as exc:
                log("启动失败（channel=%s）：%s" % (channel, str(exc)[:100]))
        if context is None:
            return []
        try:
            page = context.pages[0] if context.pages else context.new_page()
            hits = []
            context.on("response", lambda r: hits.append(r) if HOST_HINT in r.url else None)
            page.goto(PORTAL, timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(8000)
            codes = [r.status for r in hits][:5]
            if debug:
                log("网关请求状态（前 5 个）:", codes or "无")
            items = pick(context.cookies())
            if debug:
                log("持久化读取：门户 Cookie", len(items), "个")
            return items
        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cdp", action="store_true", help="只走 CDP")
    parser.add_argument("--profile", default="", help="Chrome 用户数据目录（默认自动找）")
    parser.add_argument("--headless", default="true", help="持久化模式是否无头（true/false）")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    items = []
    if not args.profile:
        items = via_cdp(debug=args.debug)
    if not items and not args.cdp:
        items = via_profile(args.profile or default_profile(),
                            headless=str(args.headless).lower() != "false",
                            debug=args.debug)

    names = {i["name"] for i in items}
    missing = [n for n in WANT if n not in names]
    if missing:
        log("没取全，缺:", ", ".join(missing), "| 实际拿到:", sorted(names) or "无")
        log("提示：Chrome 127+ 建议用 --remote-debugging-port=9222 启动后再跑（只走 CDP）；"
            "用 --profile 时请先完全退出 Chrome")
    cookie_str = "; ".join("%s=%s" % (i["name"], i["value"]) for i in items if i.get("name"))
    print(cookie_str)


if __name__ == "__main__":
    main()
