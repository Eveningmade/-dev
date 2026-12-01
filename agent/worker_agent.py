# -*- coding: utf-8 -*-
"""执行节点 Agent。

在安装了影刀 / Python 的机器上运行它，即可把该机器注册为平台的一个执行节点，
平台会把任务分发过来并行执行，日志与结果实时回传。

仅依赖 Python 标准库（Python 3.8+）。

用法：
    python worker_agent.py --server http://127.0.0.1:8000 --key <节点令牌> --name 电脑A --concurrency 2

或先在本文件同目录创建 config.json：
    {
      "server": "http://127.0.0.1:8000",
      "worker_key": "在平台『执行节点』页面创建的令牌",
      "name": "电脑A",
      "concurrency": 2,
      "tags": ["python", "pipeline", "yingdao"],
      "python_exe": "",
      "yingdao_cli": ""
    }
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_CONFIG = {
    "server": "http://127.0.0.1:8000",
    "worker_key": "",
    "name": "",
    "concurrency": 1,
    # pipeline=接口取数管道（缺这个标签，取数任务不会派到本节点）；browser=登录/检测需另装 Playwright
    "tags": ["python", "pipeline"],
    "python_exe": "",
    "yingdao_cli": "",
    "yingdao_run_template": '"{cli}" run --file "{entry}" --params "{params}"',
    "work_dir": "work",
    "poll_interval": 3,
}

RESULT_MARKER = "##SP_RESULT##"
DONE_MARKER = "##SP_DONE##"
PROGRESS_MARKER = "##SP_PROGRESS##"
VERSION = "1.0.0"

_print_lock = threading.Lock()


def _fix_console() -> None:
    """中文 Windows 控制台默认 GBK，遇到无法编码的字符会直接抛异常，这里做兜底。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def log(*args) -> None:
    with _print_lock:
        try:
            print(time.strftime("[%Y-%m-%d %H:%M:%S]"), *args, flush=True)
        except Exception:
            try:
                print(time.strftime("[%Y-%m-%d %H:%M:%S]"), *[str(a).encode("ascii", "replace").decode() for a in args])
            except Exception:
                pass


_fix_console()


# --------------------------------------------------------------------------- #
class Api:
    def __init__(self, server: str, token: str) -> None:
        self.server = server.rstrip("/")
        self.token = token

    def request(self, path: str, payload=None, method: str = "POST", raw: bool = False):
        url = path if path.startswith("http") else self.server + path
        data = None
        headers = {"X-Worker-Token": self.token, "Accept": "application/json"}
        if payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = resp.read()
            if raw:
                return body
            if not body:
                return {}
            return json.loads(body.decode("utf-8"))

    def get(self, path: str, raw: bool = False):
        return self.request(path, None, "GET", raw=raw)


# --------------------------------------------------------------------------- #
class TaskRunner:
    def __init__(self, config: dict) -> None:
        self.config = config
        self.api = Api(config["server"], config["worker_key"])
        self.work_root = (Path(__file__).resolve().parent / config.get("work_dir", "work")).resolve()
        self.work_root.mkdir(parents=True, exist_ok=True)
        self.running = 0
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()

    # ---------------- 执行 ----------------
    def run(self, task: dict) -> None:
        run_id = task["run_id"]
        script = task["script"]
        work_dir = self.work_root / f"run_{run_id}"
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        log(f"[开始] 领取任务 #{run_id} {script['name']}（v{script['version']}）")
        try:
            package_dir = self._download_package(task, work_dir)
            params_file = work_dir / "params.json"
            params_file.write_text(json.dumps(task["params"], ensure_ascii=False, indent=2), encoding="utf-8")
            cookies_file = work_dir / "cookies.json"
            cookies_file.write_text(
                json.dumps(task["params"].get("_cookies") or {}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            command, use_shell = self._build_command(task, script, package_dir, params_file)
            env = self._build_env(task, script, package_dir, params_file, work_dir)
            state = self._execute(run_id, command, use_shell, package_dir, env, task)
            duration = time.time() - started
            files = self._collect_files(work_dir)
            result = state.get("result")
            if files:
                result = {"result": result, "files": files} if result else {"files": files}
            self._upload_finish(run_id, state, result, duration)
        except Exception as exc:
            log(f"[异常] 任务 #{run_id} 异常: {exc}")
            try:
                self._upload_finish(run_id, {"status": "failed", "error": str(exc)}, None, time.time() - started)
            except Exception:
                pass
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            with self.lock:
                self.running = max(0, self.running - 1)

    def _download_package(self, task: dict, work_dir: Path) -> Path:
        body = self.api.get(task["package_url"], raw=True)
        zip_path = work_dir / "package.zip"
        zip_path.write_bytes(body)
        extract_dir = work_dir / "package"
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if not parts or ".." in parts:
                    continue
                target = extract_dir.joinpath(*parts)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
        zip_path.unlink(missing_ok=True)
        # 压缩包内通常带一层脚本编码目录
        children = [p for p in extract_dir.iterdir()]
        if len(children) == 1 and children[0].is_dir():
            return children[0]
        return extract_dir

    @staticmethod
    def _shadowbot_app(pkg_dir: Path) -> dict:
        """影刀应用信息：包内 package.json 的 uuid / name（影刀 6.x 按应用 ID 运行流程）。"""
        try:
            for path in sorted(pkg_dir.rglob("package.json")):
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("uuid"):
                    return {
                        "app_id": str(data["uuid"]).strip(),
                        "app_name": str(data.get("name") or "").strip(),
                    }
        except Exception:
            return {}
        return {}

    def _build_command(self, task: dict, script: dict, pkg_dir: Path, params_file: Path):
        manifest = script.get("manifest") or {}
        entry = pkg_dir / (script.get("entrypoint") or "")
        python_exe = (
            manifest.get("python_exe")
            or self.config.get("python_exe")
            or task.get("python_exe")
            or sys.executable
        )
        app = self._shadowbot_app(pkg_dir)
        if manifest.get("run_command"):
            template = manifest["run_command"]
        elif app.get("app_id") or (
            script.get("type") == "yingdao" and not (script.get("entrypoint") or "").lower().endswith(".py")
        ):
            template = task.get("yingdao_run_template") or self.config.get("yingdao_run_template")
        else:
            runner = pkg_dir / "_sp_runner.py"
            if runner.exists() and script.get("entrypoint"):
                return [python_exe, str(runner), str(entry)], False
            return [python_exe, str(entry)], False
        cli = task.get("yingdao_cli") or self.config.get("yingdao_cli") or ""
        if app.get("app_id") and not cli:
            raise RuntimeError("这是影刀流程，请在平台「系统设置 → 影刀与执行环境」填写影刀命令行路径")
        seconds = int(task.get("timeout_seconds") or 0) or 1800
        command = (
            template.replace("{cli}", cli)
            .replace("{app_id}", app.get("app_id", ""))
            .replace("{app_name}", app.get("app_name", ""))
            .replace("{entry}", str(entry))
            .replace("{dir}", str(pkg_dir))
            .replace("{cwd}", str(pkg_dir))
            .replace("{params}", str(params_file))
            .replace("{run_id}", str(task["run_id"]))
            .replace("{timeout}", "%dm" % max(1, round(seconds / 60)))
            .replace("{code}", script.get("code") or "")
        )
        return command, True

    def _build_env(self, task: dict, script: dict, pkg_dir: Path, params_file: Path, work_dir: Path) -> dict:
        env = os.environ.copy()
        env.update(
            {
                "SP_PARAMS_FILE": str(params_file),
                "SP_PARAMS": json.dumps(task["params"], ensure_ascii=False),
                "SP_RUN_ID": str(task["run_id"]),
                "SP_SCRIPT_CODE": script.get("code") or "",
                "SP_SCRIPT_NAME": script.get("name") or "",
                "SP_PACKAGE_DIR": str(pkg_dir),
                "SP_COOKIES_FILE": str(work_dir / "cookies.json"),
                "SP_ARTIFACT_DIR": str(work_dir / "artifacts"),
                "SP_AGENT": "1",
                "PYTHONIOENCODING": "utf-8",
                "PYTHONUNBUFFERED": "1",
                "PYTHONPATH": str(pkg_dir),
                "TEMP": str(work_dir),
                "TMP": str(work_dir),
            }
        )
        return env

    def _execute(self, run_id: int, command, use_shell: bool, cwd: Path, env: dict, task: dict) -> dict:
        state = {"status": "success", "error": "", "result": None, "progress": 0}
        self.api.request(f"/api/worker/runs/{run_id}/start", {})
        popen_args = command if use_shell else command
        creationflags = 0
        if os.name == "nt":
            creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        process = subprocess.Popen(
            popen_args,
            cwd=str(cwd),
            env=env,
            shell=use_shell,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            creationflags=creationflags,
        )
        cancel_requested = threading.Event()

        def watchdog() -> None:
            while process.poll() is None and not cancel_requested.is_set():
                time.sleep(4)
                try:
                    resp = self.api.request(
                        f"/api/worker/runs/{run_id}/logs",
                        {"text": "", "progress": state.get("progress")},
                    )
                    if resp.get("cancel"):
                        cancel_requested.set()
                        log(f"[取消] 收到取消指令，终止任务 #{run_id}")
                        self._kill(process)
                        return
                except Exception:
                    continue

        threading.Thread(target=watchdog, daemon=True).start()

        timeout = int(task.get("timeout_seconds") or 0)
        deadline = time.time() + timeout if timeout else None
        buffer: list[str] = []
        last_flush = time.time()
        timed_out = False

        def flush(force: bool = False) -> None:
            nonlocal last_flush
            if not buffer:
                if force:
                    last_flush = time.time()
                return
            text = "".join(buffer)
            buffer.clear()
            try:
                self.api.request(
                    f"/api/worker/runs/{run_id}/logs",
                    {"text": text, "progress": state.get("progress")},
                )
            except Exception:
                pass
            last_flush = time.time()

        assert process.stdout is not None
        while True:
            line = process.stdout.readline()
            if line:
                text = line.decode("utf-8", errors="replace")
                self._parse(text, state)
                buffer.append(text)
                if len(buffer) >= 40 or time.time() - last_flush > 1.5:
                    flush()
            elif process.poll() is not None:
                break
            if deadline and time.time() > deadline:
                timed_out = True
                self._kill(process)
                break
            if cancel_requested.is_set():
                break
        flush(force=True)
        exit_code = process.wait()

        if timed_out:
            state["status"] = "timeout"
            state["error"] = f"执行超时（超过 {timeout} 秒），已被节点终止"
        elif cancel_requested.is_set():
            state["status"] = "canceled"
        elif exit_code not in (0, None) and state["status"] == "success":
            state["status"] = "failed"
            state["error"] = state.get("error") or f"进程退出码 {exit_code}"
        state["exit_code"] = exit_code
        return state

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False
                )
            else:
                process.kill()
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    @staticmethod
    def _parse(line: str, state: dict) -> None:
        if RESULT_MARKER in line:
            payload = line.split(RESULT_MARKER, 1)[1].strip()
            try:
                state["result"] = json.loads(payload)
            except Exception:
                state["result"] = {"raw": payload}
        elif DONE_MARKER in line:
            try:
                data = json.loads(line.split(DONE_MARKER, 1)[1].strip())
            except Exception:
                data = {}
            if data.get("status"):
                state["status"] = data["status"]
            if data.get("error"):
                state["error"] = data["error"]
            if data.get("result"):
                state["result"] = data["result"]
        elif PROGRESS_MARKER in line:
            try:
                state["progress"] = int(json.loads(line.split(PROGRESS_MARKER, 1)[1].strip()).get("percent", 0))
            except Exception:
                pass

    def _collect_files(self, work_dir: Path, limit: int = 20, max_size: int = 10 * 1024 * 1024) -> list[dict]:
        """把脚本产出的小文件（登录截图、报表等）作为附件随结果回传。"""
        root = work_dir / "artifacts"
        scope = root if root.exists() else work_dir
        collected: list[dict] = []
        for path in sorted(scope.rglob("*")):
            if not path.is_file() or path.name == "params.json" or "package" in path.parts:
                continue
            if path.stat().st_size > max_size:
                continue
            relative = path.relative_to(scope).as_posix() if path != scope else path.name
            collected.append({"name": path.name, "size": path.stat().st_size, "path": relative})
            if len(collected) >= limit:
                break
        return collected

    def _upload_finish(self, run_id: int, state: dict, result, duration: float) -> None:
        payload = {
            "status": state.get("status") or "failed",
            "exit_code": state.get("exit_code"),
            "result": result,
            "error": state.get("error") or "",
        }
        self.api.request(f"/api/worker/runs/{run_id}/finish", payload)
        label = {"success": "[成功]", "failed": "[失败]", "timeout": "[超时]", "canceled": "[取消]"}.get(
            payload["status"], "[结束]"
        )
        log(f"{label} 任务 #{run_id} 结束：{payload['status']}，耗时 {duration:.1f}s")

    # ---------------- 主循环 ----------------
    def serve(self) -> None:
        log(f"节点「{self.config['name'] or '未命名'}」已启动，平台地址 {self.config['server']}")
        log(f"并发上限 {self.config['concurrency']}，能力标签 {self.config['tags']}")
        while not self.stop_flag.is_set():
            interval = int(self.config.get("poll_interval") or 3)
            try:
                info = self.api.request(
                    "/api/worker/heartbeat",
                    {
                        "host": platform.node(),
                        "ip": self._local_ip(),
                        "tags": self.config["tags"],
                        "concurrency": self.config["concurrency"],
                        "running": self.running,
                        "version": VERSION,
                    },
                )
                interval = int(info.get("poll_interval") or interval)
                if info.get("yingdao_cli") and not self.config.get("yingdao_cli"):
                    self.config["yingdao_cli"] = info["yingdao_cli"]
                if info.get("yingdao_run_template"):
                    self.config["yingdao_run_template"] = info["yingdao_run_template"]
                if info.get("python_exe") and not self.config.get("python_exe"):
                    self.config["python_exe"] = info["python_exe"]
                slots = self.config["concurrency"] - self.running
                if slots > 0:
                    data = self.api.request("/api/worker/claim", {"limit": slots})
                    for task in data.get("tasks") or []:
                        with self.lock:
                            self.running += 1
                        threading.Thread(target=self.run, args=(task,), daemon=True).start()
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")[:200]
                log(f"[失败] 服务端返回 {exc.code}: {body}（{interval} 秒后重试）")
            except Exception as exc:
                log(f"[失败] 连接平台失败: {exc}（{interval} 秒后重试）")
            time.sleep(max(1, interval))

    @staticmethod
    def _local_ip() -> str:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            sock.close()
            return ip
        except Exception:
            return ""


# --------------------------------------------------------------------------- #
def load_config(args) -> dict:
    config = dict(DEFAULT_CONFIG)
    config_path = Path(__file__).resolve().parent / "config.json"
    if config_path.exists():
        try:
            config.update(json.loads(config_path.read_text(encoding="utf-8")))
        except Exception as exc:
            log(f"config.json 解析失败，使用默认配置: {exc}")
    if args.server:
        config["server"] = args.server
    if args.key:
        config["worker_key"] = args.key
    if args.name:
        config["name"] = args.name
    if args.concurrency:
        config["concurrency"] = args.concurrency
    if args.tags:
        config["tags"] = [t.strip() for t in args.tags.replace("，", ",").split(",") if t.strip()]
    if not config["worker_key"]:
        raise SystemExit("缺少节点令牌：请在平台『执行节点』页面创建节点，复制令牌后写入 config.json 或使用 --key 参数")
    return config


def main() -> None:
    parser = argparse.ArgumentParser(description="脚本运行平台 - 执行节点 Agent")
    parser.add_argument("--server", help="平台地址，如 http://127.0.0.1:8000")
    parser.add_argument("--key", help="节点令牌")
    parser.add_argument("--name", help="节点名称")
    parser.add_argument("--concurrency", type=int, help="并发执行数")
    parser.add_argument("--tags", help="能力标签，逗号分隔：python,pipeline,yingdao,browser"
                                      "（pipeline=接口取数；browser=登录/检测，需装 Playwright）")
    args = parser.parse_args()

    config = load_config(args)
    runner = TaskRunner(config)
    try:
        runner.serve()
    except KeyboardInterrupt:
        log("已停止")


if __name__ == "__main__":
    main()
