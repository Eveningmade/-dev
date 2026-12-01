# -*- coding: utf-8 -*-
"""示例：业务脚本直接复用「平台账号」登录得到的 Cookie 调用取数接口。

前提：
    1. 在「平台账号」中维护好账号，并执行过一次「登录」（无头浏览器抓取 Cookie）；
    2. 在本脚本的「运行配置 → 需要的店铺账号」中填写该账号名称。

脚本无需再登录，平台会把云端保存的 Cookie 自动注入。
运行参数：base_url（服务地址）、account（账号名称）、size（取数条数）
"""
import json

try:
    import sp_sdk
except ImportError:  # 本地调试兜底
    class sp_sdk:  # type: ignore
        @staticmethod
        def get(key, default=None):
            return default

        @staticmethod
        def log(*args):
            print(*args)

        @staticmethod
        def progress(percent):
            print(f"[进度] {percent}%")

        @staticmethod
        def result(**kwargs):
            print("[结果]", kwargs)


base_url = str(sp_sdk.get("base_url") or "http://127.0.0.1:8000").rstrip("/")
account_name = sp_sdk.get("account") or "演示店铺A"
size = int(sp_sdk.get("size") or 10)

print(f"取数开始：账号={account_name}，接口={base_url}/mock/api/orders")
sp_sdk.progress(10)

# 1) 确认平台已为该账号注入 Cookie
cookie_list = sp_sdk.cookies(account_name)
cookie_header = sp_sdk.cookie_string(account_name)
print(f"已注入 Cookie {len(cookie_list)} 个，Cookie 头长度 {len(cookie_header)}")
if not cookie_list:
    raise RuntimeError(f"账号「{account_name}」还没有可用 Cookie，请先在「平台账号」中执行登录")

# 2) 会话已带 Cookie，直接调用取数接口
session = sp_sdk.session(account_name)
session.headers["X-From"] = "script-platform"
sp_sdk.progress(40)

response = session.get(f"{base_url}/mock/api/orders", params={"page": 1, "size": size}, timeout=30)
print(f"接口返回 HTTP {response.status_code}")
payload = response.json()
if payload.get("code") != 0:
    raise RuntimeError(f"取数失败：{payload.get('message')}（Cookie 可能已失效，请重新登录）")

orders = payload["data"]["orders"]
total_amount = round(sum(float(item["金额"]) for item in orders), 2)
sp_sdk.progress(90)

# 3) Cookie 也可导出为文件，供 Playwright 等浏览器自动化直接加载
cookies_path = sp_sdk.write_cookies()
print(f"Cookie 已导出：{cookies_path}")
print(json.dumps(orders[:2], ensure_ascii=False, indent=2))

sp_sdk.progress(100)
sp_sdk.result(
    账号=account_name,
    店铺=payload["data"]["shop"],
    订单数=len(orders),
    合计金额=total_amount,
    取数时间=payload["data"]["fetched_at"],
    前三条=orders[:3],
)
