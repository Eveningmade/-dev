# -*- coding: utf-8 -*-
"""Cookie 落库：把平台账号登录成功后拿到的 Cookie 写入公司数据库的存储表。

对应《平台账号cookie存储字典表》：`id / update_time / platform_name / shop_name / cookie /
custom_parameter_1 / custom_parameter_2 / custom_parameter_3`（默认表名 `cookie_store`）。

* 默认按 **(platform_name, shop_name)** 做「有则更新、无则插入」，不产生重复行；
* `cookie` 字段默认写 Cookie 字符串（`a=1; b=2`），也可选写 JSON 数组；
* 写入前会检查目标列长度：列装不下时给出明确提示（附 SQL Server 的 ALTER 语句），不会静默截断；
* **落库失败不影响登录结果**：只会在账号提示里追加原因、写服务器日志，登录本身照常成功。

本模块只负责「拼行 + 写库」，配置由 `services/integrations.py` 统一存取（`integration.cookie_sink`）。
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from ..models import Credential, DataSource, Platform
from ..security import decrypt_json
from . import db_executor

KEY = "cookie_sink"
LAST_SETTING_KEY = "cookie_sink_last"
DEFAULT_TABLE = "cookie_store"

TABLE_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]*$")
FIXED_COLUMNS = ("update_time", "platform_name", "shop_name", "sub_shop_name", "cookie",
                 "custom_parameter_1", "custom_parameter_2", "custom_parameter_3")

# custom_parameter_1/2/3 的取值来源
SOURCE_OPTIONS = [
    {"value": "", "label": "留空"},
    {"value": "platform_name", "label": "平台名称"},
    {"value": "platform_code", "label": "平台编码"},
    {"value": "shop_name", "label": "店铺名称"},
    {"value": "account_name", "label": "平台账号名称"},
    {"value": "username", "label": "账号用户名"},
]

SCHEMA_ITEM: dict = {
    "key": KEY,
    "name": "Cookie 落库（公司数据库）",
    "desc": "平台账号登录成功后，把 Cookie 写进公司数据库的存储表（约定表 cookie_store："
            "update_time / platform_name / shop_name / cookie / custom_parameter_1~3），"
            "默认按「平台名称 + 店铺名称」有则更新、无则插入，供其他系统直接取用。",
    "fields": [
        {"key": "enabled", "label": "是否启用", "type": "select", "required": True,
         "options": [{"value": "1", "label": "启用"}, {"value": "0", "label": "停用"}]},
        {"key": "datasource_id", "label": "目标数据库", "type": "select", "required": True,
         "options_from": "datasources",
         "help": "选一条已连接的 SQL Server 数据源；平台只往这份配置指定的表写 Cookie"
                 "（数据源的「只读保护」约束的是 SQL 控制台与 SQL 任务）"},
        {"key": "table", "label": "表名", "required": True, "placeholder": DEFAULT_TABLE},
        {"key": "key_fields", "label": "唯一键（重复时更新哪一行）", "type": "select", "required": True,
         "options": [
             {"value": "platform_name,shop_name,sub_shop_name", "label": "平台名称 + 店铺名称 + 子店铺名称（多仓库账号推荐）"},
             {"value": "platform_name,shop_name", "label": "平台名称 + 店铺名称（单账号）"},
             {"value": "platform_name,shop_name,username", "label": "平台名称 + 店铺名称 + 用户名"},
         ]},
        {"key": "cookie_format", "label": "cookie 字段写什么", "type": "select", "required": True,
         "options": [{"value": "string", "label": "Cookie 字符串（a=1; b=2）"},
                     {"value": "json", "label": "JSON 数组（含 domain/path/expires）"}]},
        {"key": "truncate", "label": "内容超过列长度时", "type": "select", "required": True,
         "options": [{"value": "0", "label": "报错并提示（推荐，先把列改宽）"},
                     {"value": "1", "label": "截断后保存（会丢登录态，慎用）"}]},
        {"key": "custom_parameter_1", "label": "自定义参数1 取值", "type": "select", "options": SOURCE_OPTIONS},
        {"key": "custom_parameter_2", "label": "自定义参数2 取值", "type": "select", "options": SOURCE_OPTIONS},
        {"key": "custom_parameter_3", "label": "自定义参数3 取值", "type": "select", "options": SOURCE_OPTIONS},
    ],
    "test_label": "测试写入一行",
    "test_hint": "会用「店铺名称 = Cookie落库自检」写一行再删除，用来确认表结构与写入权限；"
                 "同时检查 cookie 列能不能装下真实 Cookie",
}

DEFAULTS: dict = {
    "enabled": "1",
    "table": DEFAULT_TABLE,
    "key_fields": "platform_name,shop_name,sub_shop_name",
    "cookie_format": "string",
    "truncate": "0",
    "custom_parameter_1": "",
    "custom_parameter_2": "",
    "custom_parameter_3": "",
}


# --------------------------------------------------------------------------- #
# 配置读取 / 校验
# --------------------------------------------------------------------------- #
def normalize(config: dict | None) -> dict:
    result = dict(DEFAULTS)
    for key, value in (config or {}).items():
        if value is None or value == "":
            continue
        result[key] = value
    result["table"] = str(result.get("table") or DEFAULT_TABLE).strip()
    result["key_fields"] = str(result.get("key_fields") or DEFAULTS["key_fields"]).strip()
    return result


def is_enabled(config: dict | None) -> bool:
    return str(normalize(config).get("enabled", "1")).strip().lower() not in ("0", "false", "no", "off")


def ready(config: dict | None) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：Cookie 落库")


def _key_fields(config: dict) -> list[str]:
    fields = [item.strip() for item in str(config.get("key_fields") or "").split(",") if item.strip()]
    # 多仓库账号：同一 平台+店铺 下每个仓库必须独立成行，唯一键强制包含 sub_shop_name
    if fields and "sub_shop_name" not in fields:
        fields.append("sub_shop_name")
    return fields or ["platform_name", "shop_name", "sub_shop_name"]


# --------------------------------------------------------------------------- #
# 账号引用：平台名称 + 店铺名称 + 子店铺名称（三者合起来唯一）
# 管道「使用平台账号」可以直接引用存储表里的一行 Cookie，取值更灵活。
# --------------------------------------------------------------------------- #
REF_PREFIX = "cookie_store|"


def account_ref(platform_name: str, shop_name: str, sub_shop_name: str = "") -> str:
    return "%s%s|%s|%s" % (REF_PREFIX, platform_name or "", shop_name or "", sub_shop_name or "")


def parse_ref(ref) -> dict | None:
    """把「cookie_store|平台|店铺|子店铺」解析成三段；不是该格式返回 None。"""
    if not isinstance(ref, str) or not ref.startswith(REF_PREFIX):
        return None
    parts = ref.split("|", 3)
    if len(parts) < 4:
        return None
    return {"platform_name": parts[1], "shop_name": parts[2], "sub_shop_name": parts[3]}


def account_label(platform_name: str, shop_name: str, sub_shop_name: str = "") -> str:
    return " / ".join(x for x in (platform_name or "", shop_name or "", sub_shop_name or "") if x)


# --------------------------------------------------------------------------- #
# 拼行
# --------------------------------------------------------------------------- #
def build_row(config: dict, credential: Credential, platform: Platform | None,
              cookies: list[dict], cookie_string: str, sub_shop_name: str = "",
              shop_name: str = "") -> dict:
    data = normalize(config)
    if str(data.get("cookie_format")) == "json":
        cookie_text = json.dumps(cookies or [], ensure_ascii=False)
    else:
        cookie_text = cookie_string or ""
    row = {
        "update_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "platform_name": (platform.name if platform else credential.platform) or "",
        "shop_name": shop_name or credential.shop_name or credential.name or "",
        # 仓库子账号名（多仓库账号：每个仓库一行）；普通账号留空
        "sub_shop_name": sub_shop_name or "",
        "cookie": cookie_text,
        "username": credential.username or "",
        "platform_code": (platform.code if platform else "") or "",
        "account_name": credential.name or "",
    }
    for index in (1, 2, 3):
        field = f"custom_parameter_{index}"
        row[field] = str(row.get(str(data.get(field) or ""), "") or "")
    return row


# --------------------------------------------------------------------------- #
# 数据源与列长度
# --------------------------------------------------------------------------- #
def _datasource(db: Session, config: dict) -> DataSource:
    ds = db.get(DataSource, int(config["datasource_id"]))
    if ds is None:
        raise ValueError("目标数据库不存在，请重新选择")
    if not ds.enabled:
        raise ValueError(f"数据源「{ds.name}」已停用")
    return ds


def column_lengths(ds: DataSource, table: str) -> dict[str, int]:
    """各文本列的最大长度：{列名: 长度}，varchar(max) 记为 -1。"""
    engine = db_executor.get_engine(ds)
    sql = (
        "SELECT COLUMN_NAME, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME = :table"
    )
    with engine.connect() as conn:
        rows = conn.execute(text(sql), {"table": table}).fetchall()
    return {str(row[0]): int(row[1]) if row[1] is not None else -1 for row in rows}


def alter_hint(ds: DataSource, table: str, column: str) -> str:
    return (f'ALTER TABLE {table} ALTER COLUMN {column} VARCHAR(MAX);  -- 在 {ds.database} 上执行后重试')


def _write(engine, table: str, row: dict, key_fields: list[str]) -> str:
    # 示例版：核心实现已移除
    return None


# --------------------------------------------------------------------------- #
# 对外：登录成功后同步
# --------------------------------------------------------------------------- #
def _cookies_of(credential: Credential) -> list[dict]:
    value = decrypt_json(credential.cookie_enc) if credential.cookie_enc else []
    return value if isinstance(value, list) else []


def _sub_rows(data: dict, credential: Credential, platform: Platform | None, cookies, cookie_string,
              shop_name: str = "") -> list[dict]:
    """多仓库账号：每个启用的子账号（仓库）各生成一行，仓库名写入 sub_shop_name。"""
    rows = []
    for sub in (credential.subs or []):
        if not sub.enabled:
            continue
        sub_cookies = _cookies_of(sub)
        sub_string = "; ".join("%s=%s" % (c.get("name"), c.get("value")) for c in sub_cookies)
        extra = decrypt_json(sub.extra_enc) or {}
        warehouse = str(extra.get("warehouse") or sub.shop_name or sub.name or "").strip()
        rows.append(build_row(data, credential, platform, sub_cookies, sub_string,
                              sub_shop_name=warehouse, shop_name=shop_name))
    return rows


def _pick_shop_name(db: Session, data: dict, credential: Credential, platform: Platform | None) -> str:
    """选落库用的 shop_name。

    影刀流程用「账号名」当 shop_name、平台默认用「店铺名」；若存储表里已经有这个账号的仓库行，
    就沿用它已用的 shop_name，避免同一个仓库被写成两套行。
    """
    candidates = [n for n in dict.fromkeys([credential.shop_name or "", credential.name or ""]) if n]
    if len(candidates) < 2:
        return candidates[0] if candidates else ""
    try:
        ds = _datasource(db, data)
        table = data["table"]
        platform_name = (platform.name if platform else credential.platform) or ""
        sql = (f"SELECT shop_name, COUNT(1) AS c FROM {table} "
               f"WHERE platform_name = :p AND shop_name IN :shops "
               f"AND sub_shop_name IS NOT NULL AND sub_shop_name <> '' GROUP BY shop_name")
        stmt = text(sql).bindparams(bindparam("shops", expanding=True))
        with db_executor.get_engine(ds).connect() as conn:
            rows = conn.execute(stmt, {"p": platform_name, "shops": candidates}).fetchall()
        if rows:
            best = max(rows, key=lambda r: r[1])
            name = best[0]
            if (ds.kind or "").lower() == "sqlserver":
                name = db_executor.repair_sqlserver_text(name)
            if name:
                return str(name)
    except Exception as exc:
        print(f"[cookie-sink] 判定店铺名失败（用默认）：{exc}")
    return candidates[0]


# 门户登录态是「一次登录一组」：这三个必须来自同一次登录，混用会被网关直接拒绝（500）
WDK_SESSION_KEYS = ("WDK_SECRET", "WDK_UA", "WDKSESSID")


def merge_cookie_strings(new_text: str, old_text: str) -> tuple[str, int]:
    """两份 Cookie 串合并：同名以新值为准，旧串里独有的键追加到末尾。

    返回 (合并结果, 补回的键数)。用途：登录只抓到登录站那套 Cookie 时，别把手工补的
    门户登录态（WDK_SECRET / WDK_UA / WDKSESSID 等）冲掉。

    例外：新串里只要带了任意一个 WDK_* 键，就认为整组登录态都换新了，
    旧串里剩下的同组键要丢掉 —— 否则容易出现「SECRET/UA 是新的、SESSID 还是旧的」，
    网关会返回 200 + success=false/500，看起来像 Cookie 没生效。
    """
    new_names = set()
    for piece in str(new_text or "").split(";"):
        piece = piece.strip()
        if piece and "=" in piece:
            new_names.add(piece.split("=", 1)[0].strip())
    replace_wdk = any(name in new_names for name in WDK_SESSION_KEYS)

    seen = set()
    parts = []
    for text in (new_text, old_text):
        for piece in str(text or "").split(";"):
            piece = piece.strip()
            if not piece or "=" not in piece:
                continue
            name = piece.split("=", 1)[0].strip()
            if not name or name in seen:
                continue
            if replace_wdk and name in WDK_SESSION_KEYS and name not in new_names:
                continue  # 旧的同组登录态，丢弃
            seen.add(name)
            parts.append(piece)
    new_count = len([p for p in str(new_text or "").split(";") if "=" in p])
    return "; ".join(parts), max(0, len(parts) - new_count)


def update_cookie_keys(db: Session, ref: str, values: dict, *, keys_config: dict | None = None) -> dict:
    # 示例版：核心实现已移除
    return {}


def _merge_with_existing(engine, table: str, row: dict, keys: list[str]) -> int:
    # 示例版：核心实现已移除
    return 0


def sync(db: Session, config: dict | None, credential: Credential, platform: Platform | None,
         cookies: list[dict], cookie_string: str) -> dict:
    # 示例版：核心实现已移除
    return 0


def _cookie_columns(ds: DataSource, table: str) -> list[str]:
    """表里所有像 Cookie 的列：cookie 排最前，其余 cookie2 / cookie_2 … 依次跟上。

    影刀流程把「营销平台（门户网关）」的 Cookie 单独放一列时，读回来要一起合并进账号，
    否则管道调网关接口会缺 WDK_SECRET / WDK_UA / WDKSESSID。
    """
    try:
        names = list(column_lengths(ds, table).keys())
    except Exception as exc:
        print(f"[cookie-sink] 读取 Cookie 列失败（按 cookie 单列处理）：{exc}")
        return ["cookie"]
    picked = [n for n in names if str(n).lower() == "cookie"]
    picked += [n for n in names if str(n).lower().startswith("cookie") and str(n).lower() != "cookie"]
    return picked or ["cookie"]


def cookie_pairs(raw) -> list[tuple[str, str]]:
    """把一列 Cookie 解析成 [(name, value)]。

    支持三种写法（影刀不同指令输出格式不一样）：
      * 字符串：``a=1; b=2``
      * JSON 列表：``[{"name":"a","value":"1"}, ...]``（「获取筛选所有Cookie」的输出）
      * JSON 字典：``{"a":"1","b":"2"}``
    """
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith(("[", "{")):
        try:
            data = json.loads(text)
        except Exception:
            data = None
        if data is None:
            try:  # 影刀有时把对象当字符串打印：[{'name': 'a', 'value': '1'}]
                import ast

                data = ast.literal_eval(text)
            except Exception:
                data = None
        if isinstance(data, list):
            pairs = []
            for item in data:
                if isinstance(item, dict):
                    name = item.get("name") or item.get("Name") or item.get("key")
                    value = item.get("value", item.get("Value", ""))
                    if name:
                        pairs.append((str(name).strip(), str(value)))
                elif isinstance(item, (list, tuple)) and len(item) >= 2:
                    pairs.append((str(item[0]).strip(), str(item[1])))
            if pairs:
                return pairs
        elif isinstance(data, dict):
            pairs = [(str(k).strip(), str(v)) for k, v in data.items() if str(k).strip()]
            if pairs:
                return pairs
    pairs = []
    for piece in text.split(";"):
        piece = piece.strip()
        if not piece or "=" not in piece:
            continue
        name, _, value = piece.partition("=")
        if name.strip():
            pairs.append((name.strip(), value.strip()))
    return pairs


# 门户网关登录态：影刀抓不到，通常单独维护在 cookie2 这类附加列里。
# 这几个键反过来「后出现的列优先」，否则 cookie 里的旧 SESSID 会把 cookie2 里的新值盖掉。
PORTAL_COOKIE_KEYS = ("WDK_SECRET", "WDK_UA", "WDKSESSID", "X-XSRF-TOKEN")


def _merge_cookie_text(columns: list[str], values) -> str:
    """把多列 Cookie 合并成一条字符串。

    普通 Cookie：靠前列优先（cookie 优先于 cookie2）；
    门户登录态（WDK_* / X-XSRF-TOKEN）：靠后列优先（cookie2 优先于 cookie），
    这样只在 cookie2 里维护 WDKSESSID 也能生效。
    """
    merged: dict[str, str] = {}
    order: list[str] = []
    for _column, raw in zip(columns, values):
        for name, value in cookie_pairs(raw):
            if not name:
                continue
            if name in PORTAL_COOKIE_KEYS:
                if name not in merged:
                    order.append(name)
                merged[name] = value
            elif name not in merged:
                merged[name] = value
                order.append(name)
    return "; ".join("%s=%s" % (name, merged[name]) for name in order)


def read_sub_rows(db: Session, config: dict | None, credential: Credential,
                  platform: Platform | None) -> list[dict]:
    # 示例版：核心实现已移除
    return []


def read_accounts(db: Session, config: dict | None) -> list[dict]:
    # 示例版：核心实现已移除
    return []


def read_row(db: Session, config: dict | None, platform_name: str, shop_name: str,
             sub_shop_name: str = "") -> dict:
    # 示例版：核心实现已移除
    return None


def table_columns(db: Session, config: dict | None) -> list[str]:
    # 示例版：核心实现已移除
    return []


def read_cookie(db: Session, config: dict | None, platform_name: str, shop_name: str,
                sub_shop_name: str = "") -> str:
    # 示例版：核心实现已移除
    return []


def read_platform_cookie(db: Session, config: dict | None, platform_name: str) -> str:
    # 示例版：核心实现已移除
    return ""


def _record(db: Session, credential: Credential, ok: bool, message: str) -> dict:
    print(f"[cookie-sink] {credential.name}：{message}")
    try:
        from ..models import SystemSetting

        payload = json.dumps({
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "account": credential.name,
            "ok": ok,
            "message": message[:300],
        }, ensure_ascii=False)
        row = db.query(SystemSetting).filter(SystemSetting.key == LAST_SETTING_KEY).first()
        if row is None:
            db.add(SystemSetting(key=LAST_SETTING_KEY, value=payload))
        else:
            row.value = payload
        if not ok:
            credential.last_login_msg = f"{(credential.last_login_msg or '')[:300]}；{message[:180]}"
        db.commit()
    except Exception as exc:
        print(f"[cookie-sink] 记录状态失败：{exc}")
    return {"ok": ok, "message": message}


def last(db: Session) -> dict:
    """最近一次落库结果（页面展示用）。"""
    from ..models import SystemSetting

    row = db.query(SystemSetting).filter(SystemSetting.key == LAST_SETTING_KEY).first()
    if row is None or not row.value:
        return {}
    try:
        return json.loads(row.value)
    except Exception:
        return {}


# --------------------------------------------------------------------------- #
# 自检 / 测试写入
# --------------------------------------------------------------------------- #
def test_write(db: Session, config: dict | None) -> dict:
    # 示例版：核心实现已移除
    return {"ok": False, "message": "示例版未实现：Cookie 落库"}
