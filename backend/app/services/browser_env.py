"""浏览器运行环境探测：Playwright 是否可用、有哪些浏览器通道。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

_CACHE: dict | None = None

EDGE_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
]
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def _first_existing(paths: list[str]) -> str:
    for path in paths:
        if Path(path).exists():
            return path
    return ""


def _playwright_browsers_dir() -> Path:
    return Path.home() / "AppData" / "Local" / "ms-playwright"


def detect(refresh: bool = False) -> dict:
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE

    result = {
        "playwright": False,
        "version": "",
        "channels": [],
        "bundled_chromium": False,
        "python": sys.executable,
        "message": "",
    }
    try:
        import playwright  # noqa: F401
        from playwright.sync_api import sync_playwright  # noqa: F401

        result["playwright"] = True
        try:
            from importlib.metadata import version

            result["version"] = version("playwright")
        except Exception:
            result["version"] = "unknown"
    except Exception as exc:  # pragma: no cover
        result["message"] = f"未安装 Playwright（{exc}）。请执行: pip install playwright"

    edge = shutil.which("msedge") or _first_existing(EDGE_PATHS)
    chrome = shutil.which("chrome") or _first_existing(CHROME_PATHS)
    if edge:
        result["channels"].append({"value": "msedge", "label": f"Microsoft Edge（{edge}）", "path": edge})
    if chrome:
        result["channels"].append({"value": "chrome", "label": f"Google Chrome（{chrome}）", "path": chrome})

    bundled = _playwright_browsers_dir()
    if bundled.exists() and any(bundled.glob("chromium-*")):
        result["bundled_chromium"] = True
        result["channels"].insert(0, {"value": "chromium", "label": "Playwright 自带 Chromium", "path": ""})

    if result["playwright"] and not result["channels"]:
        result["message"] = "已安装 Playwright 但未找到可用浏览器，请执行: playwright install chromium"
    if result["playwright"] and result["channels"]:
        result["message"] = "浏览器环境可用，可直接执行无头登录"
    _CACHE = result
    return result


def playwright_available() -> bool:
    return bool(detect().get("playwright") and detect().get("channels"))


def node_tags() -> list[str]:
    """登录任务需要 browser 能力，仅当浏览器环境可用时才授予该标签。"""
    return ["browser"] if playwright_available() else []


def default_channel() -> str:
    info = detect()
    channels = [c["value"] for c in info.get("channels") or []]
    for preferred in ("msedge", "chrome", "chromium"):
        if preferred in channels:
            return preferred
    return "auto"
