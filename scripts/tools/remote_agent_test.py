# -*- coding: utf-8 -*-
"""验证远程执行节点（Agent）全链路：注册 -> 心跳 -> 领取任务 -> 回传日志与结果。

用法（需先启动平台）：
    python tools/remote_agent_test.py [http://127.0.0.1:8000]
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import requests

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
ROOT = Path(__file__).resolve().parents[2]
AGENT_DIR = ROOT / "agent"
CONFIG = AGENT_DIR / "config.json"
NODE_NAME = "自动化测试节点"
NODE_TAG = "agent-test"

token = ""


def call(method: str, path: str, **kwargs):
    headers = kwargs.pop("headers", {})
    if token:
        headers["Authorization"] = "Bearer " + token
    resp = requests.request(method, BASE + path, headers=headers, timeout=60, **kwargs)
    if resp.status_code >= 400:
        raise RuntimeError(f"{method} {path} -> {resp.status_code} {resp.text[:300]}")
    if resp.headers.get("content-type", "").startswith("application/json"):
        return resp.json()
    return resp.content


def main() -> None:
    global token
    token = call("POST", "/api/auth/login", json={"username": "admin", "password": "change-me"})["token"]

    # 1. 创建节点
    nodes = [w for w in call("GET", "/api/workers") if w["name"] == NODE_NAME]
    if nodes:
        worker = call("PUT", f"/api/workers/{nodes[0]['id']}", json={
            "tags": f"python,{NODE_TAG}", "concurrency": 2, "enabled": True,
        })
        worker = call("POST", f"/api/workers/{worker['id']}/reset-key")
    else:
        worker = call("POST", "/api/workers", json={
            "name": NODE_NAME, "tags": f"python,{NODE_TAG}", "concurrency": 2, "remark": "由测试脚本创建",
        })
    print(f"节点已创建：{worker['name']}（令牌 {worker['worker_key'][:12]}...）")

    # 2. 写 Agent 配置并启动
    CONFIG.write_text(
        json.dumps({
            "server": BASE, "worker_key": worker["worker_key"], "name": NODE_NAME,
            "concurrency": 2, "tags": ["python", NODE_TAG], "work_dir": "work", "poll_interval": 2,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    log_file = ROOT / "agent_test.log"
    process = subprocess.Popen(
        [sys.executable, "worker_agent.py"],
        cwd=str(AGENT_DIR),
        stdout=open(log_file, "w", encoding="utf-8"),
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    print(f"Agent 已启动（PID {process.pid}），等待心跳…")
    time.sleep(6)
    node = [w for w in call("GET", "/api/workers") if w["name"] == NODE_NAME][0]
    assert node["status"] == "online", f"节点未上线: {node}"
    print(f"节点状态：{node['status']}，IP {node['ip']}，并发 {node['concurrency']}")

    # 3. 导入一个只有该标签节点才能运行的脚本
    name = "Agent测试-并行任务"
    existing = [s for s in call("GET", "/api/scripts?keyword=Agent测试")["items"] if s["name"] == name]
    if existing:
        script_id = existing[0]["id"]
    else:
        with open(ROOT / "backend" / "examples" / "demo_parallel_stress.py", "rb") as fh:
            result = call("POST", "/api/scripts/import", files={"file": ("demo_parallel_stress.py", fh, "text/x-python")},
                          data={"name": name, "worker_tags": NODE_TAG, "timeout_seconds": "120",
                                "params_template": json.dumps({"duration": 6, "fail_rate": 0}, ensure_ascii=False)})
        script_id = result["script"]["id"]
    print(f"测试脚本 id={script_id}（运行标签 {NODE_TAG}，只有远程节点能执行）")

    # 4. 触发 2 个任务，确认由远程节点并行执行
    batch = call("POST", "/api/scripts/batch-run", json={
        "script_ids": [script_id, script_id], "params": {"duration": 6, "fail_rate": 0},
    })
    run_ids = [r["id"] for r in batch["runs"]]
    print(f"已触发任务 {run_ids}")

    deadline = time.time() + 180
    states = {}
    while time.time() < deadline:
        states = {rid: call("GET", f"/api/runs/{rid}") for rid in run_ids}
        if all(r["status"] not in ("queued", "running") for r in states.values()):
            break
        time.sleep(2)

    ok = True
    for rid, run in states.items():
        healthy = run["status"] == "success" and run["worker_name"] == NODE_NAME
        ok = ok and healthy
        print(f"  任务 #{rid}: {run['status']} 节点={run['worker_name']} 耗时={run['duration_ms']}ms "
              f"结果={json.dumps(run.get('result'), ensure_ascii=False)[:120]}")
        logs = call("GET", f"/api/runs/{rid}/logs")["text"]
        if "处理中" not in logs:
            ok = False
            print(f"    [FAIL] 日志未回传完整")

    # 5. 清理
    process.terminate()
    try:
        process.wait(timeout=10)
    except Exception:
        process.kill()
    CONFIG.unlink(missing_ok=True)
    call("PUT", f"/api/workers/{worker['id']}", json={"enabled": False})
    call("DELETE", f"/api/workers/{worker['id']}")

    print("\n远程节点全链路：" + ("通过" if ok else "失败"))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
