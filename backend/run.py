"""启动脚本运行平台。

    python run.py                # 默认监听 0.0.0.0:8000（局域网可访问）
    python run.py --port 9000
    python run.py --reload       # 开发调试
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))


def _fix_console() -> None:
    """中文 Windows 控制台为 GBK 编码，避免个别字符导致启动失败。"""
    import sys as _sys

    for stream in (_sys.stdout, _sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass


def main() -> None:
    _fix_console()
    parser = argparse.ArgumentParser(description="脚本运行平台")
    parser.add_argument("--host", default=None, help="监听地址，默认 0.0.0.0")
    parser.add_argument("--port", type=int, default=None, help="监听端口，默认 8000")
    parser.add_argument("--reload", action="store_true", help="代码变更自动重载（开发用）")
    args = parser.parse_args()

    from app.config import settings

    host = args.host or settings.host
    port = args.port or settings.port
    # 让界面提示的访问地址与实际监听端口保持一致
    settings.host = host
    settings.port = port

    import uvicorn

    if args.reload:
        uvicorn.run("app.main:app", host=host, port=port, reload=True)
    else:
        uvicorn.run("app.main:app", host=host, port=port, workers=1, loop="asyncio")


if __name__ == "__main__":
    main()
