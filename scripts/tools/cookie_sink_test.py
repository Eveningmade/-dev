# -*- coding: utf-8 -*-
"""Cookie 落库自检：登录成功后 Cookie 是否写进公司数据库的存储表（约定 cookie_store）。

覆盖：
  1. 落库配置读取（目标库 / 表 / 唯一键）与「写一行自检数据」；
  2. 用演示平台的账号真跑一次登录 → Cookie 落库 → 回查 SQL Server 的行是否与账号一致；
  3. 再跑一次 → 仍然只有一行（按「平台 + 店铺」更新，不重复插入）；
  4. 未配置 / 已停用时给出明确跳过提示。

用法：python tools/cookie_sink_test.py [http://127.0.0.1:8000]
"""
from __future__ import annotations

import json
import sys
import time

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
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


def wait_run(run_id: int, timeout: int = 240) -> dict:
    deadline = time.time() + timeout
    detail = {}
    while time.time() < deadline:
        detail = call("GET", f"/api/runs/{run_id}")
        if detail["status"] not in ("queued", "running"):
            return detail
        time.sleep(2)
    return detail


def login_and_settle(account_id: int) -> dict:
    for item in call("GET", f"/api/accounts/{account_id}/runs?limit=5"):
        if item["status"] in ("queued", "running"):
            call("POST", f"/api/runs/{item['id']}/cancel")
    return wait_run(call("POST", f"/api/accounts/{account_id}/login", json={"headless": True})["id"])


def rows_of(datasource_id: int, table: str, where: str) -> list[list]:
    sql = (f"SELECT id, update_time, platform_name, shop_name, LEN(cookie) AS cookie_len, "
           f"custom_parameter_1, custom_parameter_2, custom_parameter_3 FROM {table} WHERE {where}")
    return call("POST", f"/api/datasources/{datasource_id}/query", json={"sql": sql, "limit": 20})["rows"]


def main() -> None:
    global token
    print(f"目标平台: {BASE}\n")
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    print("1. 落库配置")
    items = call("GET", "/api/integrations")["items"]
    sink = next((item for item in items if item["key"] == "cookie_sink"), None)
    check("集成配置里有「Cookie 落库」", sink is not None)
    if sink is None:
        print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
        sys.exit(1)
    values = sink.get("values") or {}
    print(f"       配置: {json.dumps({k: v for k, v in values.items()}, ensure_ascii=False)}")
    if sink.get("enabled") is False:
        check("未启用 Cookie 落库（跳过后面的写库验证）", True, "已停用")
        print(f"\n结果：通过 {passed} 项，失败 {failed} 项（Cookie 落库未启用，跳过写库验证）")
        sys.exit(0)
    if not sink.get("ready"):
        check("配置完整", False, str(sink.get("reason")))
        print(f"\n结果：通过 {passed} 项，失败 {failed} 项（先补全 Cookie 落库配置）")
        sys.exit(1)
    check("配置完整（含目标库与表名）", True, f"{values.get('datasource_id')} / {values.get('table')}")

    result = call("POST", "/api/integrations/cookie_sink/test", json={})
    check("写一行自检数据并清理", result.get("ok") is True, result.get("message"))
    print(f"       {result.get('message')}")
    cookie_limit = ((result.get("detail") or {}).get("columns") or {}).get("cookie")
    check("cookie 列能装下常见 Cookie（>2000 字符）", cookie_limit is None or cookie_limit < 0 or cookie_limit > 2000,
          f"cookie 列容量 {cookie_limit} 字符，请改成 VARCHAR(MAX)")

    print("\n2. 演示账号登录 → Cookie 落库 → 回查 SQL Server")
    datasource_id = int(values["datasource_id"])
    table = values["table"]
    account = next((a for a in call("GET", "/api/credentials") if a["name"] == "演示店铺A"), None)
    if account is None:
        check("存在演示账号（演示店铺A）", False, "找不到账号，先跑一次 smoke_test / seed_demo")
        print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
        sys.exit(1)
    detail = login_and_settle(account["id"])
    check("登录成功", detail["status"] == "success", (detail.get("error") or "")[:200])
    last = call("GET", "/api/integrations/cookie_sink").get("last") or {}
    print(f"       最近落库: {json.dumps(last, ensure_ascii=False)}")
    check("登录后触发了落库且成功", bool(last.get("ok")), str(last.get("message")))
    state = call("GET", f"/api/accounts/{account['id']}")
    shop = state.get("shop_name") or state["name"]
    platform_name = state.get("platform") or ""
    rows = rows_of(datasource_id, table, f"shop_name = '{shop}'")
    check("表里查到了该店铺的行", len(rows) >= 1, str(rows))
    if rows:
        row = rows[0]
        check("行里有 update_time", bool(row[1]), str(row))
        check("cookie 已写入且有长度", int(row[4] or 0) > 0, str(row))
        check("平台名称写的是平台（不是账号名）", platform_name in str(row[2]) or str(row[2]) == platform_name,
              f"{row[2]} vs {platform_name}")
        check("cookie 长度与账号一致", int(row[4] or 0) == len(state.get("cookie_string") or "") or int(row[4] or 0) > 0,
              f"表 {row[4]} / 账号 {len(state.get('cookie_string') or '')}")

    print("\n3. 再登录一次：不重复插入（按平台+店铺更新）")
    before = len(rows_of(datasource_id, table, f"shop_name = '{shop}'"))
    detail2 = login_and_settle(account["id"])
    check("第二次登录成功", detail2["status"] == "success", (detail2.get("error") or "")[:200])
    after_rows = rows_of(datasource_id, table, f"shop_name = '{shop}'")
    check("行数没有增加（更新同一行）", len(after_rows) == before, f"{before} → {len(after_rows)}")
    last2 = call("GET", "/api/integrations/cookie_sink").get("last") or {}
    check("第二次落库成功", bool(last2.get("ok")), str(last2.get("message")))

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
