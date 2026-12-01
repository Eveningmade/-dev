# -*- coding: utf-8 -*-
"""登录通道降级链 + 取数前 Cookie 预检 全链路自检。

覆盖：
  1. 自动登录失败 → 自动改走影刀流程登录 → 拿到 Cookie 并入库
  2. 影刀通道被禁用 / 不可用时 → 自动转人工登录（弹出浏览器窗口）
  3. 取数任务发现数据库 Cookie 失效 → 发提醒 + 自动按链路获取 Cookie
  4. 链路不会无限重试、账号状态与提示信息正确

用法：python tools/login_chain_test.py [http://127.0.0.1:8000]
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


def wait_run(run_id: int, timeout: int = 300) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = call("GET", f"/api/runs/{run_id}")
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(1.5)
    return {}


def wait_until(fn, timeout: int = 180, interval: float = 2.0):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    return last


def account_runs(account_id: int, limit: int = 12) -> list[dict]:
    return call("GET", f"/api/accounts/{account_id}/runs?limit={limit}")


def channel_of(run: dict) -> str:
    return ((run.get("params") or {}).get("_login_channel")) or "auto"


def ensure_account(name: str, platform_id: int, username: str, password: str, **extra) -> dict:
    accounts = call("GET", "/api/credentials")
    account = next((a for a in accounts if a["name"] == name), None)
    payload = {
        "name": name, "platform_id": platform_id, "shop_name": name,
        "username": username, "password": password, "login_headless": True,
        **extra,
    }
    if account:
        call("PUT", f"/api/credentials/{account['id']}", json=payload)
        account.update(payload)
        return account
    return call("POST", "/api/credentials", json=payload)


def main() -> None:
    global token
    print(f"目标平台: {BASE}\n")
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    platform_meta = call("GET", "/api/platforms/meta")
    check("平台元信息含登录通道", len(platform_meta["channels"]) == 3, str(len(platform_meta["channels"])))
    check("影刀登录默认配置可用", "url" in platform_meta["yingdao_api_default"])

    platforms = call("GET", "/api/platforms")
    demo = next(p for p in platforms if p["code"] == "demo")
    original = {
        "login_steps": demo["login_steps"],
        "login_channels": demo.get("login_channels"),
        "yingdao_api": demo.get("yingdao_api"),
        "manual_timeout": demo.get("manual_timeout") or 180,
    }

    # 故意让内置自动登录失败（选择器写错 + 超时 2 秒），用于验证降级
    broken_steps = [
        {"action": "goto", "url": demo["login_url"]},
        {"action": "fill", "selector": "#username-not-exist", "value": "{{account.username}}", "timeout": 2000},
        {"action": "fill", "selector": "#password", "value": "{{account.password}}", "timeout": 3000},
        {"action": "click", "selector": "#login-btn", "timeout": 3000},
        {"action": "wait_url", "value": "/mock/home", "timeout": 3000},
    ]
    # 模拟「影刀登录流程」的 HTTP 接口（后面几节复用同一份配置）
    mock_http_api = {
        "url": f"{BASE}/mock/yingdao/login",
        "method": "POST",
        "body_type": "json",
        "body": {
            "username": "{{username}}",
            "password": "{{password}}",
            "shop": "{{shop_name}}",
            "platform": "{{platform_code}}",
            # 让模拟的影刀流程慢 12 秒：这样「链路进行中」是确定性的，
            # 才能稳定验证「链路进行中提交的取数任务会排队等 Cookie 恢复」
            "delay": 12,
        },
        "timeout": 30,
        "retry": 0,
        "success_path": "code",
        "success_value": 0,
        "message_path": "message",
        "cookie_path": "data.cookies",
        "cookie_string_path": "data.cookie_string",
    }
    call("PUT", f"/api/platforms/{demo['id']}", json={
        "login_steps": broken_steps,
        "login_channels": ["auto", "yingdao", "manual"],
        "manual_timeout": 15,
        "yingdao_api": mock_http_api,
    })

    try:
        print("\n1. 自动登录失败 → 自动改走影刀流程登录")
        account_a = ensure_account("链路测试A-影刀", demo["id"], "demo", "123456")
        first = wait_run(call("POST", f"/api/accounts/{account_a['id']}/login", json={"headless": True})["id"], 240)
        check("自动登录（无头）失败", first["status"] == "failed", first["status"])
        check("自动任务通道标记为 auto", channel_of(first) == "auto", channel_of(first))

        history = account_runs(account_a["id"])
        yingdao_runs = [r for r in history if channel_of(r) == "yingdao"]
        check("已自动改走影刀流程登录", len(yingdao_runs) == 1, f"found={len(yingdao_runs)}")
        if yingdao_runs:
            yingdao_run = wait_run(yingdao_runs[0]["id"], 240)
            check("影刀流程登录成功", yingdao_run["status"] == "success", (yingdao_run.get("error") or "")[:200])
            chain = ((yingdao_run.get("params") or {}).get("_login_chain") or {}).get("channels") or []
            check("链路顺序正确（auto→yingdao→manual）", chain == ["auto", "yingdao", "manual"], str(chain))
            logs = call("GET", f"/api/runs/{yingdao_run['id']}/logs")["text"]
            check("影刀调用日志可见", "调用影刀流程" in logs, logs[:200])
        state = call("GET", f"/api/accounts/{account_a['id']}")
        check("Cookie 已入库", state["cookie_count"] >= 1, str(state["cookie_count"]))
        check("账号登录态恢复为有效", state["login_status"] == "valid", state["login_status"])

        print("\n2. 影刀通道不可用时 → 自动转人工登录")
        account_b = ensure_account("链路测试B-人工", demo["id"], "demo", "wrong-password",
                                   disabled_channels=["yingdao"])
        wait_run(call("POST", f"/api/accounts/{account_b['id']}/login", json={"headless": True})["id"], 240)
        history_b = account_runs(account_b["id"])
        manual_runs = [r for r in history_b if channel_of(r) == "manual"]
        check("影刀被禁用后直接转人工登录", len(manual_runs) == 1, f"found={len(manual_runs)}")
        if manual_runs:
            manual = call("GET", f"/api/runs/{manual_runs[0]['id']}")
            check("人工任务为有头模式", (manual.get("params") or {}).get("headless") is False)
            check("人工任务限定在平台所在机器", "local" in (manual.get("required_tags") or []),
                  str(manual.get("required_tags")))

            def manual_log_ready():
                text = call("GET", f"/api/runs/{manual['id']}/logs")["text"]
                return text if "【人工模式】" in text else None

            # 人工任务刚创建时可能还没开始写日志，等它打印出提示再断言
            check("人工任务日志提示弹出窗口", bool(wait_until(manual_log_ready, timeout=60, interval=1.0)))
        state_b = call("GET", f"/api/accounts/{account_b['id']}")
        check("账号状态为等待人工登录", state_b["login_status"] == "manual", state_b["login_status"])
        check("账号提示里包含人工说明", "人工" in (state_b["last_login_msg"] or ""), state_b["last_login_msg"])

        print("\n3. 取数任务发现 Cookie 失效 → 提醒 + 自动按链路获取")
        call("POST", f"/api/accounts/{account_a['id']}/clear-cookie")
        state = call("GET", f"/api/accounts/{account_a['id']}")
        check("已清空 Cookie（模拟过期）", state["cookie_count"] == 0, str(state["cookie_count"]))

        fetch_script = next(
            (s for s in call("GET", "/api/scripts?page_size=200")["items"] if s["name"] == "示例-Cookie取数"),
            None,
        )
        check("存在依赖账号 Cookie 的示例脚本", fetch_script is not None)
        if fetch_script:
            run = wait_run(call("POST", f"/api/scripts/{fetch_script['id']}/run",
                                json={"params": {"base_url": BASE, "account": "链路测试A-影刀", "size": 5},
                                      "wait_seconds": 60})["id"], 200)
            check("取数任务被拦下（不会拿到过期 Cookie 白跑）", run["status"] == "failed", run["status"])
            check("失败原因说明已自动获取 Cookie",
                  "已自动发起获取流程" in (run.get("error") or ""), (run.get("error") or "")[:240])
            logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
            check("任务日志含登录链路说明", "自动登录 → 影刀流程 → 人工登录" in logs, logs[-300:])

            # 链路进行中再提交一次取数任务：这次不直接判失败，而是排队等 Cookie 恢复
            waiting = call("POST", f"/api/scripts/{fetch_script['id']}/run",
                           json={"params": {"base_url": BASE, "account": "链路测试A-影刀", "size": 5},
                                 "wait_seconds": 5})
            check("链路进行中的取数任务不再直接判失败", waiting["status"] != "failed",
                  (waiting.get("error") or "")[:200])
            wait_logs = call("GET", f"/api/runs/{waiting['id']}/logs")["text"]
            waiting_done = wait_run(waiting["id"], 240)
            # 这条断言要覆盖两种都正确的结果（时序上二选一）：
            #   a) 领取任务时链路仍在跑 → 日志里「保持排队等待」，等 Cookie 恢复后再执行；
            #   b) 领取任务时 Cookie 已恢复（影刀流程刚好跑完）→ 直接用新 Cookie 跑成功。
            # 反例是「拿着过期 Cookie 白跑一趟」，那会直接判失败。
            waited_in_queue = "保持排队等待" in wait_logs
            print(f"       排序等待路径：{'a) 排队等待 Cookie 恢复' if waited_in_queue else 'b) Cookie 已恢复，直接执行'}"
                  f"（任务状态 {waiting_done['status']}）")
            check("取数任务始终没有拿着过期 Cookie 白跑",
                  waited_in_queue or waiting_done["status"] == "success",
                  f"queued={waited_in_queue} status={waiting_done['status']} {wait_logs[-260:]}")
            check("Cookie 恢复后排队任务自动执行成功", waiting_done["status"] == "success",
                  (waiting_done.get("error") or "")[:200])

            def fetch_state():
                state = call("GET", f"/api/accounts/{account_a['id']}")
                return state if state["login_status"] == "valid" else None

            recovered = wait_until(fetch_state, timeout=220, interval=3)
            check("链路自动完成，Cookie 已恢复", bool(recovered), "等待超时")
            if recovered:
                check("恢复后 Cookie 数量正常", recovered["cookie_count"] >= 1, str(recovered["cookie_count"]))
            history = account_runs(account_a["id"])
            channels = [channel_of(r) for r in history]
            check("该次恢复走的是影刀通道", "yingdao" in channels, str(channels))

            again = wait_run(call("POST", f"/api/scripts/{fetch_script['id']}/run",
                                  json={"params": {"base_url": BASE, "account": "链路测试A-影刀", "size": 5},
                                        "wait_seconds": 120})["id"], 200)
            check("Cookie 恢复后取数任务可直接成功", again["status"] == "success",
                  (again.get("error") or "")[:200])

        print("\n4. 链路不会无限重试")
        history_b = account_runs(account_b["id"], 20)
        channels_b = [channel_of(r) for r in history_b]
        check("账号 B 只尝试过 auto → manual", channels_b.count("manual") <= 1 and "yingdao" not in channels_b,
              str(channels_b))

        print("\n5. 影刀开放接口模式（AppKey + 任务/应用 uuid + 输出参数取 Cookie）")
        openapi_config = {
            "mode": "openapi",
            "domain": f"{BASE}/mock/yingdao",
            "access_key_id": "mock-access-key",
            "access_key_secret": "mock-access-secret",
            "schedule_uuid": "mock-schedule-uuid",
            "robot_uuid": "mock-robot-uuid",
            "params": [
                {"name": "username", "value": "{{username}}", "type": "str"},
                {"name": "password", "value": "{{password}}", "type": "str"},
                {"name": "shop_name", "value": "{{shop_name}}", "type": "str"},
            ],
            "output_param": "cookies",
            "poll_interval": 1,
            "timeout": 60,
        }
        try:
            account_c = ensure_account("链路测试C-影刀接口", demo["id"], "demo-openapi", "123456")
            call("PUT", f"/api/platforms/{demo['id']}",
                 json={"login_channels": ["yingdao"], "yingdao_api": openapi_config})
            saved = next(p for p in call("GET", "/api/platforms") if p["id"] == demo["id"])
            check("接入方式回读为开放接口", (saved.get("yingdao_api") or {}).get("mode") == "openapi",
                  str((saved.get("yingdao_api") or {}).get("mode")))
            check("accessKeySecret 不回显（只标记已配置）",
                  "access_key_secret" not in (saved.get("yingdao_api") or {})
                  and (saved.get("yingdao_api") or {}).get("access_key_secret_set") is True,
                  str((saved.get("yingdao_api") or {}).get("access_key_secret_masked")))

            run_c = wait_run(call("POST", f"/api/accounts/{account_c['id']}/login",
                                  json={"channel": "yingdao"})["id"], 240)
            check("影刀开放接口登录成功", run_c["status"] == "success", (run_c.get("error") or "")[:240])
            logs_c = call("GET", f"/api/runs/{run_c['id']}/logs")["text"]
            check("日志含获取 accessToken", "获取影刀 accessToken" in logs_c, logs_c[-200:])
            check("日志含启动任务", "oapi/dispatch/v2/task/start" in logs_c)
            check("日志含轮询任务状态", "oapi/dispatch/v2/job/query" in logs_c)
            check("日志含状态推进与输出参数解析",
                  "运行中" in logs_c and "解析到 Cookie" in logs_c, logs_c[-200:])
            state_c = call("GET", f"/api/accounts/{account_c['id']}")
            check("开放接口拿到的 Cookie 已入库", state_c["cookie_count"] >= 1, str(state_c["cookie_count"]))
            check("账号登录态为有效", state_c["login_status"] == "valid", state_c["login_status"])

            call("PUT", f"/api/credentials/{account_c['id']}", json={"password": "wrong-password"})
            bad_c = wait_run(call("POST", f"/api/accounts/{account_c['id']}/login",
                                  json={"channel": "yingdao"})["id"], 240)
            check("影刀流程异常时登录失败", bad_c["status"] == "failed", bad_c["status"])
            check("失败原因来自影刀流程",
                  "影刀流程执行异常" in ((bad_c.get("error") or "") + str(bad_c.get("result") or "")),
                  (bad_c.get("error") or "")[:240])

            print("   5.1 直接启动应用（job/start）")
            call("PUT", f"/api/platforms/{demo['id']}", json={"yingdao_api": {
                **openapi_config, "start_api": "job", "account_name": "影刀演示账号"}})
            call("PUT", f"/api/credentials/{account_c['id']}", json={"password": "123456"})
            job_run = wait_run(call("POST", f"/api/accounts/{account_c['id']}/login",
                                    json={"channel": "yingdao"})["id"], 240)
            check("直接启动应用也能拿到 Cookie", job_run["status"] == "success",
                  (job_run.get("error") or "")[:240])
            check("日志含 job/start 调用",
                  "oapi/dispatch/v2/job/start" in call("GET", f"/api/runs/{job_run['id']}/logs")["text"])

            print("   5.2 密钥与配置保护")
            call("PUT", f"/api/platforms/{demo['id']}",
                 json={"yingdao_api": {**openapi_config, "access_key_secret": ""}})
            kept = next(p for p in call("GET", "/api/platforms") if p["id"] == demo["id"])
            check("未重填密钥时沿用原密钥",
                  (kept.get("yingdao_api") or {}).get("access_key_secret_set") is True)
            call("PUT", f"/api/platforms/{demo['id']}",
                 json={"yingdao_api": {**openapi_config, "schedule_uuid": ""}})
            try:
                call("POST", f"/api/platforms/{demo['id']}/test-yingdao", json={})
                check("缺 scheduleUuid 时拒绝测试", False, "接口没有拦截")
            except RuntimeError as exc:
                check("缺 scheduleUuid 时拒绝测试并说明原因", "scheduleUuid" in str(exc), str(exc)[:200])

            print("   5.3 影刀凭据都缺失时降级人工")
            # 平台配置与「系统设置 → 集成凭据」都没配影刀凭据时，通道才应被跳过：
            # 先把全局影刀凭据备份并清空，跑完在 finally 里原样恢复（避免动到用户已配好的 AppKey）
            global_item = next(item for item in call("GET", "/api/integrations")["items"]
                               if item["key"] == "yingdao")
            global_backup = {name: value
                             for name, value in {**(global_item.get("values") or {}),
                                                 **(call("POST", "/api/integrations/yingdao/reveal",
                                                         json={})["values"] or {})}.items()
                             if value and not name.endswith(("_set", "_masked"))}
            try:
                call("PUT", "/api/integrations/yingdao", json={
                    "values": {}, "clear": ["access_key_id", "access_key_secret"]})
                call("PUT", f"/api/platforms/{demo['id']}", json={"login_channels": ["yingdao", "manual"],
                                                                 "yingdao_api": {**openapi_config,
                                                                                 "access_key_id": ""}})
                account_d = ensure_account("链路测试D-接口缺配置", demo["id"], "demo", "123456")
                fallback_d = wait_run(call("POST", f"/api/accounts/{account_d['id']}/login",
                                           json={"headless": True})["id"], 240)
                history_d = account_runs(account_d["id"])
                check("影刀凭据全都缺失时通道被跳过，直接转人工",
                      any(channel_of(r) == "manual" for r in history_d),
                      str([channel_of(r) for r in history_d]))
                check("降级后人工任务已创建", fallback_d["id"] > 0)
            finally:
                fields = [field["key"] for field in global_item["fields"]]
                call("PUT", "/api/integrations/yingdao", json={
                    "values": global_backup,
                    "clear": [name for name in fields if not global_backup.get(name)]})
        finally:
            call("PUT", f"/api/platforms/{demo['id']}",
                 json={"yingdao_api": original.get("yingdao_api"), "manual_timeout": original["manual_timeout"]})

        print("\n6. 平台没配「自动登录」步骤时：跳过自动登录，直接走影刀（不阻断）")
        call("PUT", f"/api/platforms/{demo['id']}", json={
            "login_steps": [], "login_channels": ["auto", "yingdao", "manual"],
            "yingdao_api": mock_http_api,
        })
        account_e = ensure_account("链路测试E-未配步骤", demo["id"], "demo", "123456")
        run_e = wait_run(call("POST", f"/api/accounts/{account_e['id']}/login",
                              json={"headless": True})["id"], 240)
        chain_e = (run_e.get("params") or {}).get("_login_chain") or {}
        check("自动登录没配步骤时任务照常创建（不报错）", run_e["id"] > 0)
        check("链路里自动登录被跳过（影刀 → 人工）", chain_e.get("channels") == ["yingdao", "manual"],
              str(chain_e.get("channels")))
        check("任务里写明了跳过原因", "自动登录" in (chain_e.get("note") or ""), str(chain_e.get("note")))
        check("实际执行的是影刀通道", channel_of(run_e) == "yingdao", channel_of(run_e))
        check("影刀流程照样登录成功", run_e["status"] == "success", (run_e.get("error") or "")[:200])
    finally:
        call("PUT", f"/api/platforms/{demo['id']}", json=original)
        for name in ("链路测试A-影刀", "链路测试B-人工", "链路测试C-影刀接口", "链路测试D-接口缺配置",
                     "链路测试E-未配步骤"):
            account = next((a for a in call("GET", "/api/credentials") if a["name"] == name), None)
            if account:
                call("DELETE", f"/api/credentials/{account['id']}")

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
