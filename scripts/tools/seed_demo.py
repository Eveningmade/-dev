# -*- coding: utf-8 -*-
"""初始化演示数据：演示平台账号（含无头登录）+ 示例脚本 + 定时任务，并试跑一次。

跑完后平台就是「开箱可用」的状态：能看到真实的 Cookie、一次成功的取数与一条定时任务。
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


def call(method: str, path: str, **kw):
    headers = kw.pop("headers", {})
    if token:
        headers["Authorization"] = "Bearer " + token
    resp = requests.request(method, BASE + path, headers=headers, timeout=300, **kw)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {resp.status_code} {resp.text[:200]}")
    return resp.json() if resp.headers.get("content-type", "").startswith("application/json") else resp.content


def wait_run(run_id: int, timeout: int = 300) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = call("GET", f"/api/runs/{run_id}")
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(2)
    return {}


def import_script(filename: str, name: str, form: dict) -> int:
    existing = [s for s in call("GET", "/api/scripts?keyword=" + name)["items"] if s["name"] == name]
    if existing:
        return existing[0]["id"]
    with open(ROOT / "backend" / "examples" / filename, "rb") as fh:
        files = {"file": (filename, fh, "text/x-python")}
        result = call("POST", "/api/scripts/import", files=files, data=form)
    return result["script"]["id"]


def main() -> None:
    global token
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    platforms = call("GET", "/api/platforms")
    demo = next((p for p in platforms if p["code"] == "demo"), None)
    if not demo:
        raise SystemExit("演示平台不存在，请先启动服务完成初始化")
    print(f"平台：{demo['name']}（登录步骤 {len(demo['login_steps'])} 步）")

    accounts = call("GET", "/api/credentials")
    account = next((a for a in accounts if a["name"] == "演示店铺A"), None)
    if not account:
        account = call("POST", "/api/credentials", json={
            "name": "演示店铺A", "platform_id": demo["id"], "shop_name": "演示旗舰店",
            "username": "demo", "password": "123456", "remark": "演示账号（模拟站点，密码固定 123456）",
        })
    print(f"账号：{account['name']} / 店铺 {account['shop_name']} / 平台 {demo['name']}")

    # 再放一个真实平台的示例（淘宝），并配一个占位账号，便于理解多平台归集
    taobao = next((p for p in platforms if p["code"] == "taobao"), None)
    if not taobao:
        taobao = call("POST", "/api/platforms", json={"name": "淘宝 / 天猫", "template_code": "taobao"})
        print(f"平台：{taobao['name']}（来自模板，选择器请按实际登录页调整）")
    if not any(a["name"] == "淘宝主账号" for a in call("GET", "/api/credentials")):
        call("POST", "/api/credentials", json={
            "name": "淘宝主账号", "platform_id": taobao["id"], "shop_name": "示例旗舰店",
            "username": "your_account", "password": "", "auto_relogin": False,
            "remark": "占位账号：请改成真实账号密码，并把「自动重新登录」按需打开",
        })
        print("账号：淘宝主账号（占位，未开启自动重登，避免反复登录失败）")

    # 钉钉开放平台（用于在线表写数）：建平台 + 一个占位应用账号
    ding = next((p for p in platforms if p["code"] == "dingtalk"), None)
    if not ding:
        ding = call("POST", "/api/platforms", json={"name": "钉钉（开放平台应用）", "template_code": "dingtalk"})
        print(f"平台：{ding['name']}（用于连接钉钉在线表）")
    if not any(a["name"] == "钉钉应用示例" for a in call("GET", "/api/credentials")):
        call("POST", "/api/credentials", json={
            "name": "钉钉应用示例", "platform_id": ding["id"], "shop_name": "在线表写数",
            "username": "", "password": "", "auto_relogin": False,
            "extra": {"app_key": "your_app_key", "app_secret": "your_app_secret", "operator_id": ""},
            "remark": "占位钉钉应用：请把 appKey/appSecret 改成真实值，再去取数管道里选它写在线表",
        })
        print("账号：钉钉应用示例（占位，请补充 appKey/appSecret）")

    if account["login_status"] != "valid":
        run = wait_run(call("POST", f"/api/accounts/{account['id']}/login", json={"headless": True})["id"])
        print(f"登录任务 #{run['id']} -> {run['status']}")
    detail = call("GET", f"/api/accounts/{account['id']}")
    print(f"      Cookie {detail['cookie_count']} 个，登录态 {detail['login_status']}，过期于 {detail['cookie_expire_at']}")

    order_id = import_script("demo_order_collect.py", "示例-订单采集", {
        "name": "示例-订单采集", "category": "示例脚本", "tags": "订单,采集",
        # 声明「需要的店铺账号」后平台会在运行前预检 Cookie，失效时自动按链路获取
        "required_credentials": "演示店铺A", "timeout_seconds": "600",
        "params_template": json.dumps({"keyword": "示例旗舰店", "max_count": 5}, ensure_ascii=False),
        "description": "模拟采集订单，演示参数、进度、结果回传",
    })
    import_script("demo_parallel_stress.py", "示例-并行压测", {
        "name": "示例-并行压测", "category": "示例脚本", "tags": "测试",
        "timeout_seconds": "600",
        "params_template": json.dumps({"duration": 10, "fail_rate": 0}, ensure_ascii=False),
        "description": "用于观察多节点 / 多并发位的并行执行",
    })
    fetch_id = import_script("demo_cookie_fetch.py", "示例-Cookie取数", {
        "name": "示例-Cookie取数", "category": "示例脚本", "worker_tags": "python",
        "required_credentials": "演示店铺A", "timeout_seconds": "300",
        "params_template": json.dumps({"base_url": BASE, "account": "演示店铺A", "size": 8}, ensure_ascii=False),
        "description": "复用平台账号登录得到的 Cookie 调用取数接口（无需再次登录）",
    })
    print("脚本：示例-订单采集 / 示例-并行压测 / 示例-Cookie取数")

    run = call("POST", f"/api/scripts/{fetch_id}/run",
               json={"params": {"base_url": BASE, "account": "演示店铺A", "size": 8}, "wait_seconds": 180})
    result = run.get("result") or {}
    if isinstance(result, dict) and "result" in result:
        result = result["result"] or {}
    print(f"取数试跑 #{run['id']} -> {run['status']}，"
          f"订单 {result.get('订单数')} 条，合计 {result.get('合计金额')} 元（店铺 {result.get('店铺')}）")

    schedules = call("GET", "/api/schedules")
    if not any(s["name"] == "每日订单采集" for s in schedules):
        schedule = call("POST", "/api/schedules", json={
            "name": "每日订单采集", "script_id": order_id, "cron": "0 9 * * 1-5",
            "params": {"keyword": "示例旗舰店", "max_count": 20}, "enabled": True,
            "concurrency_policy": "skip", "timeout_seconds": 900,
        })
        print(f"定时任务：{schedule['name']}（{schedule['cron']}，下次 {schedule['next_run_at']}）")

    seed_pipeline()

    overview = call("GET", "/api/accounts/overview")
    print(f"账号总览：共 {overview['total']} 个，登录有效 {overview['valid']} 个，"
          f"可执行登录的节点 {overview['browser_node_count']} 个")
    print("\n提示：真实平台请在「平台管理 → 从模板创建」中选择淘宝/京东/拼多多等，"
          "再按实际登录页调整选择器与检测配置。")


def seed_pipeline() -> None:
    """接口取数演示：分页抓取模拟订单 → 字段映射 → 写入本地 SQLite。"""
    demo_db = (ROOT / "backend" / "data" / "demo_warehouse.db").as_posix()
    datasources = call("GET", "/api/datasources")
    ds = next((d for d in datasources if d["name"] == "取数演示库"), None)
    if not ds:
        ds = call("POST", "/api/datasources", json={
            "name": "取数演示库", "kind": "sqlite", "database": demo_db, "read_only": False,
            "remark": "取数管道演示用的本地 SQLite 文件",
        })
    call("POST", f"/api/datasources/{ds['id']}/query", json={
        "sql": """CREATE TABLE IF NOT EXISTS mock_orders (
            order_no TEXT PRIMARY KEY, shop TEXT, buyer TEXT, amount REAL,
            status TEXT, keyword TEXT, batch TEXT
        )""",
    })

    pipelines = call("GET", "/api/pipelines")
    if any(p["name"] == "示例-订单分页入仓" for p in pipelines["items"]):
        return
    config = {
        "request": {
            "url": f"{BASE}/mock/api/orders", "method": "GET",
            "params": {"page": "{{page}}", "size": "{{page_size}}", "keyword": "示例"},
            "account": "演示店铺A", "timeout": 30, "retry": 1,
        },
        "paging": {
            "mode": "page", "param": "page", "page_size_param": "size", "page_size": 20,
            "start": 1, "max_pages": 4, "stop_when_total": "data.total",
            "stop_when_empty": True, "delay": 0.2,
        },
        "extract": {
            "path": "data.orders", "flatten": True,
            "keys": [
                {"source": "订单号", "target": "order_no"},
                {"source": "店铺", "target": "shop"},
                {"source": "买家", "target": "buyer"},
                {"source": "金额", "target": "amount"},
                {"source": "状态", "target": "status"},
                {"source": "关键词", "target": "keyword"},
            ],
        },
        "process": {
            "enabled": True, "timing": "all",
            "code": "# 合并全部页后的处理：金额转数字、按订单号去重\n"
                    "seen = set()\n"
                    "clean = []\n"
                    "for row in rows:\n"
                    "    if row['order_no'] in seen:\n"
                    "        continue\n"
                    "    seen.add(row['order_no'])\n"
                    "    row['amount'] = float(row['amount'])\n"
                    "    clean.append(row)\n"
                    "log('去重后 %d 条' % len(clean))\n"
                    "rows = clean\n",
        },
        "db": {
            "enabled": True, "datasource_id": ds["id"], "table": "mock_orders", "mode": "all",
            "mapping": [
                {"source": "order_no", "column": "order_no"},
                {"source": "shop", "column": "shop"},
                {"source": "buyer", "column": "buyer"},
                {"source": "amount", "column": "amount"},
                {"source": "status", "column": "status"},
                {"source": "keyword", "column": "keyword"},
            ],
            "sql": "INSERT INTO mock_orders (order_no, shop, buyer, amount, status, keyword, batch) "
                   "VALUES (:order_no, :shop, :buyer, :amount, :status, :keyword, '首次全量')",
            "batch_size": 200, "truncate_before": True, "dry_run": False,
        },
        "output": {"log_json_chars": 3000, "preview_rows": 30, "save_raw": True, "save_result": True},
    }
    pipeline = call("POST", "/api/pipelines", json={
        "name": "示例-订单分页入仓", "category": "示例", "config": config,
        "description": "分页抓取模拟订单接口，只保留需要的字段，去重后写入本地 SQLite 演示库",
    })
    run = call("POST", f"/api/pipelines/{pipeline['id']}/run", json={"wait_seconds": 300})
    result = run.get("result") or {}
    if isinstance(result, dict) and "result" in result:
        result = result["result"] or {}
    print(f"取数管道：{pipeline['name']} → 运行 #{run['id']} {run['status']}，"
          f"抓取 {result.get('抓取条数')} 条，入库 {result.get('入库成功')} 行（表 {result.get('目标表') or '-'}）")


if __name__ == "__main__":
    main()
