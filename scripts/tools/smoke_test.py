# -*- coding: utf-8 -*-
"""端到端冒烟测试：验证平台主要接口是否可用。

用法：
    python tools/smoke_test.py [http://127.0.0.1:8000]
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[2]
TOKEN = ""

passed, failed = 0, 0


def check(name: str, condition: bool, extra: str = "") -> None:
    global passed, failed
    if condition:
        passed += 1
        print(f"  [OK]   {name}")
    else:
        failed += 1
        print(f"  [FAIL] {name} {extra}")


def call(method: str, path: str, **kwargs):
    headers = kwargs.pop("headers", {})
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    resp = requests.request(method, BASE + path, headers=headers, timeout=60, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {resp.status_code} {resp.text[:300]}")
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.content


def main() -> None:
    global TOKEN
    print(f"目标平台: {BASE}\n")

    print("1. 健康检查与登录")
    check("health", call("GET", "/api/system/health")["ok"])
    data = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})
    TOKEN = data["token"]
    check("login", bool(TOKEN))
    info = call("GET", "/api/system/info")
    check("system info", info["app_name"] != "")
    print(f"       版本 {info['version']} / 节点 {info['workers']['total']} 个 / 局域网 {info['access_urls']}")

    print("2. 店铺账号（凭证库）")
    cred_name = "冒烟测试账号"
    existing = [c for c in call("GET", "/api/credentials") if c["name"] == cred_name]
    if existing:
        cred = call("PUT", f"/api/credentials/{existing[0]['id']}", json={"password": "pwd-123", "username": "smoke_user"})
    else:
        cred = call("POST", "/api/credentials", json={
            "name": cred_name, "platform": "淘宝", "shop_name": "冒烟店铺",
            "username": "smoke_user", "password": "pwd-123", "extra": {"cookie": "abc"},
        })
    check("credential created", cred["id"] > 0)
    revealed = call("POST", f"/api/credentials/{cred['id']}/reveal")
    check("credential decrypt", revealed["password"] == "pwd-123")
    check("credential extra", revealed["extra"].get("cookie") == "abc")

    print("3. 导入示例脚本（影刀转换入口）")
    script = call("GET", "/api/scripts?keyword=订单采集")
    if script["items"]:
        script_id = script["items"][0]["id"]
        check("script exists", True)
    else:
        with open(ROOT / "backend" / "examples" / "demo_order_collect.py", "rb") as fh:
            files = {"file": ("demo_order_collect.py", fh, "text/x-python")}
            form = {
                "name": "示例-订单采集",
                "category": "示例",
                "tags": "示例,订单",
                "params_template": json.dumps({"keyword": "旗舰店", "max_count": 3}, ensure_ascii=False),
                "required_credentials": "冒烟测试账号",
                "timeout_seconds": "120",
            }
            result = call("POST", "/api/scripts/import", files=files, data=form)
        script_id = result["script"]["id"]
        check("script imported", script_id > 0)
        print(f"       识别结果: type={result['detected']['type']} entry={result['detected']['entrypoint']} 方式={result['detected']['detected_by']}")

    detail = call("GET", f"/api/scripts/{script_id}")
    check("runtime files generated", any(f["name"] == "_sp_runner.py" for f in detail["files"]))

    print("4. 触发执行并等待结果")
    run = call("POST", f"/api/scripts/{script_id}/run", json={
        "params": {"keyword": "冒烟测试", "max_count": 3},
        "wait_seconds": 120,
    })
    check("run finished", run["status"] in ("success", "failed"), f"status={run['status']}")
    check("run success", run["status"] == "success", f"error={run.get('error','')[:200]}")
    print(f"       任务 #{run['id']} 状态={run['status']} 耗时={run['duration_ms']}ms")
    print(f"       返回结果: {json.dumps(run.get('result'), ensure_ascii=False)[:220]}")
    logs = call("GET", f"/api/runs/{run['id']}/logs")
    check("logs captured", "采集完成" in logs["text"], logs["text"][-200:])

    print("5. 并行触发 3 个任务")
    batch = call("POST", "/api/scripts/batch-run", json={
        "script_ids": [script_id, script_id, script_id],
        "params": {"keyword": "并行", "max_count": 2},
    })
    check("batch created", batch["count"] == 3)
    deadline = time.time() + 180
    states = []
    while time.time() < deadline:
        states = [call("GET", f"/api/runs/{r['id']}")["status"] for r in batch["runs"]]
        if all(s not in ("queued", "running") for s in states):
            break
        time.sleep(1.5)
    check("three parallel runs finished", all(s == "success" for s in states), str(states))
    print(f"       3 个任务最终状态: {states}")

    print("6. 定时任务")
    schedules = call("GET", "/api/schedules")
    mine = [s for s in schedules if s["name"] == "冒烟测试定时任务"]
    payload = {"name": "冒烟测试定时任务", "script_id": script_id, "cron": "0 3 * * *",
               "params": {"keyword": "定时", "max_count": 2}, "enabled": True, "concurrency_policy": "skip"}
    sched = call("PUT", f"/api/schedules/{mine[0]['id']}", json=payload) if mine else call("POST", "/api/schedules", json=payload)
    check("schedule saved", bool(sched["next_run_at"]), str(sched.get("next_run_at")))
    preview = call("POST", "/api/schedules/preview", json={"cron": "*/30 9-18 * * 1-5"})
    check("cron preview", len(preview["next_fire_times"]) == 5)
    print(f"       {preview['description']} -> {preview['next_fire_times'][0]}")

    print("7. 通知通道与规则")
    channels = call("GET", "/api/notifications/channels")
    check("channel schema", len(channels) >= 6)
    notif_name = "冒烟测试-群通知"
    notifs = [n for n in call("GET", "/api/notifications") if n["name"] == notif_name]
    if notifs:
        notif = notifs[0]
    else:
        notif = call("POST", "/api/notifications", json={
            "name": notif_name, "channel": "wecom",
            "config": {"webhook": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=smoke-test"},
            "remark": "冒烟测试用，可删除",
        })
    check("notification created", notif["id"] > 0)
    check("notification config masked", notif["config"]["webhook"] == "******")
    rules = [r for r in call("GET", "/api/notify-rules") if r["name"] == "冒烟测试规则"]
    if not rules:
        rule = call("POST", "/api/notify-rules", json={
            "name": "冒烟测试规则", "script_id": None, "notification_ids": [notif["id"]],
            "events": ["failed", "timeout"], "include_result": True, "enabled": False,
        })
        check("notify rule created", rule["id"] > 0)
    else:
        check("notify rule exists", True)

    print("8. 执行节点与导出")
    workers = call("GET", "/api/workers")
    check("local worker online", any(w["is_local"] for w in workers))
    package = call("GET", f"/api/scripts/{script_id}/export")
    check("script export zip", isinstance(package, bytes) and len(package) > 200)
    settings = call("GET", "/api/system/settings")
    check("runtime settings", "yingdao_run_template" in settings)

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
