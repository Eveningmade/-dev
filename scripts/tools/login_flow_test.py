# -*- coding: utf-8 -*-
"""«登录 / 取数» 全链路自检。

覆盖：
   1. 平台模板与平台管理
   2. 账号按平台维护（账号密码 / 店铺名称）
   3. 无头浏览器登录 -> Cookie 入库（含失败场景）
   4. 登录态自动检测
   5. 业务脚本使用 Cookie 调用取数接口
   6. 任务类型拆分、内置脚本隐藏、密码不落库

用法：python tools/login_flow_test.py [http://127.0.0.1:8000]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[2]
token = ""
passed, failed = 0, 0


def check(name: str, ok: bool, extra: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [OK]   {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {extra}")


def call(method: str, path: str, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = "Bearer " + token
    resp = requests.request(method, BASE + path, headers=headers, timeout=300, **kw)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {resp.status_code} {resp.text[:300]}")
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.content


def wait_run(run_id: int, timeout: int = 420) -> dict:
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        run = call("GET", f"/api/runs/{run_id}")
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(2)
    return run


def wait_until(fn, timeout: int = 60, interval: float = 1.0):
    """轮询直到 fn() 返回真值（例如等日志写出来）。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = fn()
        if value:
            return value
        time.sleep(interval)
    return None


def cancel_pending(account_id: int) -> None:
    """取消该账号遗留的排队 / 运行中任务，保证自检从干净状态开始。"""
    for item in call("GET", f"/api/accounts/{account_id}/runs?limit=10"):
        if item["status"] in ("queued", "running"):
            try:
                call("POST", f"/api/runs/{item['id']}/cancel")
            except RuntimeError:
                pass


def main() -> None:
    global token
    print(f"目标平台: {BASE}\n")
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    print("1. 平台与浏览器环境")
    info = call("GET", "/api/system/info")
    browser = info["browser"]
    check("Playwright 可用", browser["playwright"], browser.get("message", ""))
    check("浏览器通道可用", len(browser["channels"]) > 0, str(browser["channels"]))
    channels = ", ".join(c["value"] for c in browser["channels"])
    print(f"       可用通道: {channels}")

    platforms = call("GET", "/api/platforms")
    demo = next((p for p in platforms if p["code"] == "demo"), None)
    if not demo:
        templates = call("GET", "/api/platforms/templates")
        tpl = next(t for t in templates if t["code"] == "demo")
        demo = call("POST", "/api/platforms", json={"name": tpl["name"], "template_code": "demo"})
    check("演示平台就绪", bool(demo), str(demo)[:120])
    check("平台登录步骤已配置", len(demo["login_steps"]) >= 4, str(len(demo["login_steps"])))
    templates = call("GET", "/api/platforms/templates")
    print(f"       平台模板 {len(templates)} 个: {', '.join(t['name'] for t in templates)}")

    print("\n2. 平台账号维护（账号 / 密码 / 店铺名称）")
    accounts = call("GET", "/api/credentials")
    account = next((a for a in accounts if a["name"] == "演示店铺A"), None)
    if not account:
        account = call("POST", "/api/credentials", json={
            "name": "演示店铺A", "platform_id": demo["id"], "shop_name": "演示旗舰店",
            "username": "demo", "password": "123456", "remark": "登录自检用",
        })
    else:
        account = call("PUT", f"/api/credentials/{account['id']}", json={
            "platform_id": demo["id"], "username": "demo", "password": "123456",
        })
    check("账号已归入平台", account["platform_id"] == demo["id"])
    check("密码加密保存", account["password_set"] and not account.get("password"))

    print("\n3. 无头浏览器登录 -> Cookie 入库")
    before = call("GET", f"/api/accounts/{account['id']}")["login_status"]
    run = call("POST", f"/api/accounts/{account['id']}/login", json={"headless": True})
    check("登录任务类型拆分", run["kind"] == "login" and run["credential_name"] == "演示店铺A")
    check("密码未写入任务参数", "123456" not in json.dumps(run["params"], ensure_ascii=False))
    finished = wait_run(run["id"])
    check("登录执行成功", finished["status"] == "success", (finished.get("error") or "")[:300])
    logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
    check("日志包含浏览器启动", "浏览器已启动" in logs, logs[-300:])
    details = call("GET", f"/api/accounts/{account['id']}")
    check("Cookie 已加密入库", details["cookie_count"] > 0, f"count={details['cookie_count']}")
    check("登录态标记为有效", details["login_status"] == "valid", details["login_status"])
    print(f"       账号状态 {before} -> {details['login_status']}，Cookie {details['cookie_count']} 个，"
          f"过期时间 {details['cookie_expire_at'] or '会话级'}")

    cookie = call("GET", f"/api/accounts/{account['id']}/cookie")
    check("Cookie 可查看", cookie["count"] > 0 and "MOCK_SESSION" in cookie["names"], str(cookie["names"]))
    check("Cookie 摘要含请求头", "MOCK_SESSION=" in cookie["cookie_string"])

    print("\n4. 登录态自动检测")
    check_run = call("POST", f"/api/accounts/{account['id']}/check")
    check("检测任务类型拆分", check_run["kind"] == "check")
    checked = wait_run(check_run["id"])
    check("检测执行成功", checked["status"] == "success", (checked.get("error") or "")[:200])
    result = checked.get("result") or {}
    check("检测结果有效", bool(result.get("valid")), json.dumps(result, ensure_ascii=False)[:200])
    print(f"       检测结论: {result.get('reason')}")

    print("\n5. 业务脚本复用 Cookie 调用取数接口")
    script_list = call("GET", "/api/scripts?keyword=取数")
    if script_list["items"]:
        script_id = script_list["items"][0]["id"]
        check("内置脚本已隐藏", all(not s["builtin"] for s in script_list["items"]))
    else:
        with open(ROOT / "backend" / "examples" / "demo_cookie_fetch.py", "rb") as fh:
            imported = call("POST", "/api/scripts/import",
                            files={"file": ("demo_cookie_fetch.py", fh, "text/x-python")},
                            data={"name": "示例-Cookie取数", "category": "示例脚本",
                                  "required_credentials": "演示店铺A", "timeout_seconds": "300",
                                  "params_template": json.dumps({"base_url": BASE, "account": "演示店铺A", "size": 8},
                                                                 ensure_ascii=False)})
        script_id = imported["script"]["id"]
        check("业务脚本导入成功", script_id > 0)

    business = call("POST", f"/api/scripts/{script_id}/run",
                    json={"params": {"base_url": BASE, "account": "演示店铺A", "size": 8}, "wait_seconds": 180})
    check("业务任务类型为 run", business["kind"] == "run")
    check("取数执行成功", business["status"] == "success", (business.get("error") or "")[:300])
    data = business.get("result") or {}
    if isinstance(data, dict) and "result" in data:
        data = data["result"] or {}
    check("取到订单数据", (data.get("订单数") or 0) > 0, json.dumps(data, ensure_ascii=False)[:200])
    check("取数使用登录店铺", data.get("店铺") == "demo", str(data.get("店铺")))
    print(f"       取数结果: 订单 {data.get('订单数')} 条，合计 {data.get('合计金额')} 元，店铺 {data.get('店铺')}")

    print("\n6. 异常场景：错误密码")
    # 这里只看「自动登录」通道本身的结果，先把通道收窄成只有自动登录（否则失败会自动降级到人工通道，
    # 平台会弹出浏览器窗口等待人工介入），验证完再恢复原来的通道配置。
    demo_platform = next(p for p in call("GET", "/api/platforms") if p["id"] == demo["id"])
    original_channels = demo_platform.get("login_channels") or ["auto", "yingdao", "manual"]
    call("PUT", f"/api/platforms/{demo['id']}", json={"login_channels": ["auto"]})
    try:
        bad = next((a for a in call("GET", "/api/credentials") if a["name"] == "演示店铺B"), None)
        if not bad:
            bad = call("POST", "/api/credentials", json={
                "name": "演示店铺B", "platform_id": demo["id"], "shop_name": "错误密码店",
                "username": "demo", "password": "wrong-password",
            })
        else:
            bad = call("PUT", f"/api/credentials/{bad['id']}", json={"password": "wrong-password"})
        cancel_pending(bad["id"])
        bad_run = wait_run(call("POST", f"/api/accounts/{bad['id']}/login", json={"headless": True})["id"])
        check("错误密码登录失败", bad_run["status"] == "failed")
        bad_detail = call("GET", f"/api/accounts/{bad['id']}")
        check("失效状态已回写", bad_detail["login_status"] == "invalid", bad_detail["login_status"])
        error_text = (bad_run.get("error") or "") + json.dumps(bad_run.get("result") or {}, ensure_ascii=False)
        check("失败原因可读", "登录失败" in error_text, error_text[:200])
        print(f"       失败信息: {error_text.strip().splitlines()[-1][:160]}")
    finally:
        call("PUT", f"/api/platforms/{demo['id']}", json={"login_channels": original_channels})

    print("\n7. 冗余机制：无头登录失败 → 按登录通道自动降级到人工登录")
    platform_detail = next(p for p in call("GET", "/api/platforms") if p["id"] == demo["id"])
    original_timeout = platform_detail.get("manual_timeout") or 180
    original_channels = platform_detail.get("login_channels") or ["auto", "yingdao", "manual"]
    original_success = platform_detail.get("success_check") or {}
    # 通道收窄为「自动登录 → 人工登录」并调短人工等待；
    # 成功判定临时改成一个永远不会出现的元素：这样窗口里有没有人（或有没有旧登录态）都不影响
    # 「人工登录未完成 → 判失败」这条断言的可重复性。
    call("PUT", f"/api/platforms/{demo['id']}", json={
        "manual_timeout": 12,
        "login_channels": ["auto", "manual"],
        "success_check": {"type": "element", "value": "#人工登录不会出现的元素", "timeout": 3000},
    })
    try:
        fallback_account = next(
            (a for a in call("GET", "/api/credentials") if a["name"] == "演示店铺C-转人工"), None
        )
        if not fallback_account:
            fallback_account = call("POST", "/api/credentials", json={
                "name": "演示店铺C-转人工", "platform_id": demo["id"], "shop_name": "转人工演示店",
                "username": "demo", "password": "wrong-password",
                "login_headless": True, "fallback_manual_login": True,
            })
        else:
            call("PUT", f"/api/credentials/{fallback_account['id']}", json={"password": "wrong-password"})
        cancel_pending(fallback_account["id"])

        first = wait_run(call("POST", f"/api/accounts/{fallback_account['id']}/login",
                              json={"headless": True})["id"], 300)
        check("无头登录失败", first["status"] == "failed")
        check("失败任务标注了自动登录通道",
              (first.get("params") or {}).get("_login_channel") == "auto",
              str((first.get("params") or {}).get("_login_channel")))
        check("失败信息提示将转人工", "自动转人工" in ((first.get("error") or "") + json.dumps(
            first.get("result") or {}, ensure_ascii=False)), (first.get("error") or "")[:160])

        history = call("GET", f"/api/accounts/{fallback_account['id']}/runs?limit=10")

        def manual_runs_of(items):
            """只认本次降级链路（origin 指向本次的无头登录任务）发起的人工任务。"""
            return [
                r for r in items
                if (r.get("params") or {}).get("_login_channel") == "manual"
                and ((r.get("params") or {}).get("_login_chain") or {}).get("origin") == f"任务 #{first['id']}"
            ]

        fallback_runs = manual_runs_of(history)
        check("已自动发起人工登录任务", len(fallback_runs) == 1, f"found={len(fallback_runs)}")
        if fallback_runs:
            fb = fallback_runs[0]
            check("人工任务为有头模式", (fb.get("params") or {}).get("headless") is False)
            check("人工任务限定在平台所在机器", "local" in (fb.get("required_tags") or []),
                  str(fb.get("required_tags")))
            check("人工任务链路可追溯",
                  ((fb.get("params") or {}).get("_login_chain") or {}).get("origin") == f"任务 #{first['id']}",
                  str((fb.get("params") or {}).get("_login_chain")))
            fb_logs = wait_until(
                lambda: (lambda text: text if "【人工模式】" in text else None)(
                    call("GET", f"/api/runs/{fb['id']}/logs")["text"]
                ),
                timeout=60,
            )
            check("人工任务日志提示弹出窗口", bool(fb_logs), (fb_logs or "")[-200:])

        account_state = call("GET", f"/api/accounts/{fallback_account['id']}")
        check("账号状态标记为等待人工", account_state["login_status"] == "manual", account_state["login_status"])
        check("账号状态里提示找浏览器窗口", "人工" in (account_state["last_login_msg"] or ""),
              account_state["last_login_msg"])

        overview = call("GET", "/api/accounts/overview")
        check("总览统计等待人工账号", overview["manual"] >= 1, str(overview["manual"]))

        # 人工登录也会超时失败，但链路已经走到尽头，不应再无限降级
        if fallback_runs:
            fallback_final = wait_run(fallback_runs[0]["id"], 300)
            check("人工登录未完成时判定失败", fallback_final["status"] == "failed", fallback_final["status"])
            check("人工失败原因可读",
                  "人工登录未完成" in ((fallback_final.get("error") or "") + json.dumps(
                      fallback_final.get("result") or {}, ensure_ascii=False)),
                  (fallback_final.get("error") or "")[:160])
        final_history = call("GET", f"/api/accounts/{fallback_account['id']}/runs?limit=10")
        fallback_again = manual_runs_of(final_history)
        check("不会无限降级（人工任务只发起一次）", len(fallback_again) == 1, f"found={len(fallback_again)}")
        final_state = call("GET", f"/api/accounts/{fallback_account['id']}")
        check("人工失败后账号回到失效状态", final_state["login_status"] == "invalid", final_state["login_status"])
    finally:
        call("PUT", f"/api/platforms/{demo['id']}", json={
            "manual_timeout": original_timeout,
            "login_channels": original_channels,
            "success_check": original_success,
        })

    print("\n8. 任务记录按类型筛选")
    login_runs = call("GET", "/api/runs?kind=login&page_size=50")
    check("可按登录任务筛选", all(r["kind"] == "login" for r in login_runs["items"]) and login_runs["total"] > 0)
    run_runs = call("GET", "/api/runs?kind=run&page_size=50")
    check("可按业务任务筛选", all(r["kind"] == "run" for r in run_runs["items"]) and run_runs["total"] > 0)
    overview = call("GET", "/api/accounts/overview")
    check("账号总览统计", overview["total"] >= 2 and overview["valid"] >= 1,
          json.dumps(overview, ensure_ascii=False)[:200])
    print(f"       账号总览: 共 {overview['total']} 个，有效 {overview['valid']}，失效 {overview['invalid']}，"
          f"可用浏览器节点 {overview['browser_node_count']}")

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
