# -*- coding: utf-8 -*-
"""示例：模拟一个"采集店铺订单"的影刀/Python 脚本。

导入到平台后可以直接运行，演示了平台推荐的写法：
    - 读取调用参数          sp_sdk.get("关键词")
    - 读取店铺账号信息      sp_sdk.credential("演示店铺A")
    - 输出运行日志          print / sp_sdk.log
    - 上报进度              sp_sdk.progress(50)
    - 回传结构化结果        sp_sdk.result(订单数=12)
"""
import random
import time

try:
    import sp_sdk  # 平台运行时自动注入
except ImportError:  # 本地调试时的兜底
    class _Dummy:
        @staticmethod
        def get(key, default=None):
            return default

        @staticmethod
        def credential(name, field=None, default=None):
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
            return kwargs

    sp_sdk = _Dummy()


keyword = sp_sdk.get("keyword", "全部店铺")
max_count = int(sp_sdk.get("max_count") or 5)
account = sp_sdk.credential("演示店铺A") or {}
username = account.get("username") if isinstance(account, dict) else None

print(f"开始采集订单：关键词={keyword}，账号={username or '未配置'}")
sp_sdk.progress(5)

orders = []
for index in range(max_count):
    time.sleep(0.4)
    order = {
        "订单号": f"TB{time.strftime('%Y%m%d')}{random.randint(100000, 999999)}",
        "金额": round(random.uniform(20, 3000), 2),
        "店铺": account.get("shop_name") if isinstance(account, dict) else "演示店铺",
    }
    orders.append(order)
    print(f"已采集 {order['订单号']} 金额 {order['金额']}")
    sp_sdk.progress(int((index + 1) / max_count * 90))

total_amount = round(sum(o["金额"] for o in orders), 2)
print(f"采集完成，共 {len(orders)} 条，合计 {total_amount} 元")
sp_sdk.progress(100)

sp_sdk.result(
    订单数=len(orders),
    合计金额=total_amount,
    账号=username or "",
    订单明细=orders[:10],
)
