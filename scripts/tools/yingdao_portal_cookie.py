# -*- coding: utf-8 -*-
# 影刀「执行Python代码」专用：读取本机 Chrome 里的电商平台A营销平台 Cookie（WDK_*）
#
# 用法：把本文件内容“整段”粘贴进影刀的 Python 代码块（不要再套 def / if __name__），
#       运行后可用变量 cookie_str，形如：
#       WDK_SECRET=xxx; WDK_UA=yyy; WDKSESSID=zzz
#
# 说明：门户页 https://txcs.portal.tmall.com/mmc-market-across/pages/TmallActivityHomePage/index.html
#       会给 mmc-merchant-gateway.hemaos.com 下发这三个 Cookie，它们挂在 .hemaos.com 域、且是
#       HttpOnly（多数还是分区 Cookie），所以影刀「获取Cookie」和网页监听都拿不到，但浏览器本地
#       库里是有的。本脚本先走 CDP（最可靠），再读 Chrome Cookie 库（需要 cryptography）。
#
# 兼容：Python 3.6+，不依赖 pywin32；CDP 通道纯标准库。

import base64
import ctypes
import json
import os
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from ctypes import wintypes

HOST_HINT = "hemaos"                            # 只取门户/网关域
WANT = ("WDK_SECRET", "WDK_UA", "WDKSESSID")    # 关键登录态
DEBUG = "--debug" in sys.argv


def log(*args):
    if DEBUG:
        print("[portal-cookie]", *args)


# ---------------------------------------------------------------- Windows DPAPI
class _BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(data):
    """用 Windows DPAPI 解密（Chrome 主密钥就是它加密的），免装 pywin32。"""
    buf = ctypes.create_string_buffer(data, len(data))
    src = _BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    out = _BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out))
    if not ok:
        raise OSError("DPAPI 解密失败")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def aes_gcm_decrypt(key, nonce, payload):
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        return AESGCM(key).decrypt(nonce, payload, None)
    except ImportError:
        pass
    try:
        from Crypto.Cipher import AES
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
        plain, _tag = cipher.decrypt_and_verify(payload[:-16], payload[-16:])
        return plain
    except ImportError:
        raise RuntimeError("缺少 cryptography（或 pycryptodome），请先 pip install cryptography")


# ------------------------------------------------------------------ 通道 A：CDP
def ws_call(ws_url, payload, want_id=1, timeout=6.0):
    """最小 WebSocket 客户端：连 CDP、发一条命令、等 id 对应的返回。"""
    from urllib.parse import urlparse

    parsed = urlparse(ws_url)
    host = parsed.hostname
    port = parsed.port or 80
    path = parsed.path + (("?" + parsed.query) if parsed.query else "")
    sock = socket.create_connection((host, port), timeout=timeout)

    def read_exact(size):
        buf = b""
        while len(buf) < size:
            chunk = sock.recv(size - len(buf))
            if not chunk:
                raise OSError("连接已关闭")
            buf += chunk
        return buf

    try:
        key = base64.b64encode(os.urandom(16)).decode()
        handshake = (
            "GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n"
            % (path, host, port, key)
        )
        sock.sendall(handshake.encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                raise OSError("WebSocket 握手失败")
            head += chunk

        data = payload.encode("utf-8")
        mask = os.urandom(4)
        frame = bytearray([0x81])
        if len(data) < 126:
            frame.append(0x80 | len(data))
        elif len(data) < 65536:
            frame.append(0x80 | 126)
            frame += struct.pack(">H", len(data))
        else:
            frame.append(0x80 | 127)
            frame += struct.pack(">Q", len(data))
        frame += mask
        frame += bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        sock.sendall(bytes(frame))

        deadline = time.time() + timeout
        while time.time() < deadline:
            first, second = read_exact(2)
            opcode = first & 0x0F
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", read_exact(8))[0]
            body = read_exact(length)
            if opcode == 0x1:
                try:
                    message = json.loads(body.decode("utf-8", "replace"))
                except Exception:
                    continue
                if message.get("id") == want_id:
                    return message
            elif opcode == 0x8:
                raise OSError("WebSocket 被关闭")
        raise OSError("等 CDP 返回超时")
    finally:
        sock.close()


def from_cdp(ports=(9222, 9223, 9224, 9225)):
    """Chrome 带 --remote-debugging-port 时，读全部 Cookie 再筛门户域。"""
    for port in ports:
        try:
            with urllib.request.urlopen("http://127.0.0.1:%d/json" % port, timeout=1.5) as resp:
                targets = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            log("CDP 端口", port, "不可用:", exc)
            continue
        pages = [t for t in targets if t.get("webSocketDebuggerUrl")]
        if not pages:
            continue
        pages.sort(key=lambda t: 0 if ("tmall" in str(t.get("url")) or "hemaos" in str(t.get("url"))) else 1)
        try:
            reply = ws_call(pages[0]["webSocketDebuggerUrl"],
                            json.dumps({"id": 1, "method": "Storage.getCookies", "params": {}}))
        except Exception as exc:
            log("CDP", port, "调用失败:", exc)
            continue
        cookies = ((reply.get("result") or {}).get("cookies") or [])
        items = [{"name": c.get("name"), "value": c.get("value"), "domain": c.get("domain")}
                 for c in cookies if HOST_HINT in str(c.get("domain") or "")]
        log("CDP", port, "全部", len(cookies), "个，门户域", len(items), "个")
        if items:
            return items
    return []


# --------------------------------------------------------- 通道 B：Chrome Cookie 库
def chrome_roots():
    local = os.environ.get("LOCALAPPDATA") or ""
    roaming = os.environ.get("APPDATA") or ""
    roots = [
        os.path.join(local, "Google", "Chrome", "User Data"),
        os.path.join(roaming, "Google", "Chrome", "User Data"),
        os.path.join(local, "Google", "Chrome Beta", "User Data"),
    ]
    found = [r for r in roots if os.path.isdir(r)]
    log("Chrome 用户目录:", found)
    return found


def master_key(chrome_dir):
    try:
        path = os.path.join(chrome_dir, "Local State")
        handle = open(path, encoding="utf-8")
        try:
            state = json.load(handle)
        finally:
            handle.close()
        raw = base64.b64decode(state["os_crypt"]["encrypted_key"])[5:]   # 去掉 "DPAPI"
        return dpapi_unprotect(raw)
    except Exception as exc:
        log("取 Chrome 主密钥失败:", exc)
        return None


def decrypt_value(value, key):
    if not value:
        return ""
    if value[:3] in (b"v10", b"v20"):
        if not key:
            return ""
        try:
            return aes_gcm_decrypt(key, value[3:15], value[15:]).decode("utf-8", "replace")
        except Exception:
            return ""      # v20（Chrome 127+ App-Bound）纯 Python 解不开，交给 CDP
    try:
        return dpapi_unprotect(value).decode("utf-8", "replace")
    except Exception:
        return ""


def copy_locked(db, tmpdir):
    """Chrome 运行时 Cookie 库被占用：先普通复制，失败用备份模式（需管理员）。"""
    dest = os.path.join(tmpdir, os.path.basename(db))
    try:
        shutil.copy2(db, dest)
        return dest
    except PermissionError:
        pass
    subprocess.run(["robocopy", os.path.dirname(db), tmpdir, os.path.basename(db),
                    "/B", "/NFL", "/NDL", "/NJH", "/NJS"], capture_output=True)
    return dest if os.path.isfile(dest) else ""


def read_profile(profile_dir, key):
    db = os.path.join(profile_dir, "Network", "Cookies")
    if not os.path.isfile(db):
        return []
    tmpdir = tempfile.mkdtemp(prefix="portal_ck_")
    try:
        copy = copy_locked(db, tmpdir)
        if not copy:
            log("Cookie 库被占用且复制失败:", db)
            return []
        conn = sqlite3.connect(copy, timeout=3)
        try:
            rows = conn.execute(
                "SELECT host_key, name, encrypted_value FROM cookies WHERE host_key LIKE ?",
                ("%" + HOST_HINT + "%",),
            ).fetchall()
        finally:
            conn.close()
        items = []
        for host, name, encrypted in rows:
            value = decrypt_value(encrypted, key)
            if name and value:
                items.append({"name": str(name), "value": value, "domain": str(host)})
        log(profile_dir, "→", len(items), "个门户 Cookie")
        return items
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def collect():
    """先 CDP，不够再读本地库补齐。"""
    items = from_cdp()
    if set(WANT).issubset({i["name"] for i in items}):
        return items
    best = list(items)
    have = {i["name"] for i in best}
    for root in chrome_roots():
        key = master_key(root)
        try:
            profiles = [os.path.join(root, n) for n in os.listdir(root)]
        except Exception:
            continue
        for profile in profiles:
            found = read_profile(profile, key)
            if set(WANT).issubset({i["name"] for i in found}):
                return found
            for item in found:
                if item["name"] not in have:
                    best.append(item)
                    have.add(item["name"])
    if not best:
        log("没读到门户 Cookie：Chrome 127+ 的 v20 加密需用 CDP；请给 Chrome 加 "
            "--remote-debugging-port=9222 后重试，或关闭 Chrome 再取")
    return best


# ------------------------------------------------------------------------ 入口
_items = collect()
cookie_str = "; ".join("%s=%s" % (i["name"], i["value"]) for i in _items if i.get("name"))

if not set(WANT).issubset({i["name"] for i in _items}):
    print("[portal-cookie] 没取全 WDK 三项，当前拿到：" + (", ".join(sorted(i["name"] for i in _items)) or "无"))

print(cookie_str)
