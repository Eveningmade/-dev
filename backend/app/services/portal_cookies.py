"""读取「门户/网关」域（hemaos）的登录态 Cookie，补进账号。

背景：电商平台A营销活动中心的门户页（txcs.portal.tmall.com）会给
mmc-merchant-gateway.hemaos.com 下发 WDK_SECRET / WDK_UA / WDKSESSID 这套登录态，
它们挂在 .hemaos.com 域上、且是 HttpOnly / 分区 Cookie，所以
  * document.cookie 读不到（跨域 + HttpOnly）
  * 影刀「获取Cookie」按页面 URL 过滤时读不到
  * 网页「监听」的 requestWillBeSent 头里也不带 Cookie
但它们确实在本机浏览器（Edge / Chrome）的 Cookie 库里。本模块用两条路把它取出来：
  1) CDP：浏览器带 --remote-debugging-port 时，用 Playwright 连上去读全部 Cookie（最可靠，含 HttpOnly）；
  2) 浏览器 Cookie 库：复制/只读打开 Network\\Cookies，用 DPAPI+AES-GCM 解密（Edge/Chrome 格式相同）。
登录流程（影刀）跑完后调用一次，就能把门户 Cookie 一起入库，后续接口任务直接复用。

用法：
    python -m app.services.portal_cookies            # 打印 cookie 字符串
    python -m app.services.portal_cookies --json     # 打印 [{name, value, domain}]
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from ctypes import wintypes

# 门户/网关域关键字：命中即认为是「营销平台」登录态
PORTAL_HOST_HINTS = ("hemaos",)
# 关键 Cookie 名（用于日志判断有没有取到）
KEY_NAMES = ("WDK_SECRET", "WDK_UA", "WDKSESSID")


# --------------------------------------------------------------------------- #
# DPAPI / AES-GCM 解密 Chrome 的 encrypted_value
# --------------------------------------------------------------------------- #
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi_unprotect(data: bytes) -> bytes:
    """调用 Windows DPAPI 解出明文（Chrome Local State 里的密钥就是它加密的）。"""
    buf = ctypes.create_string_buffer(data, len(data))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(in_blob), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 解密失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _chrome_aes_key(chrome_dir: str) -> bytes | None:
    """从 Local State 取 Chrome 的 Cookie 加密主密钥。"""
    try:
        with open(os.path.join(chrome_dir, "Local State"), encoding="utf-8") as handle:
            state = json.load(handle)
        encrypted = base64.b64decode(state["os_crypt"]["encrypted_key"])
        return _dpapi_unprotect(encrypted[5:])       # 前 5 字节是 "DPAPI"
    except Exception as exc:
        print(f"[portal-cookie] 读取 Chrome 主密钥失败：{exc}")
        return None


def _decrypt_value(value: bytes, key: bytes | None) -> str:
    """解密一条 encrypted_value（v10 / v20 走 AES-GCM，老格式走 DPAPI）。"""
    if not value:
        return ""
    prefix = value[:3]
    if prefix in (b"v10", b"v20"):
        if not key:
            return ""
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            nonce, payload = value[3:15], value[15:]
            return AESGCM(key).decrypt(nonce, payload, None).decode("utf-8", "replace")
        except Exception:
            return ""
    try:
        return _dpapi_unprotect(value).decode("utf-8", "replace")
    except Exception:
        return ""


# --------------------------------------------------------------------------- #
# 方案 1：CDP（Chrome 开了调试端口时最准，含 HttpOnly/分区 Cookie）
# --------------------------------------------------------------------------- #
def _from_cdp(ports=(9222, 9223, 9224, 9225)) -> list[dict]:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as exc:
        print(f"[portal-cookie] 没有 playwright，跳过 CDP：{exc}")
        return []
    with sync_playwright() as player:
        for port in ports:
            try:
                browser = player.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=3000)
            except Exception:
                continue
            try:
                found = []
                for context in browser.contexts:
                    try:
                        items = context.cookies()
                    except Exception:
                        continue
                    for item in items:
                        domain = str(item.get("domain") or "")
                        if any(hint in domain for hint in PORTAL_HOST_HINTS):
                            found.append({
                                "name": item.get("name"),
                                "value": item.get("value"),
                                "domain": domain,
                            })
                if found:
                    print(f"[portal-cookie] 从 CDP {port} 读到 {len(found)} 个门户 Cookie")
                    return found
            finally:
                try:
                    browser.close()
                except Exception:
                    pass
    return []


# --------------------------------------------------------------------------- #
# 方案 2：直接读 Chrome 的 Cookies 库
# --------------------------------------------------------------------------- #
def _browser_roots() -> list[tuple[str, str]]:
    """各 Chromium 系浏览器的 User Data 目录（Edge 与 Chrome 的 Cookie 库格式相同）。

    登录器默认用 msedge（平台 browser_channel），只扫 Chrome 会漏掉真正在用的那份
    Cookie 库 —— 那样即使门户登录过，也永远补不到 WDK_*。
    """
    local = os.environ.get("LOCALAPPDATA") or ""
    roaming = os.environ.get("APPDATA") or ""
    candidates = [
        ("Edge", os.path.join(local, "Microsoft", "Edge", "User Data")),
        ("Chrome", os.path.join(local, "Google", "Chrome", "User Data")),
        ("ChromeBeta", os.path.join(local, "Google", "Chrome Beta", "User Data")),
        ("ChromeRoaming", os.path.join(roaming, "Google", "Chrome", "User Data")),
    ]
    roots: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name, path in candidates:
        if not path or not os.path.isdir(path):
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key in seen:
            continue
        seen.add(key)
        roots.append((name, path))
    return roots


def _chrome_roots() -> list[str]:
    """兼容旧调用：只返回目录列表。"""
    return [path for _, path in _browser_roots()]


def _profile_dbs(root: str) -> list[tuple[str, str]]:
    """列出该浏览器目录下所有 profile 的 Cookies 库文件（兼容新旧两种存放位置）。"""
    result = []
    try:
        names = os.listdir(root)
    except Exception:
        return result
    for name in names:
        for rel in (("Network", "Cookies"), ("Cookies",)):
            db = os.path.join(root, name, *rel)
            if os.path.isfile(db):
                result.append((name, db))
                break
    return result


def _copy_locked(db_path: str, copy: str) -> bool:
    """Chrome 占用 Cookie 库时用 robocopy 备份模式复制。

    必须限时：Chrome 正在运行时 /B 备份模式读被独占的文件会一直挂住（实测能卡几分钟），
    登录流程里调用本模块时会连带把登录任务拖死，所以这里超时就放弃。
    """
    import subprocess

    try:
        subprocess.run(
            ["robocopy", os.path.dirname(db_path), os.path.dirname(copy),
             os.path.basename(db_path), "/B", "/NFL", "/NDL", "/NJH", "/NJS"],
            capture_output=True, timeout=10,
        )
    except subprocess.TimeoutExpired:
        print("[portal-cookie] robocopy 超时（Chrome 正在占用 Cookie 库），跳过该 profile")
        return False
    except Exception as exc:  # noqa: BLE001
        print(f"[portal-cookie] robocopy 失败：{exc}")
        return False
    return os.path.isfile(copy)


def _read_db(db_path: str, key: bytes | None) -> list[dict]:
    """只读打开 Cookie 库（复制一份，避免 Chrome 占用），返回门户域 Cookie。"""
    tmpdir = tempfile.mkdtemp(prefix="portal_ck_")
    copy = os.path.join(tmpdir, "Cookies")
    try:
        try:
            shutil.copy2(db_path, copy)
        except PermissionError:
            # Chrome 正在运行、文件被占用：备份模式复制（限时，拿不到就跳过，绝不挂住）
            print("[portal-cookie] Chrome 正在运行，Cookie 库被占用，改用备份模式（限时 10 秒）")
            if not _copy_locked(db_path, copy):
                return []
        conn = sqlite3.connect(copy, timeout=3)
        try:
            rows = conn.execute(
                "SELECT host_key, name, encrypted_value, path FROM cookies "
                "WHERE " + " OR ".join("host_key LIKE ?" for _ in PORTAL_HOST_HINTS),
                tuple(f"%{hint}%" for hint in PORTAL_HOST_HINTS),
            ).fetchall()
        finally:
            conn.close()
        items = []
        locked = 0
        for host, name, encrypted, path in rows:
            value = _decrypt_value(encrypted, key)
            if not value:
                locked += 1
                continue
            if name:
                items.append({"name": str(name), "value": value, "domain": str(host), "path": str(path or "/")})
        if locked:
            # 新版 Chrome / Edge（127+）的门户 Cookie 用 App-Bound 加密（v20），
            # 主密钥解不开，只能靠浏览器自己解 —— 也就是必须走 CDP。
            print(f"[portal-cookie] 该库有 {locked} 条门户 Cookie 解不开"
                  "（浏览器启用了 App-Bound 加密 v20，仅浏览器自己可解）")
        return items
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _from_chrome_db() -> list[dict]:
    best: list[dict] = []
    for browser, root in _browser_roots():
        key = _chrome_aes_key(root)
        for profile, db in _profile_dbs(root):
            items = _read_db(db, key)
            if not items:
                continue
            names = {i["name"] for i in items}
            print(f"[portal-cookie] {browser}/{profile} 读到 {len(items)} 个门户 Cookie"
                  f"（{'有' if names & set(KEY_NAMES) else '无'} WDK 关键项）")
            if len(items) > len(best):
                best = items
    return best


# --------------------------------------------------------------------------- #
# 对外
# --------------------------------------------------------------------------- #
def collect_portal_cookies() -> list[dict]:
    """取门户登录态 Cookie：先 CDP，再 Chrome 库；同名以先拿到的为准。"""
    items = _from_cdp()
    have = {item["name"] for item in items}
    if not set(KEY_NAMES) <= have:
        for item in _from_chrome_db():
            if item["name"] not in have:
                items.append(item)
                have.add(item["name"])
    if not set(KEY_NAMES) <= have:
        print("[portal-cookie] 没能取到完整的 WDK 三件套。可靠做法是让浏览器以 "
              "--remote-debugging-port=9222 启动（影刀/登录器的浏览器启动参数），"
              "平台会通过 CDP 读到门户域 Cookie；否则只能在「平台账号」里手工更新门户登录态")
    return items


def cookie_string(items: list[dict] | None = None) -> str:
    items = items if items is not None else collect_portal_cookies()
    return "; ".join(f"{item['name']}={item['value']}" for item in items if item.get("name"))


def merge_into(cookies: list[dict]) -> tuple[list[dict], int]:
    """把门户 Cookie 合并进一份账号 Cookie 列表，返回 (列表, 变更数)。

    同名以浏览器里的为准（浏览器是最新登录态），新增的追加到末尾。
    """
    portal = collect_portal_cookies()
    if not portal:
        return cookies, 0
    merged = [dict(item) for item in cookies]
    index = {str(item.get("name") or ""): item for item in merged}
    changed = 0
    for item in portal:
        name = str(item.get("name") or "")
        if not name:
            continue
        if name in index:
            if str(index[name].get("value")) != str(item["value"]):
                index[name]["value"] = item["value"]
                changed += 1
            continue
        fresh = {"name": name, "value": item["value"], "domain": item.get("domain") or "", "path": "/"}
        merged.append(fresh)
        index[name] = fresh
        changed += 1
    return merged, changed


if __name__ == "__main__":
    result = collect_portal_cookies()
    if "--json" in sys.argv:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print("; ".join(f"{i['name']}={i['value']}" for i in result if i.get("name")))
