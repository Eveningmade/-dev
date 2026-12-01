# -*- coding: utf-8 -*-
"""示例：用于验证平台并行能力的脚本。

同时触发多个实例时，可以观察到多个「执行节点并发位」被占用，
在「总览」和「任务记录」页面能看到并行的进度条。
"""
import os
import random
import time

try:
    import sp_sdk
except ImportError:
    class sp_sdk:  # type: ignore
        @staticmethod
        def get(key, default=None):
            return default

        @staticmethod
        def progress(percent):
            print(f"[进度] {percent}%")

        @staticmethod
        def result(**kwargs):
            print("[结果]", kwargs)


duration = int(sp_sdk.get("duration") or 12)
fail_rate = float(sp_sdk.get("fail_rate") or 0)

print(f"任务开始 PID={os.getpid()}，预计耗时 {duration} 秒")
for step in range(duration):
    time.sleep(1)
    sp_sdk.progress(int((step + 1) / duration * 100))
    print(f"处理中… {step + 1}/{duration} 秒")

if random.random() < fail_rate:
    raise RuntimeError("模拟随机失败（可通过参数 fail_rate=0 关闭）")

sp_sdk.result(状态="完成", 耗时秒=duration, PID=os.getpid())
