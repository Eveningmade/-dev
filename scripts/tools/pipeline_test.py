# -*- coding: utf-8 -*-
"""接口取数管道全链路自检。

覆盖：
   1. 数据源准备（SQLite 演示库 + 建表）
   2. 单次请求预览：原样看到返回 JSON、自动识别源字段
   3. 分页抓取 + 字段筛选 + 字段映射 + 自定义 SQL 入库
   4. 逐页入库模式
   5. Python 处理节点（每页执行 / 全部执行）
   6. 目标表数据校验、字段映射一一对应
   7. 异常场景（只读数据源、接口不可达）
   8. 数据库连接（连接/断开）+ SQL 任务（选库、改 SQL、执行、报错可读）

用法：python tools/pipeline_test.py [http://127.0.0.1:8000]
"""
from __future__ import annotations

import json
import sqlite3
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[2]
DEMO_DB = ROOT / "backend" / "data" / "smoke_orders.db"
DS_NAME = "取数冒烟库"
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


def pipeline_result(run: dict) -> dict:
    data = run.get("result") or {}
    if isinstance(data, dict) and "result" in data and isinstance(data["result"], dict):
        data = data["result"]
    return data if isinstance(data, dict) else {}


def base_config(**overrides) -> dict:
    config = {
        "request": {
            "url": f"{BASE}/mock/api/orders",
            "method": "GET",
            "params": {"page": "{{page}}", "size": "{{page_size}}", "keyword": "冒烟"},
            "account": "演示店铺A",
            "timeout": 30,
            "retry": 1,
        },
        "paging": {
            "mode": "page", "param": "page", "page_size_param": "size", "page_size": 20,
            "start": 1, "max_pages": 3, "stop_when_total": "data.total", "stop_when_empty": True, "delay": 0.1,
        },
        "extract": {"path": "data.orders", "keys": [], "flatten": True},
        "process": {"enabled": False, "timing": "all", "code": ""},
        "db": {
            "enabled": True, "datasource_id": 0, "table": "orders", "mode": "all",
            "mapping": [], "sql": "", "batch_size": 100, "truncate_before": True, "dry_run": False,
        },
        "output": {"log_json_chars": 4000, "preview_rows": 20, "save_raw": True, "save_result": True},
    }
    for key, value in overrides.items():
        if isinstance(value, dict) and isinstance(config.get(key), dict):
            config[key].update(value)
        else:
            config[key] = value
    return config


def ensure_datasource() -> int:
    """准备一个可写的 SQLite 演示库，并建好目标表。"""
    datasources = call("GET", "/api/datasources")
    demo = next((d for d in datasources if d["name"] == DS_NAME), None)
    if not demo:
        demo = call("POST", "/api/datasources", json={
            "name": DS_NAME, "kind": "sqlite", "database": str(DEMO_DB).replace("\\", "/"),
            "read_only": False, "remark": "取数管道自检用的本地 SQLite",
        })
    call("POST", f"/api/datasources/{demo['id']}/query", json={
        "sql": """CREATE TABLE IF NOT EXISTS orders (
            order_no TEXT, shop TEXT, buyer TEXT, amount REAL,
            status TEXT, keyword TEXT, page_no INTEGER, fetched_at TEXT
        )""",
    })
    call("POST", f"/api/datasources/{demo['id']}/query", json={"sql": "DELETE FROM orders"})
    return demo["id"]


def table_rows(table: str = "orders") -> list[tuple]:
    if not DEMO_DB.exists():
        return []
    conn = sqlite3.connect(str(DEMO_DB))
    try:
        return conn.execute(f"SELECT * FROM {table}").fetchall()
    finally:
        conn.close()


def main() -> None:
    global token
    print(f"目标平台: {BASE}\n")
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    print("1. 元信息与数据源准备")
    meta = call("GET", "/api/pipelines/meta")
    check("管道模板可用", len(meta["templates"]) >= 4, str(len(meta["templates"])))
    check("分页方式齐全", len(meta["paging_modes"]) == 4)
    account = next((a for a in meta["accounts"] if a["name"] == "演示店铺A"), None)
    check("账号下拉可用", bool(account))
    datasource_id = ensure_datasource()
    check("演示数据源就绪", datasource_id > 0)
    kinds = call("GET", "/api/datasources/kinds")
    missing = [f"{k['label']}({k['driver']})" for k in kinds if not k.get("driver_ready")]
    check("数据库驱动全部内置就绪", not missing, "缺失: " + "、".join(missing))
    print("       驱动：" + " · ".join(
        f"{k['label']} {k['driver']} {k.get('driver_version') or ''}".strip() for k in kinds))
    print(f"       模板：{', '.join(t['name'] for t in meta['templates'])}")

    # 先确保账号有可用的 Cookie（登录态过期时管道会明确报错，这里先刷新一次）
    if account:
        login_run = wait_run(call("POST", f"/api/accounts/{account['id']}/login", json={"headless": True})["id"], 180)
        check("账号登录就绪", login_run["status"] == "success", (login_run.get("error") or "")[:200])

    print("\n2. 单次请求预览：看到返回的 JSON 与源字段")
    preview_config = base_config()
    preview_config["paging"] = {**preview_config["paging"], "max_pages": 1}
    preview_config["db"]["enabled"] = False
    preview = call("POST", "/api/pipelines/preview", json={"config": preview_config, "wait_seconds": 120})
    check("预览执行成功", preview["status"] == "success", (preview.get("error") or "")[:200])
    result = preview["pipeline_result"]
    check("返回 JSON 已捕获", bool(preview.get("response_sample")), str(preview.get("response_sample"))[:120])
    sample = preview.get("response_sample") or {}
    check("响应含 data.orders", "orders" in json.dumps(sample.get("json") or {}, ensure_ascii=False))
    check("自动识别源字段", set(["订单号", "店铺", "金额"]).issubset(set(preview["source_columns"])),
          str(preview["source_columns"]))
    check("未写库（预览为试运行）", (result.get("入库成功") or 0) == 0)
    preview_rows = (preview.get("sample_rows") or {}).get("rows") or []
    check("输出二维表预览", len(preview_rows) == 20, f"rows={len(preview_rows)}")
    print(f"       源字段：{', '.join(preview['source_columns'])}")

    print("\n3. 分页抓取 + 字段筛选 + 自定义 SQL 入库")
    config = base_config()
    config["extract"]["keys"] = [
        {"source": "订单号", "target": "order_no"},
        {"source": "店铺", "target": "shop"},
        {"source": "买家", "target": "buyer"},
        {"source": "金额", "target": "amount"},
        {"source": "状态", "target": "status"},
    ]
    config["db"].update({
        "enabled": True, "datasource_id": datasource_id, "table": "orders", "mode": "all",
        "mapping": [
            {"source": "order_no", "column": "order_no"},
            {"source": "shop", "column": "shop"},
            {"source": "buyer", "column": "buyer"},
            {"source": "amount", "column": "amount"},
            {"source": "status", "column": "status"},
        ],
        "sql": "INSERT INTO orders (order_no, shop, buyer, amount, status) "
               "VALUES (:order_no, :shop, :buyer, :amount, :status)",
        "truncate_before": True,
    })
    pipeline = call("POST", "/api/pipelines", json={
        "name": "冒烟-订单分页入库", "category": "测试", "config": config,
        "description": "分页抓取模拟订单并写入 SQLite",
    })
    pipeline_id = pipeline["id"]

    sql_preview = call("POST", "/api/pipelines/preview-sql", json={"config": config})
    check("可预览入库 SQL", "INSERT INTO orders" in sql_preview["sql"], sql_preview["sql"][:80])

    run = call("POST", f"/api/pipelines/{pipeline_id}/run", json={"wait_seconds": 240})
    check("管道执行成功", run["status"] == "success", (run.get("error") or "")[:300])
    result = pipeline_result(run)
    check("抓取 3 页", result.get("请求次数") == 3, str(result.get("请求次数")))
    check("提取 60 条", result.get("提取条数") == 60, str(result.get("提取条数")))
    check("入库 60 行", result.get("入库成功") == 60, str(result.get("入库成功")))
    rows = table_rows()
    check("数据库实际 60 行", len(rows) == 60, f"rows={len(rows)}")
    if rows:
        check("映射的 5 列均有值", all(r[0] and r[1] and r[2] and isinstance(r[3], float) and r[4] for r in rows))
        check("未映射的列保持为空（只写需要的列）",
              all(r[5] is None and r[6] is None and r[7] is None for r in rows),
              str(rows[0][5:]))
    print(f"       示例行：{rows[0] if rows else '-'}")

    logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
    check("日志里能看到返回 JSON", '"orders"' in logs and "接口返回 JSON" in logs)
    check("日志含字段映射", "order_no→order_no" in logs and "字段映射" in logs)
    artifacts = result.get("附件") or []
    check("保存了每页原始响应", any("响应.json" in a for a in artifacts), str(artifacts))
    check("保存了结果文件", any(a == "取数结果.json" for a in artifacts) and any(a.endswith(".csv") for a in artifacts))
    if artifacts:
        from urllib.parse import quote

        downloaded = call("GET", f"/api/runs/{run['id']}/artifacts/{quote(artifacts[0])}")
        check("附件可下载", isinstance(downloaded, bytes) and len(downloaded) > 100)
    else:
        check("附件可下载", False, "没有附件")

    print("\n4. 逐页入库模式（抓一页 → 入库 → 下一页）")
    page_config = base_config()
    page_config["paging"] = {**page_config["paging"], "max_pages": 2}
    page_config["extract"]["keys"] = [
        {"source": "订单号", "target": "order_no"},
        {"source": "金额", "target": "amount"},
    ]
    page_config["db"].update({
        "enabled": True, "datasource_id": datasource_id, "table": "orders", "mode": "page",
        "mapping": [{"source": "order_no", "column": "order_no"}, {"source": "amount", "column": "amount"}],
        "sql": "", "truncate_before": True, "batch_size": 10,
    })
    page_run = call("POST", f"/api/pipelines/{pipeline_id}/run", json={"config": page_config, "wait_seconds": 240})
    check("逐页模式执行成功", page_run["status"] == "success", (page_run.get("error") or "")[:200])
    page_result = pipeline_result(page_run)
    check("逐页入库 40 行", page_result.get("入库成功") == 40, str(page_result.get("入库成功")))
    check("自动生成 INSERT", bool(page_result.get("目标表")) and page_result.get("目标表") == "orders")
    rows = table_rows()
    check("逐页写入数据库 40 行", len(rows) == 40, f"rows={len(rows)}")

    print("\n5. Python 处理节点")
    process_config = base_config()
    process_config["paging"] = {**process_config["paging"], "max_pages": 2}
    process_config["extract"]["keys"] = [
        {"source": "订单号", "target": "order_no"},
        {"source": "金额", "target": "amount"},
        {"source": "状态", "target": "status"},
    ]
    process_config["process"] = {
        "enabled": True, "timing": "page",
        "code": "rows = [r for r in rows if float(r['amount']) > 500]\n"
                "for r in rows:\n"
                "    r['status'] = r['status'] + '-已筛选'\n"
                "log('本页保留 %d 条' % len(rows))\n",
    }
    process_config["db"].update({
        "enabled": True, "datasource_id": datasource_id, "table": "orders", "mode": "page",
        "mapping": [{"source": "order_no", "column": "order_no"},
                    {"source": "amount", "column": "amount"},
                    {"source": "status", "column": "status"}],
        "sql": "", "truncate_before": True, "batch_size": 50,
    })
    process_run = call("POST", f"/api/pipelines/{pipeline_id}/run", json={"config": process_config, "wait_seconds": 240})
    check("处理节点执行成功", process_run["status"] == "success", (process_run.get("error") or "")[:300])
    process_result = pipeline_result(process_run)
    process_logs = call("GET", f"/api/runs/{process_run['id']}/logs")["text"]
    check("日志含 Python 处理记录", "Python 处理完成" in process_logs)
    rows = table_rows()
    check("抓取条数按原始数据统计", process_result.get("抓取条数") == 40, str(process_result.get("抓取条数")))
    check("处理节点过滤生效（入库少于抓取）", 0 < len(rows) < (process_result.get("抓取条数") or 0),
          f"入库 {len(rows)} / 抓取 {process_result.get('抓取条数')}")
    check("处理结果已入库（状态被改写）", all("-已筛选" in (r[4] or "") for r in rows) if rows else False,
          str(rows[:1]))
    print(f"       处理节点：提取 {process_result.get('提取条数')} 条 → 入库 {len(rows)} 条")

    print("\n6. 异常场景")
    readonly = call("POST", "/api/datasources", json={
        "name": "只读库-测试", "kind": "sqlite", "database": str(DEMO_DB).replace("\\", "/"), "read_only": True,
    })
    bad_config = base_config()
    bad_config["db"].update({"enabled": True, "datasource_id": readonly["id"], "table": "orders", "truncate_before": False})
    validation = call("POST", "/api/pipelines/validate", json={"config": bad_config})
    check("只读数据源被拦截", not validation["ok"] and any("只读" in e for e in validation["errors"]),
          str(validation["errors"]))
    call("DELETE", f"/api/datasources/{readonly['id']}")

    unreachable = base_config()
    unreachable["request"]["url"] = "http://127.0.0.1:9/not-exists"
    unreachable["request"]["retry"] = 0
    unreachable["db"]["enabled"] = False
    bad_run = wait_run(call("POST", f"/api/pipelines/{pipeline_id}/run", json={"config": unreachable})["id"], 120)
    check("接口不可达时任务失败", bad_run["status"] == "failed")
    check("失败原因可读", "请求失败" in (bad_run.get("error") or ""), (bad_run.get("error") or "")[:160])

    no_json = base_config()
    no_json["request"]["url"] = f"{BASE}/mock/home"
    no_json["db"]["enabled"] = False
    html_run = wait_run(call("POST", f"/api/pipelines/{pipeline_id}/run", json={"config": no_json})["id"], 120)
    check("非 JSON 响应有明确提示", "不是 JSON" in (html_run.get("error") or ""), (html_run.get("error") or "")[:160])

    print("\n7. 管道管理")
    listing = call("GET", "/api/pipelines?keyword=冒烟")
    check("列表含配置摘要", listing["total"] >= 1 and listing["items"][0]["summary"]["method"] == "GET")
    copy = call("POST", f"/api/pipelines/{pipeline_id}/copy")
    check("可复制管道", copy["id"] > 0 and copy["enabled"] is False)
    call("DELETE", f"/api/pipelines/{copy['id']}")
    runs = call("GET", f"/api/pipelines/{pipeline_id}/runs")
    check("可查询管道执行记录", len(runs) >= 4, f"runs={len(runs)}")
    suggest = call("POST", "/api/pipelines/suggest-mapping", json={
        "sources": ["order_no", "金额", "shop_name"],
        "columns": [{"name": "order_no"}, {"name": "amount"}, {"name": "shop"}],
    })
    check("字段映射建议可用", len(suggest["mapping"]) == 3, str(suggest["mapping"]))

    print("\n8. 数据库连接与 SQL 任务（连接 → 选库 → 自己写 SQL）")
    conn = call("POST", f"/api/datasources/{datasource_id}/connect")
    check("连接数据库成功", conn["ok"], str(conn.get("message", ""))[:160])
    check("连接返回库内表数量", conn["tables"] >= 1, str(conn.get("tables")))
    listed = next(d for d in call("GET", "/api/datasources") if d["id"] == datasource_id)
    check("列表带连接状态与引用统计",
          listed["connected"] is True and "script_count" in listed,
          json.dumps({k: listed[k] for k in ("connected", "script_count", "pipeline_count")}, ensure_ascii=False))
    print(f"       连接：{listed['name']} · 状态 {'已连接' if listed['connected'] else '未连接'} · "
          f"被 {listed['script_count']} 个任务 / {listed['pipeline_count']} 条管道使用")

    sql_name = "冒烟-SQL任务"
    for item in call("GET", "/api/scripts?keyword=" + sql_name)["items"]:
        if item["name"] == sql_name:
            call("DELETE", f"/api/scripts/{item['id']}")
    sql_script = call("POST", "/api/scripts", json={
        "name": sql_name, "type": "sql", "datasource_id": datasource_id, "category": "SQL 任务",
        "timeout_seconds": 120, "sql_text": "SELECT COUNT(*) AS 行数 FROM orders",
    })
    check("新建 SQL 任务（选库 + 写 SQL）",
          sql_script["type"] == "sql" and sql_script["datasource_id"] == datasource_id,
          json.dumps(sql_script, ensure_ascii=False)[:200])
    detail = call("GET", f"/api/scripts/{sql_script['id']}")
    check("SQL 已存进任务里", "FROM orders" in (detail.get("sql_text") or ""), (detail.get("sql_text") or "")[:120])

    call("PUT", f"/api/scripts/{sql_script['id']}", json={
        "sql_text": "SELECT COUNT(*) AS 行数 FROM orders WHERE fetched_at IS NOT NULL",
        "datasource_id": datasource_id,
    })
    sql_run = wait_run(call("POST", f"/api/scripts/{sql_script['id']}/run",
                            json={"params": {}, "wait_seconds": 60})["id"], 120)
    check("SQL 任务执行成功", sql_run["status"] == "success", (sql_run.get("error") or "")[:200])
    sql_result = sql_run.get("result") or {}
    check("SQL 任务返回查询结果", (sql_result.get("columns") or []) == ["行数"],
          json.dumps(sql_result, ensure_ascii=False)[:160])
    print(f"       任务 #{sql_run['id']} 返回：{json.dumps(sql_result.get('preview'), ensure_ascii=False)[:80]}")

    call("PUT", f"/api/scripts/{sql_script['id']}", json={"sql_text": "SELECT * FROM 不存在的表"})
    bad_sql = wait_run(call("POST", f"/api/scripts/{sql_script['id']}/run",
                            json={"params": {}, "wait_seconds": 60})["id"], 120)
    check("SQL 写错时任务失败且原因可读",
          bad_sql["status"] == "failed" and "不存在的表" in (bad_sql.get("error") or ""),
          (bad_sql.get("error") or "")[:160])

    drop = call("POST", f"/api/datasources/{datasource_id}/disconnect")
    check("断开连接成功", drop["ok"] and drop["datasource"]["connected"] is False,
          json.dumps(drop["datasource"], ensure_ascii=False)[:120])

    print("\n9. 影刀流程来源（影刀抓页面 → 输出参数 JSON 行 → 字段映射入库）")
    yingdao_pipeline_id = 0
    integration_backup = {}
    try:
        items = call("GET", "/api/integrations")["items"]
        yingdao_item = next((i for i in items if i["key"] == "yingdao"), None)
        public_values = {k: v for k, v in (yingdao_item.get("values") or {}).items()
                         if not k.endswith(("_set", "_masked"))}
        for name, value in (call("POST", "/api/integrations/yingdao/reveal", json={})["values"] or {}).items():
            if value:
                public_values[name] = value
        integration_backup = {k: v for k, v in public_values.items() if v not in ("", None)}
        fields = [f["key"] for f in yingdao_item["fields"]]
        # 自检期间把影刀域名指向平台内置的假影刀云，结束恢复
        call("PUT", "/api/integrations/yingdao", json={
            "values": {"access_key_id": "mock-access-key", "access_key_secret": "mock-access-secret",
                       "domain": f"{BASE}/mock/yingdao"},
            "clear": [f for f in fields if f not in ("access_key_id", "access_key_secret", "domain")],
        })
        rows_json = json.dumps([
            {"skuid": "SKU1001", "aobao_id": "AOB001", "cost_ratio": "12%", "活动名称": "品牌新享"},
            {"skuid": "SKU1002", "aobao_id": "AOB002", "cost_ratio": "8%", "活动名称": "品牌新享"},
        ], ensure_ascii=False)
        config = {
            "name": "自检-影刀来源取数",
            "source": {
                "type": "yingdao",
                "schedule_uuid": "mock-schedule-uuid",
                "robot_uuid": "mock-robot-uuid",
                "output_param": "rows",
                "poll_interval": 1,
                "wait_timeout": 60,
                "params": [{"name": "mock_output_rows", "value": rows_json, "type": "str"},
                           {"name": "date", "value": "{{today}}", "type": "str"}],
            },
            "request": {"url": "", "method": "GET"},
            "paging": {"mode": "none"},
            "extract": {"path": "", "keys": [], "flatten": True},
            "process": {"enabled": False},
            "db": {
                "enabled": True, "datasource_id": datasource_id, "table": "yingdao_rows",
                "mode": "all", "batch_size": 100,
                "mapping": [
                    {"source": "skuid", "column": "skuid"},
                    {"source": "aobao_id", "column": "aobao_id"},
                    {"source": "cost_ratio", "column": "cost_ratio"},
                    {"source": "=活动名称", "column": "activity_name"},
                    {"source": "={{today}}", "column": "statistical_date"},
                    {"source": "={{shop_name}}", "column": "shop_name"},
                ],
            },
            "output": {"preview_rows": 10},
        }
        errors = call("POST", "/api/pipelines/validate", json={"config": config})["errors"]
        check("影刀来源配置校验通过", not errors, str(errors))
        created = call("POST", "/api/pipelines", json={
            "name": config["name"], "config": config, "enabled": True})
        yingdao_pipeline_id = created["id"]
        import sqlite3 as _sqlite3

        conn = _sqlite3.connect(str(DEMO_DB))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS yingdao_rows (id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "skuid TEXT, aobao_id TEXT, cost_ratio TEXT, activity_name TEXT, "
                "statistical_date TEXT, shop_name TEXT)"
            )
            conn.commit()
        finally:
            conn.close()
        preview = call("POST", "/api/pipelines/preview", json={"config": config, "wait_seconds": 180})
        check("试运行成功（影刀流程 → 行数据）", preview["status"] == "success",
              (preview.get("error") or "")[:240])
        result = preview.get("pipeline_result") or {}
        check("提取到 2 条数据", result.get("提取条数") == 2, str(result.get("提取条数")))
        rows = (preview.get("sample_rows") or {}).get("rows") or []
        check("静态列映射生效（={{today}} / ={{shop_name}} / =活动名称）",
              rows and rows[0][3] == "品牌新享" and rows[0][4], str(rows[:1]))
        run = call("POST", f"/api/pipelines/{yingdao_pipeline_id}/run", json={"wait_seconds": 240})
        check("正式运行成功并入库", run["status"] == "success", (run.get("error") or "")[:240])
        result = run.get("pipeline_result") or {}
        check("入库成功 2 行", result.get("入库成功") == 2, str(result.get("入库成功")))
        check("来源显示为影刀任务", "影刀任务" in str(result.get("接口") or ""), str(result.get("接口")))
        logs = call("GET", f"/api/runs/{run['id']}/logs")["text"]
        check("日志包含影刀调用与输出参数解析",
              "调用影刀流程" in logs and "输出参数" in logs, logs[-240:])
        table_data = table_rows("yingdao_rows")
        check("SQLite 目标表里写入了 2 行", len(table_data) == 2, str(len(table_data)))
    finally:
        if integration_backup:
            yingdao_fields = [f["key"] for f in next(
                i for i in call("GET", "/api/integrations")["items"] if i["key"] == "yingdao")["fields"]]
            call("PUT", "/api/integrations/yingdao", json={
                "values": integration_backup,
                "clear": [f for f in yingdao_fields if not integration_backup.get(f)],
            })
        if yingdao_pipeline_id:
            call("DELETE", f"/api/pipelines/{yingdao_pipeline_id}")

    print("\n清理测试数据")
    call("DELETE", f"/api/scripts/{sql_script['id']}")
    call("DELETE", f"/api/pipelines/{pipeline_id}")
    call("DELETE", f"/api/datasources/{datasource_id}")
    if DEMO_DB.exists():
        DEMO_DB.unlink()

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
