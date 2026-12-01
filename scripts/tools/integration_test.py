# -*- coding: utf-8 -*-
"""集成凭据自检：影刀开放接口 / 钉钉开放平台（全局配置 → 平台复用 → 脚本内使用）。

覆盖：
  1. 凭据元信息与字段定义；
  2. 影刀 AppKey/Secret 保存（加密、不回显、留空沿用）、测一次 accessToken；
  3. 钉钉 CorpId/AppKey/AppSecret + 群机器人保存与测试（发一条测试群消息）；
  4. 平台影刀通道回落到全局凭据（平台只填任务/应用 uuid 也能跑通登录）；
  5. 业务脚本里 sp_sdk.dingtalk() 读在线表 / 回写 / 群通知（对着平台内置的假钉钉跑）。

自检会临时把凭据指向平台内置的假影刀云 / 假钉钉，跑完恢复原值。

用法：python tools/integration_test.py [http://127.0.0.1:8000]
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
        raise RuntimeError(f"{method} {path} -> {resp.status_code} {resp.text[:400]}")
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.content


def wait_run(run_id: int, timeout: int = 300) -> dict:
    deadline = time.time() + timeout
    run = {}
    while time.time() < deadline:
        run = call("GET", f"/api/runs/{run_id}")
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(1.5)
    return run


def integration_of(key: str) -> dict:
    return next(item for item in call("GET", "/api/integrations")["items"] if item["key"] == key)


def save(key: str, values: dict, clear: list[str] | None = None) -> dict:
    return call("PUT", f"/api/integrations/{key}", json={"values": values, "clear": clear or []})


def snapshot(key: str) -> dict:
    """记录当前凭据（含明文密钥），跑完自检后原样恢复。"""
    item = integration_of(key)
    values = {name: value for name, value in (item.get("values") or {}).items()
              if not name.endswith(("_set", "_masked"))}
    for name, value in (call("POST", f"/api/integrations/{key}/reveal", json={})["values"] or {}).items():
        if value:
            values[name] = value
    return {name: value for name, value in values.items() if value not in ("", None)}


def restore(key: str, values: dict) -> None:
    fields = [field["key"] for field in integration_of(key)["fields"]]
    save(key, values or {}, clear=[name for name in fields if not (values or {}).get(name)])


def mock_messages() -> list[dict]:
    return call("GET", "/mock/dingtalk/_messages")["items"]


def main() -> None:
    global token
    print(f"目标平台: {BASE}\n")
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    print("1. 集成凭据元信息")
    items = call("GET", "/api/integrations")["items"]
    check("内置影刀、钉钉与 Cookie 落库三组配置",
          {"yingdao", "dingtalk", "cookie_sink"}.issubset({item["key"] for item in items}),
          str([item["key"] for item in items]))
    dingtalk_schema = next(item for item in items if item["key"] == "dingtalk")
    field_keys = [field["key"] for field in dingtalk_schema["fields"]]
    for name in ("corp_id", "app_key", "app_secret", "robot_webhook"):
        check(f"钉钉字段含 {name}", name in field_keys, str(field_keys))
    check("密钥字段标了 password 类型",
          all(field.get("type") == "password" for field in dingtalk_schema["fields"]
              if field["key"] in ("app_secret", "robot_secret")))

    backup = {item["key"]: snapshot(item["key"]) for item in items}

    print("\n2. 影刀开放接口凭据")
    saved = save("yingdao", {"access_key_id": "mock-access-key", "access_key_secret": "mock-access-secret",
                             "domain": f"{BASE}/mock/yingdao"})
    check("保存后标记为已配置", saved["ready"] is True, saved.get("reason") or "")
    check("accessKeySecret 不回显（只标记已配置 + 掩码）",
          "access_key_secret" not in saved["values"] and saved["values"].get("access_key_secret_set") is True,
          json.dumps(saved["values"], ensure_ascii=False))
    kept = save("yingdao", {"access_key_id": "mock-access-key", "domain": f"{BASE}/mock/yingdao"})
    check("留空密钥时沿用原密钥", kept["values"].get("access_key_secret_set") is True)
    result = call("POST", "/api/integrations/yingdao/test", json={})
    check("影刀凭据测试通过（取到 accessToken）", result["ok"] is True, result["message"])
    print(f"       {result['message']}")

    print("\n3. 钉钉开放平台凭据")
    saved = save("dingtalk", {
        "corp_id": "dingmock123456", "app_key": "mock-app-key", "app_secret": "mock-app-secret",
        "agent_id": "1000001", "default_user_ids": "user001,user002",
        "robot_webhook": f"{BASE}/mock/dingtalk/robot/send?access_token=mock-token",
        "robot_secret": "SECmocksecret",
        "base_url": f"{BASE}/mock/dingtalk", "oapi_url": f"{BASE}/mock/dingtalk",
    })
    check("钉钉凭据齐全", saved["ready"] is True, saved.get("reason") or "")
    check("AppSecret 不回显", "app_secret" not in saved["values"]
          and saved["values"].get("app_secret_set") is True)
    before = len(mock_messages())
    result = call("POST", "/api/integrations/dingtalk/test", json={})
    check("钉钉凭据测试通过（accessToken + 测试群消息）", result["ok"] is True, result["message"])
    print(f"       {result['message']}")
    messages = mock_messages()
    check("假钉钉收到了测试群消息", len(messages) > before and messages[-1]["type"] == "robot",
          json.dumps(messages[-1:], ensure_ascii=False)[:200])

    print("\n4. 平台影刀通道回落全局凭据")
    demo = next(p for p in call("GET", "/api/platforms") if p["code"] == "demo")
    original_channels = demo.get("login_channels")
    original_api = demo.get("yingdao_api")
    account = next((a for a in call("GET", "/api/credentials") if a["name"] == "集成凭据测试账号"), None)
    payload = {"name": "集成凭据测试账号", "platform_id": demo["id"], "shop_name": "集成凭据测试店",
               "username": "demo-global", "password": "123456", "login_headless": True}
    account = call("PUT", f"/api/credentials/{account['id']}", json=payload) if account else \
        call("POST", "/api/credentials", json=payload)
    try:
        # 平台级只填任务/应用 uuid（AppKey/Secret 走全局）
        call("PUT", f"/api/platforms/{demo['id']}", json={
            "login_channels": ["yingdao"],
            "yingdao_api": {"mode": "openapi", "schedule_uuid": "mock-schedule-uuid",
                            "robot_uuid": "mock-robot-uuid", "output_param": "cookies",
                            "poll_interval": 1, "timeout": 60},
        })
        for item in call("GET", f"/api/accounts/{account['id']}/runs?limit=5"):
            if item["status"] in ("queued", "running"):
                call("POST", f"/api/runs/{item['id']}/cancel")
        run = wait_run(call("POST", f"/api/accounts/{account['id']}/login",
                            json={"channel": "yingdao"})["id"], 240)
        check("平台只填 uuid 也能走影刀开放接口登录", run["status"] == "success",
              (run.get("error") or "")[:240])
        logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
        check("用的是全局配置里的调用域名", f"{BASE}/mock/yingdao" in logs, logs[:300])
        state = call("GET", f"/api/accounts/{account['id']}")
        check("Cookie 已入库", state["cookie_count"] >= 1, str(state["cookie_count"]))

        print("   4.1 全局凭据缺失时改走人工登录（不阻断）")
        save("yingdao", {}, clear=["access_key_id", "access_key_secret"])
        fallback_run = call("POST", f"/api/accounts/{account['id']}/login", json={"channel": "yingdao"})
        fallback_params = fallback_run.get("params") or {}
        fallback_chain = fallback_params.get("_login_chain") or {}
        check("影刀缺凭据时不报错，按链路改用可用通道", fallback_run["id"] > 0)
        check("实际改用人工登录通道", fallback_params.get("_login_channel") == "manual",
              str(fallback_params.get("_login_channel")))
        check("任务里写明了跳过影刀的原因", "影刀" in (fallback_chain.get("note") or ""),
              str(fallback_chain.get("note")))
        call("POST", f"/api/runs/{fallback_run['id']}/cancel")  # 人工任务会等人，直接取消

        print("   4.2 恢复全局凭据后脚本内可直接调用")
        save("yingdao", {"access_key_id": "mock-access-key", "access_key_secret": "mock-access-secret",
                         "domain": f"{BASE}/mock/yingdao"})
        script_id = 0
        existing = [s for s in call("GET", "/api/scripts?keyword=钉钉在线表")["items"]
                    if s["name"] == "示例-钉钉在线表同步"]
        if existing:
            script_id = existing[0]["id"]
        else:
            with open(ROOT / "backend" / "examples" / "demo_dingtalk_sync.py", "rb") as fh:
                imported = call("POST", "/api/scripts/import",
                                files={"file": ("demo_dingtalk_sync.py", fh, "text/x-python")},
                                data={"name": "示例-钉钉在线表同步", "category": "示例脚本",
                                      "tags": "钉钉,在线表,通知", "timeout_seconds": "300",
                                      "params_template": json.dumps(
                                          {"workbook_id": "mock-workbook", "sheet_id": "Sheet1",
                                           "read_range": "A1:D10", "write_cell": "F2", "notify": 1},
                                          ensure_ascii=False)})
            script_id = imported["script"]["id"]
        check("钉钉示例脚本已导入", script_id > 0)
        before = len(mock_messages())
        run = wait_run(call("POST", f"/api/scripts/{script_id}/run",
                            json={"params": {"workbook_id": "mock-workbook", "sheet_id": "Sheet1",
                                             "read_range": "A1:D10", "write_cell": "F2", "notify": 1,
                                             "base_url": BASE},
                                  "wait_seconds": 120})["id"], 240)
        check("脚本运行成功（读在线表 + 回写 + 群通知）", run["status"] == "success",
              (run.get("error") or "")[:240])
        logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
        check("脚本日志显示读到在线表数据", "从钉钉在线表读到" in logs, logs[-300:])
        check("脚本日志显示已回写", "已回写" in logs, logs[-300:])
        check("脚本日志显示已发群通知", "已发送钉钉群通知" in logs, logs[-300:])
        messages = mock_messages()
        kinds = [item["type"] for item in messages[before:]]
        check("假钉钉收到在线表回写与群消息", "sheet_write" in kinds and "robot" in kinds, str(kinds))
        result = call("GET", f"/api/runs/{run['id']}").get("result") or {}
        check("脚本结果里带回统计数据",
              int(result.get("读取行数") or 0) > 0 and "取数条数" in result,
              json.dumps(result, ensure_ascii=False)[:200])
    finally:
        call("PUT", f"/api/platforms/{demo['id']}",
             json={"login_channels": original_channels, "yingdao_api": original_api or {}})
        for key, values in backup.items():
            restore(key, values)
        account = next((a for a in call("GET", "/api/credentials") if a["name"] == "集成凭据测试账号"), None)
        if account:
            call("DELETE", f"/api/credentials/{account['id']}")

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
