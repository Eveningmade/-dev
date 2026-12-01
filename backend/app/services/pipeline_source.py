# -*- coding: utf-8 -*-
"""接口取数管道：内置运行器源码。

平台把这段源码注入成内置脚本 `_builtin_pipeline`，运行时由参数 `_pipeline`
（管道配置）驱动，完成：

    请求接口（分页） → 原样打印/保存返回 JSON → 按路径提取数组 → 只保留指定字段
    → （可选）执行 Python 代码处理 → 按字段映射写入数据库 → 下一页

脚本只依赖标准库（HTTP 用 urllib），写库时才需要 SQLAlchemy 与对应数据库驱动。
"""
from __future__ import annotations

PIPELINE_SCRIPT_NAME = "接口取数管道（内置）"
PIPELINE_SCRIPT_CODE = "_builtin_pipeline"

PIPELINE_SOURCE = r'''# -*- coding: utf-8 -*-
"""接口取数管道（平台内置运行器，自动生成，请勿修改）"""
import atexit
import csv
import hashlib
import json
import os
import random
import re
import ssl
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

try:
    import sp_sdk
except ImportError:
    class sp_sdk:  # type: ignore
        PARAMS = {}

        @staticmethod
        def log(*args):
            print(*args)

        @staticmethod
        def progress(percent):
            pass

        @staticmethod
        def result(**kwargs):
            return kwargs

        @staticmethod
        def account(name=None):
            return {}


# ------------------------------------------------------------------ 基础工具 --
def log(*args):
    print(*args)
    sys.stdout.flush()


def artifact(name):
    folder = os.environ.get("SP_ARTIFACT_DIR") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "_artifacts")
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, name)


PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


PICK_COND = re.compile(r"^(?P<field>[^=!*^$]+?)\s*(?P<op>==|!=|\*=|^=|\$=|=)\s*(?P<value>.*)$")


def _split_path(path):
    """把 a.b[条件].c 拆成 [(键, 条件)]；条件是 None 表示这一段没写方括号。"""
    parts = []
    buf = ""
    cond = ""
    has_cond = False
    depth = 0
    for ch in str(path):
        if ch == "[" and depth == 0:
            depth, has_cond, cond = 1, True, ""
        elif ch == "]" and depth == 1:
            depth = 0
            parts.append((buf.strip(), cond.strip()))
            buf, cond, has_cond = "", "", False
        elif ch == "[":
            depth += 1
            cond += ch
        elif ch == "]":
            depth -= 1
            cond += ch
        elif ch == "." and depth == 0:
            if buf.strip() or has_cond:
                parts.append((buf.strip(), cond.strip() if has_cond else None))
            buf, cond, has_cond = "", "", False
        elif depth:
            cond += ch
        else:
            buf += ch
    if buf.strip() or has_cond:
        parts.append((buf.strip(), cond.strip() if has_cond else None))
    return parts


def _pick_item(items, cond):
    """从数组里挑一项：数字取第 N 项；field=值 / field*=包含 / field^=前缀 /
    field$=后缀 / field!=不等于 取第一个命中的对象。返回 (值, 是否命中)。"""
    if not isinstance(items, list):
        return None, False
    text = str(cond).strip()
    if not text:
        return items, True
    if text.isdigit():
        return (items[int(text)], True) if int(text) < len(items) else (None, False)
    matched = PICK_COND.match(text)
    if not matched:
        return None, False
    field, op, want = matched.group("field").strip(), matched.group("op"), matched.group("value").strip()
    for item in items:
        if not isinstance(item, dict):
            continue
        value = item.get(field)
        text_value = "" if value is None else str(value)
        if op == "=" and text_value == want:
            return item, True
        if op == "!=" and text_value != want:
            return item, True
        if op == "*=" and want in text_value:
            return item, True
        if op == "^=" and text_value.startswith(want):
            return item, True
        if op == "$=" and text_value.endswith(want):
            return item, True
    return None, False


def dig(obj, path, default=None):
    """按 a.b.c / a.b[0] / a.list[labName=费用比例].labValue 取值。

    方括号 = 从数组里挑一项（数字取第 N 项，field=值 取第一个命中的对象）；
    接口里常见的「标签数组」就靠它取，例如
    planInfo.recordItemAlphaShowDTOList[labName=费用比例].labValue。
    """
    if not path:
        return obj
    current = obj
    for key, cond in _split_path(path):
        if key:
            if isinstance(current, dict):
                current = current.get(key)
            elif isinstance(current, list) and key.isdigit() and int(key) < len(current):
                current = current[int(key)]
            else:
                return default
        if cond is not None:
            current, hit = _pick_item(current, cond)
            if not hit:
                return default
        if current is None:
            return default
    return current


def sub(value, ctx):
    """把 {{变量}} 替换为分页变量；整串就是一个变量时保留原始类型（数字/布尔）。"""
    if isinstance(value, str):
        matched = PLACEHOLDER.fullmatch(value.strip())
        if matched:
            return ctx.get(matched.group(1), value)
        return PLACEHOLDER.sub(lambda m: "" if ctx.get(m.group(1)) is None else str(ctx.get(m.group(1))), value)
    if isinstance(value, dict):
        return {k: sub(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [sub(v, ctx) for v in value]
    return value


# 当次循环的运行变量（分页 / 日期区间 / 令牌）：自定义列与处理代码里同样能用
RUN_CTX = {}

DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d", "%Y.%m.%d")


def parse_day(text, default):
    """把 2026-10-01 / 2026/10/01 / 20261001 解析成日期；空值返回 default。"""
    from datetime import datetime as _dt

    text = str(text or "").strip()
    if not text:
        return default
    for fmt in DATE_FORMATS:
        try:
            return _dt.strptime(text, fmt).date()
        except ValueError:
            continue
    raise RuntimeError("日期「%s」格式无法识别（支持 2026-10-01 / 2026/10/01 / 20261001）" % text)


def build_days(start_text, end_text, variables):
    """日期区间 → 逐天列表；两个都留空时默认只跑「前一天」（报表一般 T+1 出数）。"""
    from datetime import date, timedelta

    yesterday = date.today() - timedelta(days=1)
    start = parse_day(sub(start_text, variables) if start_text else "", yesterday)
    end = parse_day(sub(end_text, variables) if end_text else "", start)
    if end < start:
        raise RuntimeError("结束日期 %s 早于开始日期 %s" % (end, start))
    days = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    if len(days) > 3660:
        raise RuntimeError("日期区间太大（%d 天），请缩小范围" % len(days))
    return days


def day_variables(day, index=0):
    """按天抓取时注入的变量：{{date}} / {{date_compact}} / {{statistical_date}} 等。"""
    start_ts = int(time.mktime(day.timetuple()))
    return {
        "date": day.strftime("%Y-%m-%d"),
        "date_iso": day.strftime("%Y-%m-%d"),
        "date_slash": day.strftime("%Y/%m/%d"),
        "date_compact": day.strftime("%Y%m%d"),
        "statistical_date": day.strftime("%Y-%m-%d"),
        # 秒级时间戳（当天 0 点 / 次日 0 点）：巨量引擎一类接口用 epoch 传日期区间
        "date_ts": str(start_ts),
        "date_end_ts": str(start_ts + 86400),
        "day_index": index + 1,
    }


def payload_item_count(payload):
    """本次响应里「列表元素」的条数（判断当天是否还有下一页，不受字段展开影响）。"""
    path = (EXTRACT.get("path") or "").strip()
    node = dig(payload, path) if path else payload
    if isinstance(node, dict):
        arrays = [v for v in node.values() if isinstance(v, list)]
        node = arrays[0] if arrays else node
    if isinstance(node, list):
        return len(node)
    return 1 if node else 0


def month_bounds(day, offset=-1):
    """相对 day 偏移 offset 个自然月的首末日期（默认上一个自然月），返回 (月初, 月末)。"""
    import calendar

    index = day.year * 12 + (day.month - 1) + offset
    year, month = index // 12, index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return ("%04d-%02d-01" % (year, month), "%04d-%02d-%02d" % (year, month, last))


def flow_variables():
    """自定义列 / 影刀参数可用的占位符：日期、时间戳与所选账号的基本信息。"""
    from datetime import date, datetime as _dt

    now = _dt.now()
    # 补录某一天时，「今天」按补录当天算：接口的日期参数与入库业务日期都指向那一天；
    # 按月补录时按所选月份的月末算（{{last_month}} 另有覆盖，见下方 BACKFILL_MONTH）
    base = now
    if BACKFILL_DATE:
        try:
            base = _dt.strptime(BACKFILL_DATE, "%Y-%m-%d")
        except ValueError:
            base = now
    elif BACKFILL_MONTH:
        try:
            base = _dt.strptime(BACKFILL_MONTH_END, "%Y-%m-%d")
        except ValueError:
            base = now
    account = ACCOUNT or {}
    platform = account.get("platform") or account.get("platform_name") or account.get("platform_code") or ""
    variables = {
        "today": base.strftime("%Y-%m-%d"),
        "yesterday": date.fromordinal(base.toordinal() - 1).strftime("%Y-%m-%d"),
        # 相对日期：近 7 天 / 近 30 天窗口的起始日（超时订单、近 7 天报表这类接口常用）
        "week_ago": date.fromordinal(base.toordinal() - 7).strftime("%Y-%m-%d"),
        "month_ago": date.fromordinal(base.toordinal() - 30).strftime("%Y-%m-%d"),
        # 上一个自然月（月初~月末）：月度报表「每天跑上月数据」用
        "last_month_start": month_bounds(base.date(), -1)[0],
        "last_month_end": month_bounds(base.date(), -1)[1],
        "last_month": month_bounds(base.date(), -1)[0][:7],
        # 当月月初~月末与月份（按月补录时指向所选月份）
        "month": base.strftime("%Y-%m"),
        "month_start": month_bounds(base.date(), 0)[0],
        "month_end": month_bounds(base.date(), 0)[1],
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "timestamp": str(int(time.time())),
        "date": base.strftime("%Y-%m-%d"),
        # 斜杠日期：内容平台C罗盘等接口要求 2026/11/06 这种格式
        "date_slash": base.strftime("%Y/%m/%d"),
        "yesterday_slash": date.fromordinal(base.toordinal() - 1).strftime("%Y/%m/%d"),
        # 秒级时间戳（当天 0 点 / 次日 0 点）：巨量引擎一类接口用 epoch 传日期区间
        "date_ts": str(int(time.mktime(base.timetuple()))),
        "date_end_ts": str(int(time.mktime(base.timetuple())) + 86400),
        "shop_name": account.get("shop_name") or account.get("name") or "",
        "account_name": account.get("name") or "",
        "username": account.get("username") or "",
        "platform_code": account.get("platform_code") or platform,
        "platform_name": platform,
        "platform": platform,
        # 仓库子账号：父账号配置了仓库切换时，每个子账号 = 一个仓库，值为仓库名
        "warehouse": account.get("warehouse") or "",
        "sub_account": account.get("sub_account") or account.get("warehouse") or "",
        "sub_account_name": account.get("sub_account_name") or account.get("warehouse") or "",
        "sub_account_code": account.get("sub_account_code") or account.get("warehouse_code") or "",
        # Cookie 存储表账号：子店铺名称 / 存储表里的店铺名称
        "sub_shop_name": account.get("sub_shop_name") or account.get("sub_account_name") or account.get("warehouse") or "",
        "ptzh_shop_name": account.get("ptzh_shop_name") or account.get("shop_name") or "",
        # 日期区间（按天抓取时才有值）：{{start_date}} / {{end_date}} / {{range_days}}
        "start_date": "",
        "end_date": "",
        "range_days": "",
    }
    if BACKFILL_MONTH:
        # 按月补录：{{month}} / {{last_month}} 都指向所选月份，
        # 月度报表那种「取 {{last_month}} 当业务日期」的配置就能补指定月份
        variables.update({
            "month": BACKFILL_MONTH,
            "month_start": BACKFILL_MONTH_START,
            "month_end": BACKFILL_MONTH_END,
            "last_month": BACKFILL_MONTH,
            "last_month_start": BACKFILL_MONTH_START,
            "last_month_end": BACKFILL_MONTH_END,
        })
    # Cookie 存储表里的其它列（店铺编码 / 供应商号 / 仓库编码…）也能直接写占位符
    for key, value in account.items():
        if key in ("cookies", "cookie_string") or key in variables:
            continue
        if isinstance(value, (str, int, float, bool)):
            variables[key] = value
    variables.update(RUN_CTX)   # 当次循环变量（{{date}} / {{date_compact}} / {{token}} 等）
    return variables


def custom_column_variables():
    """自定义列专用的变量表：除账号信息外，还带管道名与分组。"""
    variables = flow_variables()
    variables.update({
        "pipeline_name": CFG.get("name") or "",
        "category": CFG.get("category") or "",
    })
    return variables


class _SourceResponse:
    """把「影刀流程」的返回包装成与 HTTP 响应一致的结构，复用后续解析/入库逻辑。"""

    def __init__(self, status, text, payload, elapsed):
        self.status = status
        self.text = text
        self.json = payload
        self.elapsed = elapsed


def yingdao_fetch():
    """调用影刀流程：起任务 → 等跑完 → 取输出参数作为数据行。"""
    started = time.time()
    client = getattr(sp_sdk, "yingdao", None)
    if client is None:
        raise RuntimeError("当前运行环境没有 sp_sdk.yingdao()，请升级平台后重试")
    yd = client()
    schedule_uuid = str(SOURCE.get("schedule_uuid") or "").strip()
    if not schedule_uuid:
        raise RuntimeError("影刀来源缺少任务 scheduleUuid")
    robot_uuid = str(SOURCE.get("robot_uuid") or "").strip()
    params = sub(SOURCE.get("params") or [], flow_variables())
    wait_timeout = int(SOURCE.get("wait_timeout") or 600)
    poll_interval = float(SOURCE.get("poll_interval") or 5)
    log("调用影刀流程：任务 %s，应用 %s，参数 %s"
        % (schedule_uuid, robot_uuid or "（任务默认）", json.dumps(params, ensure_ascii=False)))
    result = yd.run_task(schedule_uuid, robot_uuid, params,
                         interval=poll_interval, timeout=wait_timeout)
    outputs = result.get("outputs") or []
    log("影刀流程 %s，输出参数 %d 个：%s"
        % (result.get("status") or "-", len(outputs), [item.get("name") for item in outputs]))
    wanted = str(SOURCE.get("output_param") or "").strip()
    value = ""
    if wanted:
        value = next((str(item.get("value") or "") for item in outputs
                      if str(item.get("name") or "") == wanted), "")
        if not value:
            raise RuntimeError("影刀输出参数里没有找到「%s」：%s" % (wanted, [i.get("name") for i in outputs]))
    else:
        for item in outputs:
            candidate = str(item.get("value") or "")
            if candidate.strip().startswith(("[", "{")):
                value = candidate
                break
            if candidate and not value:
                value = candidate
        if not value:
            raise RuntimeError("影刀流程没有输出数据，请在配置里指定「输出参数名」")
    try:
        payload = json.loads(value)
    except Exception:
        payload = None
    if payload is None:
        # 不是 JSON：按「一行一条文本」兜底，交由字段映射处理
        payload = {"data": [line for line in value.splitlines() if line.strip()]}
        log("输出不是 JSON，按行拆分处理")
    log_json("影刀流程输出（数据来源）", value[:20000] if isinstance(value, str) else json.dumps(
        value, ensure_ascii=False), LOG_JSON_CHARS)
    return _SourceResponse(200, value if isinstance(value, str) else json.dumps(
        payload, ensure_ascii=False), payload, time.time() - started)


def _truthy(value):
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "y", "on")


_mapping_hint_shown = [False]


def warn_mapping_sources(rows):
    """字段映射的源字段必须在最终行里存在，否则该列恒为空。

    最容易踩的坑：在「提取字段」里把目标名改了一个（如 itemcode → barcode），
    但「字段映射」的源字段还指着旧名字，结果整列为空、处理代码再把这些行过滤掉，
    表现就是「抓到了数据却入不了库」。这里在真正入库前后各提示一次。
    """
    if _mapping_hint_shown[0] or not rows:
        return
    available = list(rows[0].keys())
    missing = []
    for entry in (DB.get("mapping") or []):
        src = str(entry.get("source") or "").strip()
        column = str(entry.get("column") or "").strip()
        if not src or not column or src.startswith("="):
            continue
        if src not in available and src not in missing:
            missing.append(src)
    if missing:
        _mapping_hint_shown[0] = True
        log("警告：字段映射的源字段 %s 在最终数据里不存在，这些列会写成空值。"
            "若刚改过「提取字段」的目标名，请把字段映射的源字段一起改。当前可用字段：%s"
            % (", ".join(missing), ", ".join(available[:20])))


def literal_template(col):
    """自定义列的取值模板。

    source 有两种绑定写法（配置向导里是下拉选择，选了就自动落成模板）：
      * var:today / var:date …   运行时参数
      * account:sub_shop_name …  账号数据（Cookie 存储表里存的字段）
    没有 source 的旧配置直接用自己的 value；source 是固定文本时同样用 value。
    """
    value = col.get("value")
    if value is None:
        value = ""
    source = str(col.get("source") or "").strip()
    if source.startswith("var:") or source.startswith("account:") or source.startswith("field:"):
        key = source.split(":", 1)[1].strip()
        if key and "{{" not in str(value):
            return "{{%s}}" % key
    return value


# 按天抓取时，这些「日期列」里的 {{today}} 必须换成当天取数日期，否则整个区间都写成运行日
DATE_COLUMN_NAMES = ("statistical_date", "biz_date", "business_date", "stat_date", "业务日期", "取数日期")
_date_hint_shown = [False]
_overwrite_hint_shown = [False]


def apply_literal_rows(rows):
    """给每行补「自定义列 / 静态列」：业务日期、店铺名称、平台名称等运行期数据。

    来源有两处（兼容）：
      * db.columns —— 专门的「自定义数据列」配置：[{name, source, value, overwrite}]，
        source 可以是 var:<运行时参数> / account:<账号字段> / text，value 支持 {{today}} 等占位符；
      * db.mapping 里以 = 开头的来源 —— 旧式静态列，同样按占位符替换。

    默认「只补空」：处理/提取已经产出同名列（例如按行内供应商拆出来的 shop_name）时不覆盖，
    只有该行这一列没值才填。确实要强制覆盖时给该列加 overwrite=true。
    """
    literals = []  # [(列名, 值模板, 是否强制覆盖)]
    for col in (DB.get("columns") or []):
        if not isinstance(col, dict):
            continue
        name = str(col.get("name") or col.get("column") or "").strip()
        if not name:
            continue
        literals.append((name, literal_template(col), _truthy(col.get("overwrite"))))
    for mapping in (DB.get("mapping") or []):
        source = str(mapping.get("source") or "")
        column = str(mapping.get("column") or "")
        if source.startswith("=") and column:
            literals.append((column, source[1:], True))   # 旧式静态列沿用强制覆盖
    if not literals:
        return rows
    variables = custom_column_variables()
    date_mode = (PAGING.get("mode") or "").lower() == "date"
    replaced = {}
    for row in rows:
        for column, value, overwrite in literals:
            if not overwrite and row.get(column) not in (None, ""):
                continue
            if overwrite and row.get(column) not in (None, ""):
                replaced[column] = replaced.get(column, 0) + 1
            template = value
            if date_mode and column in DATE_COLUMN_NAMES and "{{today}}" in str(template):
                # 按天抓取：业务日期跟着「当天取数日期」走（1 号数据只入 1 号）
                template = str(template).replace("{{today}}", "{{date}}")
                if not _date_hint_shown[0]:
                    _date_hint_shown[0] = True
                    log("按天抓取：「%s」的 {{today}} 按取数日期逐日写入（%s）"
                        % (column, variables.get("date")))
            row[column] = sub(template, variables)
    if replaced and not _overwrite_hint_shown[0]:
        _overwrite_hint_shown[0] = True
        log("警告：自定义列 %s 勾选了「覆盖」，把已有的值整列替换掉了（%s）。"
            "如果这一列是处理代码 / 字段映射算出来的（例如按供应商拆分出的 shop_name），请取消勾选「覆盖」。"
            % ("、".join(replaced.keys()),
               "、".join("%s %d 行" % (k, v) for k, v in replaced.items())))
    return rows


def ordered_columns(rows, mapping):
    """按「字段映射顺序 + 自定义列顺序」输出最终列，供二维表与入库保持一致。"""
    order = []
    for m in mapping:
        col = str(m.get("column") or "").strip()
        if col and col not in order:
            order.append(col)
    for col in (DB.get("columns") or []):
        name = str((col or {}).get("name") or (col or {}).get("column") or "").strip()
        if name and name not in order:
            order.append(name)
    # 兜底：把行里出现但映射里没有的字段也带上
    for row in rows:
        for key in row.keys():
            if key not in order:
                order.append(key)
    return order


def normalize(value):
    """嵌套结构转成可入库的字符串。"""
    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def bounded_rows(rows, limit_chars=30000, max_rows=200):
    """按体积截取行，供配置向导控制台展示（避免结果过大导致回传丢包）。"""
    out = []
    total = 0
    for row in rows[:max_rows]:
        try:
            size = len(json.dumps(row, ensure_ascii=False, default=str))
        except Exception:
            size = 1000
        if out and total + size > limit_chars:
            break
        out.append(row)
        total += size
    return out


def bounded_json(value, max_items=2, max_string=300, limit_chars=200000):
    """裁剪「第一次请求的原始响应」后再放进任务结果。

    完整响应已另存为附件（第1次请求响应.json），结果里只留够看结构的样本。
    否则一批 500 条 × 每条几十个字段的响应会把 run.result 撑到几十 MB，
    任务列表一查就变卡、数据库也跟着膨胀。
    """

    def trim(node):
        if isinstance(node, dict):
            return {key: trim(item) for key, item in node.items()}
        if isinstance(node, list):
            return [trim(item) for item in node[:max_items]]
        if isinstance(node, str) and len(node) > max_string:
            return node[:max_string] + "…"
        return node

    trimmed = trim(value)
    try:
        text = json.dumps(trimmed, ensure_ascii=False, default=str)
    except Exception:
        return {"_note": "响应无法序列化，已省略"}
    if len(text) <= limit_chars:
        return trimmed
    return {
        "_truncated": True,
        "_note": "响应过大，结果里只保留片段；完整内容见「第1次请求响应.json」附件",
        "_size": len(text),
        "_sample": text[:limit_chars],
    }


def flatten(value, prefix=""):
    out = {}
    if isinstance(value, dict):
        for key, item in value.items():
            full = "%s%s" % (prefix, key)
            if isinstance(item, (dict, list)):
                out.update(flatten(item, full + "."))
            else:
                out[full] = item
    elif isinstance(value, list):
        for index, item in enumerate(value):
            out.update(flatten(item, "%s%d." % (prefix, index)))
    else:
        out[prefix.rstrip(".")] = value
    return out


def log_json(label, text, limit):
    pretty = text or ""
    try:
        pretty = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
    except Exception:
        pass
    if len(pretty) > limit:
        pretty = pretty[:limit] + "\n... （内容过长已截断，完整响应见任务附件）"
    log("──────── %s ────────" % label)
    print(pretty)
    sys.stdout.flush()


# ------------------------------------------------------------------ 配置读取 --
PARAMS = getattr(sp_sdk, "PARAMS", {}) or {}
CFG = PARAMS.get("_pipeline") or {}
ACCOUNT = CFG.get("_account") or PARAMS.get("_account") or {}
REQ = CFG.get("request") or {}
PAGING = CFG.get("paging") or {}
EXTRACT = CFG.get("extract") or {}
PROCESS = CFG.get("process") or {}
DB = CFG.get("db") or {}
OUTPUT = CFG.get("output") or {}
SOURCE = CFG.get("source") or {}
SOURCE_TYPE = (SOURCE.get("type") or "http").lower()
# 浏览器来源：先打开站点页面（带账号 Cookie），再在页面里 fetch 接口，
# 让站点的前端脚本自动补签名参数（内容平台C罗盘的 a_bogus / msToken 等）
BROWSER = SOURCE.get("browser") or {}
ONLINE = CFG.get("online_table") or {}
DT_ACCOUNT = (ONLINE.get("_account") or {})

# 补录历史数据：指定某一天时，请求参数里的 {{today}}/{{date}} 与入库的业务日期
# 都按这一天算，而不是运行当天（看板里对「没有运行记录」的日期补数用）
BACKFILL_DATE = str(CFG.get("_backfill_date") or "").strip()
if BACKFILL_DATE:
    try:
        _bf_day = datetime.strptime(BACKFILL_DATE, "%Y-%m-%d").date()
    except ValueError:
        BACKFILL_DATE = ""
    else:
        if (PAGING.get("mode") or "") == "date":
            PAGING["date_start"] = BACKFILL_DATE
            PAGING["date_end"] = BACKFILL_DATE

# 补录历史数据（按月）：指定 YYYY-MM 时，{{month}}/{{month_start}}/{{month_end}} 与
# {{last_month}} 都指向这个月；按日期区间抓取的管道直接抓整月，其它管道整月跑一次
BACKFILL_MONTH = str(CFG.get("_backfill_month") or "").strip()
BACKFILL_MONTH_START = ""
BACKFILL_MONTH_END = ""
if BACKFILL_DATE:
    BACKFILL_MONTH = ""
elif BACKFILL_MONTH:
    try:
        _bf_month = datetime.strptime(BACKFILL_MONTH[:7] + "-01", "%Y-%m-%d").date()
    except ValueError:
        BACKFILL_MONTH = ""
    else:
        BACKFILL_MONTH = _bf_month.strftime("%Y-%m")
        BACKFILL_MONTH_START, BACKFILL_MONTH_END = month_bounds(_bf_month, 0)
        if (PAGING.get("mode") or "") == "date":
            PAGING["date_start"] = BACKFILL_MONTH_START
            PAGING["date_end"] = BACKFILL_MONTH_END

LOG_JSON_CHARS = int(OUTPUT.get("log_json_chars") or 4000)
PREVIEW_ROWS = int(OUTPUT.get("preview_rows") or 50)
SAVE_RAW = OUTPUT.get("save_raw", True)
# 结果大文件改为页面按需从数据库导出，运行不再自动落盘
SAVE_RESULT = OUTPUT.get("save_result", False)
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024
MAX_ARTIFACT_PAGES = 30

COOKIES = {}


def load_cookies():
    for item in ACCOUNT.get("cookies") or []:
        name = item.get("name")
        if name:
            COOKIES[name] = item.get("value")


def cookie_header():
    return "; ".join("%s=%s" % (k, v) for k, v in COOKIES.items())


# ------------------------------------------------------------------ HTTP --
class Resp(object):
    def __init__(self, status, url, text, seconds, headers):
        self.status = status
        self.url = url
        self.text = text
        self.elapsed = seconds
        self.headers = headers

    @property
    def json(self):
        try:
            return json.loads(self.text)
        except Exception:
            return None


def merge_cookies(account_cookie, extra_cookie):
    """账号 Cookie 与「请求头里手填的 Cookie」合并：按名字去重，手填的同名项覆盖账号的。

    有些网关认的不是账号登录站的 Cookie，而是门户站下发的另一套登录态，例如电商平台A的
    营销活动中心网关 mmc-merchant-gateway.hemaos.com 只认门户 txcs.portal.tmall.com
    下发的 WDK_SECRET / WDK_UA / WDKSESSID。这种 Cookie 直接写进请求头即可生效，
    同时不会丢掉账号自带的登录态（两条 Cookie 串直接拼接会让同名项互相打架）。
    """
    merged = {}
    order = []
    for text in (account_cookie or "", extra_cookie or ""):
        for pair in str(text).split(";"):
            pair = pair.strip()
            if not pair or "=" not in pair:
                continue
            name, _, value = pair.partition("=")
            name = name.strip()
            if name not in merged:
                order.append(name)
            merged[name] = value.strip()
    return "; ".join("%s=%s" % (name, merged[name]) for name in order)


def form_body(body):
    """表单体的容错解析：配置里存成对象就直接用，存成文本（编辑器里手改过）先还原成对象。

    支持两种文本写法：JSON 对象 {"a": 1} 与表单串 a=1&b=2。
    """
    if isinstance(body, (dict, list, tuple)):
        return body
    text = str(body or "").strip()
    if not text:
        return {}
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            pass
    return dict(urllib.parse.parse_qsl(text, keep_blank_values=True))


def qianchuan_sign(method, url, body_text):
    """广告平台B请求签名（qc-key / qc-date / qc-auth），算法来自前端 SDK：

    qc-auth = MD5((key + "X&Y" + [body, method, path, date].join("M#N") + "X&Y" + key).upper())
    """
    path = url.split("?")[0]
    key = "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(8))
    date = str(int(time.time() * 1000))
    inner = "M#N".join([body_text or "", (method or "POST").upper(), path, date])
    auth = hashlib.md5((key + "X&Y" + inner + "X&Y" + key).upper().encode("utf-8")).hexdigest()
    return {"qc-key": key, "qc-date": date, "qc-auth": auth}


COOKIE_VAR = re.compile(r"\{\{\s*cookie[:.]\s*([\w\-]+)\s*\}\}")


def fill_cookie_headers(headers):
    """请求头里支持 {{cookie:名称}}：取账号 Cookie 里的同名值（如巨量引擎的 x-csrftoken）。"""
    if not headers:
        return
    for key, value in list(headers.items()):
        if isinstance(value, str) and COOKIE_VAR.search(value):
            headers[key] = COOKIE_VAR.sub(lambda m: COOKIES.get(m.group(1), ""), value)


def apply_request_sign(method, url, headers, body_text):
    """按请求头里的标记 `x-qc-sign: 1` 现算千川签名，并补上 X-CSRFToken（取自账号 Cookie）。"""
    if not headers:
        return
    flag = str(headers.get("x-qc-sign") or headers.get("X-QC-Sign") or "").strip().lower()
    if flag not in ("1", "true", "yes"):
        return
    headers.pop("x-qc-sign", None)
    headers.pop("X-QC-Sign", None)
    csrf = COOKIES.get("csrftoken") or ""
    if csrf and not any(str(k).lower() == "x-csrftoken" for k in headers):
        headers["X-CSRFToken"] = csrf
    headers.update(qianchuan_sign(method, url, body_text))


def http_request(method, url, headers, params, body, body_type, timeout, retry, verify_ssl, retry_delay):
    if params:
        query = urllib.parse.urlencode(params, doseq=True)
        url = url + ("&" if "?" in url else "?") + query
    data = None
    if body not in (None, "", {}) and (body_type or "none") != "none":
        if body_type == "json":
            # 已经是文本就原样发（避免再包一层引号变成 "\"{...}\""）
            data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")
        elif body_type == "form":
            data = urllib.parse.urlencode(form_body(body), doseq=True).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        else:
            data = str(body).encode("utf-8")

    apply_request_sign(method or "GET", url, headers, data.decode("utf-8") if data else "")

    attempt = 0
    last_error = ""
    while attempt <= max(0, retry):
        attempt += 1
        request = urllib.request.Request(url, data=data, method=(method or "GET").upper())
        extra_cookie = ""
        for key, value in (headers or {}).items():
            if value is None or value == "":
                continue
            if str(key).strip().lower() == "cookie":
                extra_cookie = str(value)  # 请求头里手填的 Cookie：与账号 Cookie 合并，不覆盖
                continue
            request.add_header(str(key), str(value))
        cookie = merge_cookies(cookie_header() if COOKIES else "", extra_cookie)
        if cookie:
            request.add_header("Cookie", cookie)
        context = None if verify_ssl else ssl._create_unverified_context()
        started = time.time()
        try:
            with urllib.request.urlopen(request, timeout=timeout, context=context) as resp:
                raw = resp.read()
                for item in resp.headers.get_all("Set-Cookie") or []:
                    first = item.split(";")[0]
                    if "=" in first:
                        key, value = first.split("=", 1)
                        COOKIES[key.strip()] = value.strip()
                return Resp(resp.status, url, raw.decode("utf-8", errors="replace"), time.time() - started, resp.headers)
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", errors="replace")
            last_error = "HTTP %s：%s" % (exc.code, text[:300])
            # 418/429 是平台限流（"操作频率过快"），退避重试；其余 4xx 直接交给调用方判断
            if exc.code < 500 and exc.code not in (418, 429):
                return Resp(exc.code, url, text, time.time() - started, exc.headers)
        except Exception as exc:
            last_error = str(exc)
        if attempt <= max(0, retry):
            wait = retry_delay * attempt   # 线性退避：限流时一轮比一轮等得久
            log("  请求异常（第 %d 次）：%s，%.1f 秒后重试" % (attempt, last_error, wait))
            time.sleep(wait)
    raise RuntimeError("请求失败：%s（%s）" % (last_error, url))


class BrowserFetcher(object):
    """在无头浏览器里执行接口请求：站点前端脚本会自动给请求加签名。

    适用「直接重放 curl 会被风控」的接口（如内容平台C数据罗盘的 a_bogus 与参数绑定）。
    浏览器只在首次请求时启动一次，页面上下文里复用登录态；返回的 Resp 与
    http_request 一致，后面的分页 / 提取 / 映射 / 入库逻辑完全不变。
    """

    FETCH_JS = r"""async (args) => {
      const started = Date.now();
      const init = {
        method: args.method || 'GET',
        credentials: 'include',
        headers: args.headers || {},
      };
      if (args.body) init.body = args.body;
      if (args.timeout && window.AbortSignal && AbortSignal.timeout) {
        init.signal = AbortSignal.timeout(args.timeout);
      }
      const resp = await fetch(args.url, init);
      const text = await resp.text();
      const headerMap = {};
      resp.headers.forEach((value, key) => { headerMap[key] = value; });
      return {status: resp.status, text: text, headers: headerMap,
              elapsed: (Date.now() - started) / 1000};
    }"""

    def __init__(self):
        self._playwright = None
        self._browser = None
        self._page = None

    @staticmethod
    def _cookie_domain(page_url):
        host = urllib.parse.urlparse(page_url).hostname or ""
        parts = [part for part in host.split(".") if part]
        if len(parts) >= 2:
            return "." + ".".join(parts[-2:])
        return host

    def _start(self, page_url):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as exc:
            raise RuntimeError("浏览器来源需要 Playwright，请先 pip install playwright：%s" % exc)
        headless = _truthy(BROWSER.get("headless", True))
        channel = str(BROWSER.get("channel") or "auto").strip()
        # auto：优先用系统自带的 Edge / Chrome（服务器上常见只装了浏览器、没装 Playwright 自带 Chromium）
        channels = [channel] if channel and channel != "auto" else ["msedge", "chrome", ""]
        self._playwright = sync_playwright().start()
        last_error = None
        for name in channels:
            options = {"headless": headless}
            if name:
                options["channel"] = name
            try:
                self._browser = self._playwright.chromium.launch(**options)
                break
            except Exception as exc:
                last_error = exc
        if self._browser is None:
            raise RuntimeError("启动浏览器失败（可在配置里指定浏览器通道，或执行 playwright install）：%s"
                               % last_error)
        context = self._browser.new_context(locale="zh-CN")
        domain = self._cookie_domain(page_url)
        cookies = [{"name": name, "value": value, "domain": domain, "path": "/"}
                   for name, value in COOKIES.items() if name and value]
        if cookies:
            context.add_cookies(cookies)
        self._page = context.new_page()
        self._page.goto(page_url, wait_until="domcontentloaded", timeout=90000)
        wait_ms = int(BROWSER.get("wait_ms") or 6000)
        if wait_ms > 0:
            self._page.wait_for_timeout(wait_ms)
        current = str(self._page.url or "")
        if "login" in current.lower() or "passport" in current.lower():
            raise RuntimeError("浏览器打开页面后被跳到登录页（%s），请更新账号 Cookie" % current)
        log("浏览器已就绪：%s（Cookie %d 个，签名由页面脚本自动附加）" % (page_url, len(cookies)))

    def fetch(self, method, url, headers, body_text, timeout):
        page_url = str(BROWSER.get("page_url") or "").strip()
        if not page_url:
            parsed = urllib.parse.urlparse(url)
            page_url = "%s://%s/" % (parsed.scheme or "https", parsed.netloc)
        if self._page is None:
            self._start(page_url)
        safe_headers = {key: value for key, value in (headers or {}).items()
                        if str(key).lower() not in ("cookie", "content-length", "host")}
        try:
            result = self._page.evaluate(self.FETCH_JS, {
                "url": url,
                "method": (method or "GET").upper(),
                "headers": safe_headers,
                "body": body_text,
                "timeout": int((timeout or 30) * 1000),
            })
        except Exception as exc:
            raise RuntimeError("浏览器内请求失败：%s" % exc)
        return Resp(int(result.get("status") or 0), url, result.get("text") or "",
                    float(result.get("elapsed") or 0), result.get("headers") or {})

    def close(self):
        for obj, name in ((self._page, "close"), (self._browser, "close"), (self._playwright, "stop")):
            if obj is None:
                continue
            try:
                getattr(obj, name)()
            except Exception:
                pass
        self._page = self._browser = self._playwright = None


BROWSER_FETCHER = BrowserFetcher()
if SOURCE_TYPE == "browser":
    atexit.register(BROWSER_FETCHER.close)


def fetch_token():
    """可选：先请求一个「令牌页」，用正则提取令牌供 {{token}} 使用。

    例：猫超 SKU 明细接口要求请求体里带 _scm_token_，而该值只渲染在页面 HTML 里
    （window._scm_token_ = 'xxx'），所以先取页面再提取；空配置直接返回空串。
    """
    cfg = REQ.get("token") or {}
    url = (cfg.get("url") or "").strip()
    if not url:
        return ""
    variables = flow_variables()
    log("获取接口令牌：%s" % sub(url, variables))
    resp = http_request((cfg.get("method") or "GET").upper(), sub(url, variables),
                        sub(cfg.get("headers") or {}, variables), None, None, "none",
                        int(cfg.get("timeout") or REQ.get("timeout") or 30), 0,
                        bool(REQ.get("verify_ssl", True)), 0)
    # 令牌页被踢回登录页时也会渲染出脚本，里面的「令牌」其实无效，直接按登录态过期处理
    html = resp.text or ""
    if looks_like_login_page(html):
        auth_error(auth_scope_of(sub(url, variables)), sub(url, variables),
                   "获取接口令牌时被跳转到登录页")
    pattern = (cfg.get("regex") or "").strip() or r"_scm_token_\s*=\s*['\"]([^'\"]+)['\"]"
    matched = re.search(pattern, html)
    if not matched:
        raise RuntimeError("令牌页里没有匹配到令牌（正则：%s），请检查地址或正则" % pattern)
    token = matched.group(1) if matched.groups() else matched.group(0)
    log("已获取令牌（%d 字符）" % len(token))
    return token


# ------------------------------------------------------------------ 提取 --
def extract_rows(payload):
    path = (EXTRACT.get("path") or "").strip()
    node = payload if not path else dig(payload, path)
    if node is None:
        node = payload
    if isinstance(node, dict):
        arrays = [v for v in node.values() if isinstance(v, list)]
        if arrays:
            node = arrays[0]
        else:
            node = [node]
    if not isinstance(node, list):
        node = [node]

    expand = (EXTRACT.get("expand") or "").strip()
    if expand:
        # 一条记录里再展开一层数组：例如报名记录 items[].skuInfoList[] → 一行一个 SKU
        items = []
        for item in node:
            children = dig(item, expand) if isinstance(item, dict) else None
            if isinstance(children, list) and children:
                items.extend(child for child in children if isinstance(child, dict))
            else:
                items.append(item)
        node = items

    keys = EXTRACT.get("keys") or []
    do_flatten = EXTRACT.get("flatten", True)
    # 「字段映射」里用到的 JSON 键 → 数据库列：即使没在「提取字段」里列出来也自动取，
    # 并额外挂一个「列名」别名，处理代码可以直接用数据库列名，不用记两套名字。
    sources, aliases = [], {}
    for entry in (DB.get("mapping") or []):
        if not isinstance(entry, dict):
            continue
        source = str(entry.get("source") or "").strip()
        column = str(entry.get("column") or "").strip()
        if not source or source.startswith("="):
            continue
        if source not in sources:
            sources.append(source)
        if column:
            aliases[source] = column
    rows = []
    for item in node:
        if not isinstance(item, dict):
            rows.append({"value": normalize(item)})
            continue
        if keys:
            row = {}
            for entry in keys:
                source = entry.get("source") or ""
                target = entry.get("target") or source.split(".")[-1]
                row[target] = normalize(dig(item, source))
        else:
            base = flatten(item) if do_flatten else item
            row = {k: normalize(v) for k, v in base.items()}
        for source in sources:
            # 映射源字段一律按「接口里的 JSON 键」取值：即使这个键名刚好被「提取字段」
            # 改名占用（例如 itemId→barcode），也读接口里真正的 barcode，避免张冠李戴
            raw_value = dig(item, source)
            if raw_value is not None:
                row[source] = normalize(raw_value)
            elif source not in row:
                row[source] = None
        for source, column in aliases.items():
            # 列名别名以「字段映射」为准：映射写 itemId→itemcode，itemcode 就是 itemId 的值，
            # 不会被「提取字段」里同名的改名规则顶掉
            if column:
                row[column] = row.get(source)
        rows.append(row)
    return rows


def payload_keys(payload):
    """接口返回里「一行数据」的 JSON 键（供「字段映射」下拉直接选）。"""
    path = (EXTRACT.get("path") or "").strip()
    node = payload if not path else dig(payload, path)
    if isinstance(node, dict):
        arrays = [v for v in node.values() if isinstance(v, list)]
        node = arrays[0] if arrays else [node]
    if isinstance(node, list):
        node = next((item for item in node if isinstance(item, dict)), None)
    if not isinstance(node, dict):
        return []
    base = flatten(node) if EXTRACT.get("flatten", True) else node
    return [str(key) for key in base.keys()]


def wdk_cookie_state():
    """门户登录态三个关键 Cookie 是否随请求带上（只看有无，不打印值）。"""
    return {name: bool(str(COOKIES.get(name) or "").strip())
            for name in ("WDK_SECRET", "WDK_UA", "WDKSESSID")}


# ------------------------------------------------------------------ 登录态 --
AUTH_MARKER = "##SP_AUTH##"
AUTH_SCOPE_COOKIE = "cookie"   # 站点 Cookie（电商平台A用 SCMSESSID 那套会话）
AUTH_SCOPE_WD = "wd"           # 门户网关（hemaos 下发 WDK_SECRET / WDK_UA / WDKSESSID）

# 域名 → (登录态归属, 该去哪个后台重新登录)
SITE_HINTS = (
    ("hemao", AUTH_SCOPE_WD, "门户网关（hemaos.com）"),
    ("qianchuan", AUTH_SCOPE_COOKIE, "广告平台B后台（qianchuan.jinritemai.com）"),
    ("oceanengine", AUTH_SCOPE_COOKIE, "巨量引擎后台（business.oceanengine.com）"),
    ("jinritemai", AUTH_SCOPE_COOKIE, "内容平台C电商后台（jinritemai.com）"),
    ("cbbs", AUTH_SCOPE_COOKIE, "猫超供应链后台（web.txcs.tmall.com）"),
    ("ascp-dc", AUTH_SCOPE_COOKIE, "猫超供应链后台（web.txcs.tmall.com）"),
    ("txcs", AUTH_SCOPE_COOKIE, "猫超商家后台（web.txcs.tmall.com）"),
)

# 只放「一定只出现在登录页」的强特征。曾经试过 passport. / 请登录 /
# window._user_id_ 为空 这些，结果正常业务页（如「商品分析」）里也带，
# 会把有效 Cookie 误判成过期、触发没必要的重新登录 —— 不要再用。
LOGIN_PAGE_MARKS = (
    "<title>登录</title>", "basic_login", "login.tmall.com", "login.taobao.com",
    "login.oceanengine.com", "账号登录",
)


def auth_scope_of(url):
    """按域名判断这条接口用的是哪一套登录态。"""
    return auth_site_of(url)[0]


def auth_site_of(url):
    """返回 (scope, host, 站点名)：登录态是哪一套、哪个域名、该去哪个后台重新登录。

    猫超有两套互不相通的会话：供应链 / ASCP（web.txcs、*.cbbs.tmall.com、ascp-dc）
    认 SCMSESSID；门户网关（*.hemaos.com）认 WDK_SECRET / WDK_UA / WDKSESSID。
    千川（qianchuan.jinritemai.com）又是另一套，文案不能照抄猫超的。
    """
    host = (urllib.parse.urlsplit(url or "").netloc or "").lower()
    for key, scope, site in SITE_HINTS:
        if key in host:
            return scope, host, site
    return AUTH_SCOPE_COOKIE, host, host or "该站点"


def looks_like_login_page(text):
    """返回体是不是「登录页 HTML」。

    阿里系被踢下线不一定给 302/401：ASCP、商家中台会直接返回 200 + 登录页，
    只看状态码会误判成成功，最后报一句「接口返回不是 JSON，请确认地址与参数」，
    把人往参数配置上带。
    """
    if not text:
        return False
    head = text.lstrip()[:30000]
    # 正常 JSON 响应里也可能出现「请登录」等字样，只有 HTML 才按登录页处理
    if not head.startswith("<"):
        return False
    lowered = head.lower()
    return any(mark.lower() in lowered for mark in LOGIN_PAGE_MARKS)


def auth_error(scope, url, detail=""):
    """抛登录态错误，并打印结构化标记，供平台自动重新登录 + 重试。

    标记只带账号 / 平台标识和地址，不含任何 Cookie 值。
    """
    acc = ACCOUNT if isinstance(ACCOUNT, dict) else {}
    account_name = str(acc.get("name") or "")
    scope, where, site = auth_site_of(url)
    if scope == AUTH_SCOPE_WD:
        reason = ("门户登录态（WDK_SECRET / WDK_UA / WDKSESSID）已过期：%s 用的是 hemaos 网关会话，"
                  "需要人工重新登录 txcs.portal.tmall.com 后更新这三个 Cookie（平台不自动重登）" % where)
    else:
        reason = ("账号 Cookie 已过期：%s 已把请求重定向到登录页。该接口属于%s，"
                  "需要重新登录该站点后更新 Cookie。平台会自动发起「%s」的重新登录，"
                  "成功后自动重试本管道；也可以手动重新登录后直接重跑"
                  % (where, site, account_name or "该账号"))
    print(AUTH_MARKER + json.dumps({
        "scope": scope,
        "url": url or "",
        "host": where,
        # 账号可能来自「Cookie 存储表引用」（cookie_store|平台|店铺|子店铺），那种载荷 id=0、
        # name 是拼出来的标签，后端要靠下面三段反查真正的平台账号
        "account_id": acc.get("id") or None,
        "account": account_name,
        "platform_name": acc.get("platform_name") or acc.get("platform") or "",
        "shop_name": acc.get("ptzh_shop_name") or "",
        "sub_shop_name": acc.get("sub_shop_name") or "",
        "detail": str(detail or "")[:300],
    }, ensure_ascii=False), flush=True)
    raise RuntimeError(reason)


def business_error(payload):
    """识别常见业务错误码，给出可操作的提示。"""
    if not isinstance(payload, dict):
        return None
    for key in ("code", "errcode", "errno", "statusCode", "ret", "status"):
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if value in (0, 200, 1000):
            continue
        message = (payload.get("message") or payload.get("msg") or payload.get("errmsg")
                   or payload.get("error") or "")
        return ("接口返回业务错误码 %s：%s（若为登录/未授权错误，请到「平台账号」重新登录该账号后再运行）"
                % (value, str(message)[:160]))
    if isinstance(payload.get("success"), bool) and payload["success"] is False:
        code = str(payload.get("errorCode") or "").strip()
        message = str(payload.get("errorMessage") or payload.get("message") or "").strip()
        hint = ""
        if "supplierNo" in message or "供应商编码不能为空" in message:
            hint = "（供应商编码为空：检查参数 supplierNo 用的变量在该账号下是否有值，如 {{supplier_no}}）"
        elif code == "500" and not message:
            state = wdk_cookie_state()
            if all(state.values()):
                hint = ("（HTTP 200 但业务返回 500 且无说明：Cookie 已被网关接受——不带 Cookie 会直接 401。"
                        "常见原因：① WDK_SECRET / WDK_UA / WDKSESSID 不是同一次登录（常见于只更新了前两个，"
                        "WDKSESSID 还是旧的）；② 活动/计划已结束或该供应商无权访问；"
                        "③ 接口新增了浏览器端参数。可先在浏览器里用同一份 Cookie 复现，再对照 Network 里的参数/请求头）")
            else:
                missing = "、".join(name for name, ok in state.items() if not ok) or "WDK_SECRET / WDK_UA / WDKSESSID"
                hint = ("（门户登录态缺失 %s：请重新登录 txcs.portal.tmall.com，"
                        "把 WDK_SECRET / WDK_UA / WDKSESSID 更新到账号后再跑）" % missing)
        return "接口返回 success=false%s：%s%s" % (
            "（errorCode=%s）" % code if code else "", message[:160], hint)
    return None


def business_error_fatal(payload):
    """明确表示整次请求失败的业务错误：即使还解析出了「行」，也要让任务失败。

    典型场景：网关返回 200 + {"success": false, "errorCode": 500}，
    此时解析出来的那一条只是错误对象，写进库就是脏数据，看板也不该显示正常。
    """
    if not isinstance(payload, dict):
        return None
    if payload.get("success") is False:
        return business_error(payload) or "接口返回 success=false：%s" % (
            str(payload.get("errorMessage") or payload.get("message") or payload.get("msg") or "")[:160])
    for key in ("statusCode", "errorCode", "error_code", "httpStatus", "http_status"):
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, str) and value.strip().isdigit():
            value = int(value.strip())
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if int(value) >= 400:
            return business_error(payload) or "接口返回错误码 %s：%s" % (
                value, str(payload.get("message") or payload.get("msg") or "")[:160])
    return None


# ------------------------------------------------------------------ 处理节点 --
def run_process(rows, page_no, label, payload=None):
    code = (PROCESS.get("code") or "").strip()
    if not code:
        return rows
    # 固定列顺序：与二维表 / 入库保持一致（字段映射列 + 自定义列 + 行里已有字段）。
    # 处理代码里可通过固定变量 columns 读取；二维列表输出按它做位置映射。
    # payload：本次接口返回的原始 JSON，供处理代码读取列元数据（按列名定位，列增删不串位）。
    out_columns = ordered_columns(rows, DB.get("mapping") or [])
    namespace = {
        "rows": rows,
        "columns": out_columns,
        "page": page_no,
        "payload": payload if isinstance(payload, dict) else {},
        "log": log,
        "json": json,
        "re": re,
        "dig": dig,
        "ctx": {
            "接口": REQ.get("url") or "",
            "页": page_no,
            "条数": len(rows),
            "账号": ACCOUNT.get("name") or "",
        },
    }
    try:
        import pandas as pd
        namespace["pd"] = pd
        namespace["df"] = pd.DataFrame(rows) if rows else pd.DataFrame()
    except Exception:
        log("  提示：本节点未安装 pandas（平台默认内置，请检查执行环境的 Python 解释器），处理代码中暂不能使用 pd / df")
    exec(compile(code, "<pipeline_process>", "exec"), namespace)
    result_rows = namespace.get("rows")
    if result_rows is None or result_rows is rows:
        # rows 未被重新赋值时，允许用固定变量 result 作为输出
        alt = namespace.get("result")
        if isinstance(alt, list):
            result_rows = alt
    if result_rows is None:
        result_rows = rows
    try:
        import pandas as pd
        if isinstance(result_rows, pd.DataFrame):
            result_rows = json.loads(result_rows.to_json(orient="records", force_ascii=False, date_format="iso"))
    except Exception:
        pass
    if not isinstance(result_rows, list):
        raise RuntimeError("处理代码必须把结果写回 rows / result（列表或二维列表）或 pandas DataFrame")
    # 支持二维列表输出：df.values.tolist() 得到的结果按固定列顺序映射成入库行
    if result_rows and isinstance(result_rows[0], (list, tuple)):
        result_rows = [dict(zip(out_columns, list(item))) for item in result_rows]
    clean = []
    for item in result_rows:
        if isinstance(item, dict):
            clean.append({k: normalize(v) for k, v in item.items()})
        else:
            clean.append({"value": normalize(item)})
    log("  Python 处理完成（%s）：%d 条 → %d 条" % (label, len(rows), len(clean)))
    return clean


# ------------------------------------------------------------------ 入库 --
def build_mapping(rows):
    mapping = [m for m in (DB.get("mapping") or []) if m.get("source") and m.get("column")]
    # 自定义列（db.columns）也要写进 INSERT：值已由 apply_literal_rows 写入每一行，
    # 这里把「列名 → 列名」追加进映射（放在映射之后，与二维表列顺序一致）。
    seen = {m.get("column") for m in mapping}
    for col in (DB.get("columns") or []):
        if not isinstance(col, dict):
            continue
        name = str(col.get("name") or col.get("column") or "").strip()
        if name and name not in seen:
            mapping.append({"source": name, "column": name})
            seen.add(name)
    if mapping:
        return mapping
    keys = []
    for row in rows:
        for key in row.keys():
            if key not in keys:
                keys.append(key)
    return [{"source": k, "column": k} for k in keys]


def row_values(row, mapping):
    """按字段映射取一行要写入的值。

    提取阶段会给每条映射挂一个「列名」别名（row[column] = row[source]），
    处理代码改过列名后以列名为准；没有别名时退回按源字段取，兼容老数据。
    """
    values = {}
    for entry in mapping:
        column = entry["column"]
        values[column] = row.get(column) if column in row else row.get(entry["source"])
    return values


def build_insert(mapping, table):
    columns = [m["column"] for m in mapping]
    placeholders = ", ".join(":%s" % column for column in columns)
    return "INSERT INTO %s (%s) VALUES (%s)" % (table, ", ".join(columns), placeholders)


class DbWriter(object):
    def __init__(self):
        self.enabled = bool(DB.get("enabled"))
        self.dry_run = bool(DB.get("dry_run"))
        self.engine = None
        self.text = None
        self.statement = ""
        self.mapping = []
        self.inserted = 0
        self.failed = 0
        self.deleted = 0
        self.errors = []
        self.batch_size = int(DB.get("batch_size") or 500)
        # 入库前按「子店铺名称 + 业务日期」等键删除已有数据，避免重复
        self.delete_before = _truthy(DB.get("delete_before"))

    def delete_keys(self):
        keys = [str(k).strip() for k in (DB.get("delete_keys") or []) if str(k).strip()]
        return keys or ["sub_shop_name", "statistical_date"]

    def resolve_keys(self, available):
        """把判断列换算成本次真正写入的列：没有 sub_shop_name 的表就用 shop_name。"""
        solved = []
        for key in self.delete_keys():
            if key in available:
                solved.append(key)
            elif key == "sub_shop_name" and "shop_name" in available:
                solved.append("shop_name")
        return solved

    def delete_existing(self, rows):
        """入库前按判断列（默认 子店铺名称 + 业务日期）删除库里已有数据，避免重复。

        只删旧数据，不动本次抓到的行 —— 同一店铺同一天可能有很多行（如商品列表），
        按这个键去重会把数据删没。
        """
        table = (DB.get("table") or "").strip()
        if not table or not rows:
            return rows
        mapping = self.mapping or build_mapping(rows)
        params = [row_values(row, mapping) for row in rows]
        keys = self.resolve_keys(set(params[0].keys()) if params else set())
        if not keys:
            log("  未启用「入库前删除」：判断列 %s 都不在写入列里" % "+".join(self.delete_keys()))
            return rows

        deleted, done = 0, set()
        with self.engine.begin() as conn:
            for item in params:
                values = tuple(item.get(k) for k in keys)
                if any(v in (None, "") for v in values) or values in done:
                    continue
                done.add(values)
                where = " AND ".join("%s = :k%d" % (k, pos) for pos, k in enumerate(keys))
                bind = {"k%d" % pos: values[pos] for pos in range(len(keys))}
                deleted += conn.execute(
                    self.text("DELETE FROM %s WHERE %s" % (table, where)), bind).rowcount
        if deleted:
            log("  入库前按 %s 删除已有 %d 行（%d 组条件）"
                % ("+".join(keys), deleted, len(done)))
        self.deleted += deleted
        return rows

    def open(self, rows):
        if not self.enabled or self.dry_run:
            if self.enabled:
                log("【试运行】不执行写库，仅输出结果")
            return
        dsn = DB.get("dsn") or ""
        if not dsn:
            raise RuntimeError("未配置目标数据源")
        try:
            from sqlalchemy import create_engine, text
        except Exception as exc:
            raise RuntimeError("本节点缺少 SQLAlchemy，无法写库：%s" % exc)
        self.engine = create_engine(dsn, pool_pre_ping=True)
        self.text = text
        self.mapping = build_mapping(rows)
        sql_template = (DB.get("sql") or "").strip()
        if sql_template:
            self.statement = sql_template
            log("使用自定义 SQL：%s" % sql_template.replace("\n", " ")[:200])
        else:
            self.statement = build_insert(self.mapping, DB.get("table") or "")
            log("自动生成 SQL：%s" % self.statement)
        log("字段映射：%s" % ", ".join("%s→%s" % (m["source"], m["column"]) for m in self.mapping))
        if DB.get("truncate_before"):
            # 多账号运行时是一个账号一个任务：清表只在第一个账号那次做，
            # 否则后跑的账号会把前面账号已经写入的数据清掉。
            index = int(CFG.get("_account_index") or 0)
            if index > 0:
                log("多账号运行（第 %d 个账号）：跳过清空表（只在第一个账号时清一次）" % (index + 1))
            else:
                with self.engine.begin() as conn:
                    conn.execute(text("DELETE FROM %s" % (DB.get("table") or "")))
                log("已清空目标表 %s" % (DB.get("table") or ""))

    def write(self, rows, label):
        if not self.enabled or self.dry_run or not rows:
            return 0
        if self.delete_before:
            rows = self.delete_existing(rows)
        if not self.mapping:
            self.mapping = build_mapping(rows)
        batches = []
        for index in range(0, len(rows), self.batch_size):
            batch = rows[index:index + self.batch_size]
            params = [row_values(row, self.mapping) for row in batch]
            batches.append(params)
        for batch in batches:
            try:
                with self.engine.begin() as conn:
                    conn.execute(self.text(self.statement), batch)
                self.inserted += len(batch)
            except Exception as exc:
                log("  批量写入失败（%s），改为逐行写入以定位问题：%s" % (label, str(exc)[:200]))
                for params in batch:
                    try:
                        with self.engine.begin() as conn:
                            conn.execute(self.text(self.statement), params)
                        self.inserted += 1
                    except Exception as row_exc:
                        self.failed += 1
                        if len(self.errors) < 10:
                            self.errors.append(str(row_exc)[:300])
        log("  %s 写库完成：成功 %d 行，失败 %d 行" % (label, self.inserted, self.failed))
        return len(rows)

    def close(self):
        if self.engine is not None:
            self.engine.dispose()


# ------------------------------------------------------------------ 钉钉在线表 --
def col_letter(n):
    """列号转字母：1->A, 26->Z, 27->AA ..."""
    n = int(n or 0)
    if n <= 0:
        return "A"
    s = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


class DingTalkClient(object):
    """钉钉开放平台客户端（凭据取自账号体系，不依赖全局集成凭据）。"""
    BASE = "https://api.dingtalk.com"

    def __init__(self, app_key="", app_secret="", operator_id=""):
        self.app_key = app_key or ""
        self.app_secret = app_secret or ""
        self.operator_id = operator_id or ""
        self._token = ""
        self._token_at = 0.0

    def _request(self, method, path, params=None, body=None, timeout=30, headers=None):
        import urllib.error
        url = path if str(path).startswith("http") else self.BASE + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v is not None})
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            hdrs["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(url, data=data, method=method.upper())
        for k, v in hdrs.items():
            req.add_header(k, str(v))
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError("钉钉接口 %s 返回 HTTP %s：%s" % (path, exc.code, detail[:300]))
        try:
            return json.loads(text)
        except Exception:
            return {"_raw": text}

    def access_token(self, refresh=False):
        if self._token and not refresh and time.time() - self._token_at < 6000:
            return self._token
        body = self._request("POST", "/v1.0/oauth2/accessToken",
                             body={"appKey": self.app_key, "appSecret": self.app_secret})
        value = (body or {}).get("accessToken") if isinstance(body, dict) else None
        if not value:
            raise RuntimeError("钉钉取 accessToken 失败：%s" % json.dumps(body, ensure_ascii=False)[:200])
        self._token = str(value)
        self._token_at = time.time()
        return self._token

    def request(self, method, path, params=None, body=None, timeout=30):
        token = self.access_token()
        return self._request(method, path, params=params, body=body, timeout=timeout,
                            headers={"x-acs-dingtalk-access-token": token, "authorization": "Bearer %s" % token})

    def sheet_read(self, workbook_id, sheet_id, range_address):
        # 读写单元格区域时 operatorId 是必填项（缺失会返回 400 MissingoperatorId）
        params = {"select": "values"}
        if self.operator_id:
            params["operatorId"] = self.operator_id
        return self.request("GET", "/v1.0/doc/workbooks/%s/sheets/%s/ranges/%s"
                            % (workbook_id, sheet_id, range_address), params=params)

    def sheet_write(self, workbook_id, sheet_id, range_address, values):
        params = {"operatorId": self.operator_id} if self.operator_id else None
        return self.request("PUT", "/v1.0/doc/workbooks/%s/sheets/%s/ranges/%s"
                            % (workbook_id, sheet_id, range_address),
                            params=params, body={"values": values})


class DingTalkWriter(object):
    """把取数结果写入钉钉在线表格：支持覆盖 / 追加两种模式。"""
    def __init__(self):
        self.enabled = bool(ONLINE.get("enabled"))
        self.dry_run = bool((DB.get("dry_run") or False))
        self.account = DT_ACCOUNT
        self.workbook_id = (ONLINE.get("workbook_id") or "").strip()
        self.sheet_id = (ONLINE.get("sheet_id") or "").strip()
        self.write_mode = (ONLINE.get("write_mode") or "overwrite").lower()
        self.header = bool(ONLINE.get("header", True))
        self.start_row = int(ONLINE.get("start_row") or 1)
        self.columns = []
        self.rows = []
        self.inserted = 0
        self.failed = 0
        self.errors = []

    def open(self, rows):
        if not self.enabled:
            return
        self.columns = ordered_columns(rows, DB.get("mapping") or [])
        self.rows = rows

    def write(self, rows, label):
        if not self.enabled or not rows:
            return 0
        self.rows = rows
        return len(rows)

    def _to_block(self, with_header):
        block = []
        if with_header:
            block.append([str(c) for c in self.columns])
        for row in self.rows:
            line = []
            for col in self.columns:
                val = normalize(row.get(col))
                line.append("" if val is None else val)
            block.append(line)
        return block

    def close(self):
        if not self.enabled:
            return
        if not self.columns:
            self.columns = ordered_columns(self.rows, DB.get("mapping") or [])
        if not self.columns:
            log("在线表：没有可用于写入的列（请配置字段映射 / 自定义列）")
            return
        if not self.rows:
            log("在线表：没有可写入的数据行")
            return
        app_key = self.account.get("app_key") or self.account.get("appKey") or ""
        app_secret = self.account.get("app_secret") or self.account.get("appSecret") or ""
        operator_id = self.account.get("operator_id") or self.account.get("operatorId") or ""
        if not app_key or not app_secret:
            raise RuntimeError("在线表凭证「%s」缺少 app_key / app_secret（请在账号扩展字段里配置）"
                               % self.account.get("name"))
        if not self.workbook_id or not self.sheet_id:
            raise RuntimeError("在线表：请配置 workbookId 与 sheetId")
        if self.dry_run:
            log("【试运行】在线表不实际写入，将写入 %d 行 × %d 列 到 %s / %s（%s）"
                % (len(self.rows), len(self.columns), self.workbook_id, self.sheet_id, self.write_mode))
            self.inserted = len(self.rows)
            return
        client = DingTalkClient(app_key, app_secret, operator_id)
        try:
            if self.write_mode == "append":
                self._append(client)
            else:
                self._overwrite(client)
        except Exception as exc:
            self.failed = len(self.rows)
            self.errors.append(str(exc)[:300])
            log("在线表写入失败：%s" % str(exc)[:300])
        log("在线表写入完成：成功 %d 行，失败 %d 行（模式 %s）" % (self.inserted, self.failed, self.write_mode))

    def _read_used_rows(self, client):
        """读取当前已用行数（读 A{start} 单元格，按返回 values 行数估算）。"""
        try:
            resp = client.sheet_read(self.workbook_id, self.sheet_id, "A%d" % int(self.start_row or 1))
            vals = (resp or {}).get("values") if isinstance(resp, dict) else None
            if isinstance(vals, list) and vals:
                return len(vals)
        except Exception as exc:
            log("在线表读取已用范围失败（按空表处理）：%s" % str(exc)[:150])
        return 0

    def _overwrite(self, client):
        block = self._to_block(self.header)
        last = col_letter(len(self.columns))
        start = int(self.start_row or 1)
        end = start + len(block) - 1
        range_addr = "A%d:%s%d" % (start, last, max(end, start))
        client.sheet_write(self.workbook_id, self.sheet_id, range_addr, block)
        self.inserted = len(self.rows)
        # 清空残留：原表比新数据长时，把多出来的行清空
        used = self._read_used_rows(client)
        if used > len(block):
            pad = [["" for _ in self.columns] for _ in range(used - len(block))]
            ps = start + len(block)
            prange = "A%d:%s%d" % (ps, last, ps + len(pad) - 1)
            try:
                client.sheet_write(self.workbook_id, self.sheet_id, prange, pad)
            except Exception as exc:
                log("在线表清理残留行失败（可忽略）：%s" % str(exc)[:150])

    def _append(self, client):
        used = self._read_used_rows(client)
        if used == 0 and self.header and int(self.start_row or 1) == 1:
            block = self._to_block(True)
            last = col_letter(len(self.columns))
            range_addr = "A1:%s%d" % (last, len(block))
            client.sheet_write(self.workbook_id, self.sheet_id, range_addr, block)
            self.inserted = len(self.rows)
            return
        # 已有数据：从下一行追加（不再写表头）
        block = self._to_block(False)
        next_row = used + 1
        last = col_letter(len(self.columns))
        range_addr = "A%d:%s%d" % (next_row, last, next_row + len(block) - 1)
        client.sheet_write(self.workbook_id, self.sheet_id, range_addr, block)
        self.inserted = len(self.rows)


# ------------------------------------------------------------------ 主流程 --
def main():
    name = CFG.get("name") or "取数管道"
    method = (REQ.get("method") or "GET").upper()
    url = (REQ.get("url") or "").strip()
    if SOURCE_TYPE == "yingdao":
        log("数据来源：影刀流程（任务 %s）" % (SOURCE.get("schedule_uuid") or "未配置"))
        if PAGING.get("mode") and PAGING.get("mode") != "none":
            log("提示：影刀来源一次返回全部数据，已忽略分页设置")
    elif not url:
        raise RuntimeError("未配置接口地址")
    if ACCOUNT:
        cookies = ACCOUNT.get("cookies") or []
        log("使用平台账号：%s（店铺 %s，Cookie %d 个，登录态 %s）"
            % (ACCOUNT.get("name"), ACCOUNT.get("shop_name") or "-", len(cookies), ACCOUNT.get("login_status")))
        if not cookies:
            raise RuntimeError("账号「%s」还没有 Cookie，请先在「平台账号」中执行登录" % ACCOUNT.get("name"))
    load_cookies()
    if ACCOUNT:
        state = wdk_cookie_state()
        if any(state.values()):
            # 只打印有没有、不打印值：用来判断「Cookie 到底有没有更新/带上」
            log("门户登录态：%s（%s 共 %d 个 Cookie，域名无关全部随请求发送）"
                % (" / ".join("%s %s" % (key, "✓" if ok else "缺失") for key, ok in state.items()),
                   ACCOUNT.get("name") or "-", len(ACCOUNT.get("cookies") or [])))
            if not all(state.values()):
                log("提示：%s 缺失，网关类接口会返回 success=false/500，请在门户重新登录后更新这三个 Cookie"
                    % "、".join(key for key, ok in state.items() if not ok))

    log("管道：%s" % name)
    if BACKFILL_DATE:
        log("补录模式：业务日期按 %s 计算（接口日期参数与入库日期都用这一天）" % BACKFILL_DATE)
    log("接口：%s %s" % (method, url))
    timeout = int(REQ.get("timeout") or 30)
    retry = int(REQ.get("retry") or 0)
    retry_delay = float(REQ.get("retry_delay") or 2)
    verify_ssl = bool(REQ.get("verify_ssl", True))
    headers = dict(REQ.get("headers") or {})
    fill_cookie_headers(headers)

    mode = (PAGING.get("mode") or "none").lower()
    if SOURCE_TYPE == "yingdao":
        mode = "none"  # 影刀流程一次返回全部数据，不翻页
    page_param = PAGING.get("param") or "page"
    size_param = PAGING.get("page_size_param") or ""
    page_size = int(PAGING.get("page_size") or 0)
    # max_pages 现在是「安全上限」而不是抓取终点：默认追到接口返回空页为止，
    # 避免按天/按页取数时被固定页数截断（以前 40 页 × 100 条 = 4000 条就悄悄停了）
    max_pages = max(0, int(PAGING.get("max_pages") or 0))
    safety_pages = max(2000, max_pages)
    max_rows = int(PAGING.get("max_rows") or 0)
    delay = float(PAGING.get("delay") or 0)
    cursor_path = PAGING.get("cursor_path") or ""
    cursor_param = PAGING.get("cursor_param") or "cursor"
    total_path = PAGING.get("stop_when_total") or ""
    stop_empty = PAGING.get("stop_when_empty", True)

    page = int(PAGING.get("start") or 1)
    offset = int(PAGING.get("start_offset") or 0)
    cursor = ""

    # 完整性校验：接口声明的总数（按天抓取时按天累加）、是否被安全上限截断
    expected_total = 0
    day_totals: dict[int, int] = {}
    truncated = False
    last_page_sig = None

    # 按日期区间抓取：每天一次（当天条数 ≥ 每页条数时自动继续翻页）
    day_list = []
    day_index = 0
    day_page = 1
    if mode == "date":
        day_list = build_days(PAGING.get("date_start") or "", PAGING.get("date_end") or "",
                              flow_variables())
        log("按天抓取：%s ~ %s（共 %d 天）"
            % (day_list[0].strftime("%Y-%m-%d"), day_list[-1].strftime("%Y-%m-%d"), len(day_list)))
    token_value = fetch_token() if REQ.get("token") else ""

    writer = DbWriter()
    online_writer = DingTalkWriter()
    all_rows = []
    page_stats = []
    artifacts = []
    sample_raw = ""
    sample_json = None
    requested = 0
    extracted_total = 0
    first = True
    process_mode = (PROCESS.get("timing") or "all").lower() if PROCESS.get("enabled") else "none"
    db_mode = (DB.get("mode") or "all").lower()
    source_columns = []
    json_keys = []

    while True:
        # 参数 / 请求头 / 地址里既能用分页变量，也能用账号变量：
        # 例如 {{sub_account_code}}（子账号的仓库编码，常用来区分供应商号 / 店铺号）
        ctx = dict(flow_variables())
        ctx.update({"page": page, "offset": offset, "cursor": cursor, "page_size": page_size})
        if mode == "date":
            ctx.update(day_variables(day_list[day_index], day_index))
            ctx["day_total"] = len(day_list)
            # 区间首末（{{start_date}} / {{end_date}}）与总天数，配置里可用于报表备注等
            ctx["start_date"] = day_list[0].strftime("%Y-%m-%d")
            ctx["end_date"] = day_list[-1].strftime("%Y-%m-%d")
            ctx["range_days"] = str(len(day_list))
            ctx["page"] = day_page
        if token_value:
            ctx["token"] = token_value
        RUN_CTX.clear()
        RUN_CTX.update(ctx)
        if mode == "page" and not size_param:
            ctx["size"] = page_size
        request_params = sub(REQ.get("params") or {}, ctx)
        request_headers = sub(headers, ctx)
        body = sub(REQ.get("body"), ctx) if REQ.get("body") not in (None, "") else None

        requested += 1
        log("")
        log("======== 第 %d 次请求 ========" % requested)
        if SOURCE_TYPE == "yingdao":
            resp = yingdao_fetch()
        elif SOURCE_TYPE == "browser":
            # 浏览器里跑同一条请求：地址、参数、请求体、分页都沿用手填的配置，
            # 只是签名/风控参数交给站点页面自己补
            log("参数：%s" % json.dumps(request_params, ensure_ascii=False))
            browser_url = sub(url, ctx)
            if request_params:
                query = urllib.parse.urlencode(request_params, doseq=True)
                browser_url = browser_url + ("&" if "?" in browser_url else "?") + query
            browser_body = ""
            body_type = (REQ.get("body_type") or "none").lower()
            if body not in (None, "", {}) and body_type != "none":
                if body_type == "json":
                    browser_body = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
                    request_headers.setdefault("Content-Type", "application/json; charset=utf-8")
                elif body_type == "form":
                    browser_body = urllib.parse.urlencode(form_body(body), doseq=True)
                    request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
                else:
                    browser_body = str(body)
            resp = BROWSER_FETCHER.fetch(method, browser_url, request_headers, browser_body, timeout)
            log("浏览器返回 HTTP %s，耗时 %.2fs" % (resp.status, resp.elapsed))
        else:
            log("参数：%s" % json.dumps(request_params, ensure_ascii=False))
            resp = http_request(
                method, sub(url, ctx), request_headers, request_params, body,
                (REQ.get("body_type") or "none").lower(), timeout, retry, verify_ssl, retry_delay,
            )
            log("HTTP %s，耗时 %.2fs" % (resp.status, resp.elapsed))
        log_json("接口返回 JSON（第 %d 次请求）" % requested, resp.text, LOG_JSON_CHARS)

        if requested == 1:
            sample_raw = (resp.text or "")[:30000]
            sample_json = resp.json

        if SAVE_RAW and requested <= MAX_ARTIFACT_PAGES:
            try:
                path = artifact("第%d次请求响应.json" % requested)
                with open(path, "w", encoding="utf-8") as handle:
                    handle.write(resp.text[:MAX_ARTIFACT_BYTES])
                artifacts.append(os.path.basename(path))
            except Exception:
                pass

        target_url = resp.url or sub(url, ctx)
        if resp.status in (401, 403) or looks_like_login_page(resp.text):
            # 401/403 是明确的鉴权拒绝；200 + 登录页 HTML 是阿里系的「软跳转」，同样是登录态过期。
            # 两套登录态各自独立：这里按域名判定是账号 Cookie 还是门户 WDK，交给平台分别处理。
            auth_error(auth_scope_of(target_url), target_url,
                       ("HTTP %s" % resp.status) if resp.status in (401, 403) else "返回登录页 HTML")
        if resp.status >= 400:
            raise RuntimeError("接口返回 HTTP %s：%s" % (resp.status, (resp.text or "")[:300]))
        payload = resp.json
        if payload is None:
            raise RuntimeError("接口返回不是 JSON，请确认地址与参数（返回片段：%s）" % (resp.text or "")[:200])

        # 防呆：接口不认分页参数时会一直返回同一页，不能无限重复入库
        signature = "%s|%s" % (len(resp.text or ""), hash((resp.text or "")[:4000]))
        if mode in ("page", "offset") and last_page_sig == signature:
            truncated = True
            log("警告：接口返回与上一页完全相同，停止翻页（分页参数可能不生效，请检查页码参数名）")
            break
        last_page_sig = signature

        page_rows = extract_rows(payload)
        error = business_error(payload)
        # success=false / 5xx 属于整次请求失败：解析出来的「行」只是错误对象，不能当正常数据入库
        fatal = business_error_fatal(payload)
        if fatal:
            raise RuntimeError(fatal)
        if error and not page_rows:
            raise RuntimeError(error)
        if error:
            log("警告：%s" % error)
            log("说明：本次 HTTP 状态 %s。200 表示请求已送达接口（业务层拒绝），"
                "401/403 才是登录态或权限被拒绝；可对照浏览器里同一条请求的参数与请求头排查"
                % resp.status)
        log("提取到 %d 条数据" % len(page_rows))
        extracted_total += len(page_rows)
        if first and page_rows:
            source_columns = list(page_rows[0].keys())
            log("源字段（用于字段映射）：%s" % ", ".join(source_columns))
            try:
                json_keys = payload_keys(payload)
            except Exception:
                json_keys = []
            if json_keys:
                log("接口 JSON 键（字段映射的源字段从这里选）：%s" % ", ".join(json_keys[:40]))
            first = False

        if process_mode == "page":
            page_rows = run_process(page_rows, page, "第 %d 页" % page, payload)
        page_rows = apply_literal_rows(page_rows)
        warn_mapping_sources(page_rows)
        if DB.get("enabled") and db_mode == "page":
            if writer.engine is None:
                writer.open(page_rows)
            writer.write(page_rows, "第 %d 页" % page)

        all_rows.extend(page_rows)
        collected = len(all_rows)
        page_stats.append({
            "第几次请求": requested,
            "页码": page,
            "请求参数": request_params,
            "返回条数": len(page_rows),
            "累计": collected,
            "耗时秒": round(resp.elapsed, 2),
        })

        if mode == "date":
            sp_sdk.progress(min(99, int((day_index + 1) / max(1, len(day_list)) * 100)))
        elif expected_total:
            sp_sdk.progress(min(99, int(collected / expected_total * 100)))
        else:
            sp_sdk.progress(min(95, 10 + requested * 2))

        # 接口声明的总数只用来「校验是否抓全」，不再作为提前停止的依据
        if total_path:
            try:
                api_total = int(dig(payload, total_path) or 0)
            except (TypeError, ValueError):
                api_total = 0
            if api_total > 0:
                if mode == "date":
                    day_totals[day_index] = max(day_totals.get(day_index, 0), api_total)
                else:
                    expected_total = max(expected_total, api_total)

        if mode == "date":
            # 是否还有下一页，只看接口这一页有没有返回数据（返回空页 = 当天翻完）
            raw_items = payload_item_count(payload)
            if raw_items:
                day_page += 1
                log("当天还有更多数据，继续取第 %d 页" % day_page)
                if requested >= safety_pages:
                    truncated = True
                    log("警告：已达单次运行的安全上限 %d 次请求，停止翻页（数据可能不完整）" % safety_pages)
                    break
            else:
                day_index += 1
                day_page = 1
                if day_index >= len(day_list):
                    log("日期区间已跑完，结束抓取")
                    break
                log("切换到下一天：%s" % day_list[day_index].strftime("%Y-%m-%d"))
            if delay:
                time.sleep(delay)
            continue

        if mode == "none":
            break
        if stop_empty and not page_rows:
            log("本页无数据，结束抓取")
            break
        if requested >= safety_pages:
            truncated = True
            log("警告：已达单次运行的安全上限 %d 次请求，停止翻页（数据可能不完整）" % safety_pages)
            break
        if max_rows and collected >= max_rows:
            truncated = True
            log("警告：已达到配置的最大条数 %d，停止抓取（数据可能不完整）" % max_rows)
            break
        if mode == "cursor":
            cursor = dig(payload, cursor_path)
            if not cursor:
                log("没有下一页游标，结束抓取")
                break
            ctx["cursor"] = cursor
        elif mode == "offset":
            offset += page_size or len(page_rows)
        else:
            page += 1
        if delay:
            time.sleep(delay)

    # 全部抓完后的统一处理与入库
    raw_snapshot = list(all_rows)  # 处理前的原始（提取后）数据，供配置向导「运行处理代码」使用
    if process_mode == "all":
        all_rows = run_process(all_rows, 0, "全部数据合并后", sample_json)
        if extracted_total and not all_rows:
            log("警告：处理代码把 %d 条都过滤掉了，检查代码里的过滤条件与字段名"
                "（如 row.get('itemcode') 取不到值时会整体 continue）" % extracted_total)
    if mode != "date":
        # 按天抓取时每页已经写过自定义列（业务日期/店铺），这里再按「最后一天」覆盖一遍就错了
        all_rows = apply_literal_rows(all_rows)
    warn_mapping_sources(all_rows)
    if DB.get("enabled") and db_mode == "all":
        writer.open(all_rows)
        writer.write(all_rows, "全部数据")

    # 在线表（钉钉）写入：与入库独立，可同时开启
    if ONLINE.get("enabled"):
        online_writer.open(all_rows)
        online_writer.write(all_rows, "全部数据")
        online_writer.close()

    # 输出二维表与附件：列顺序与「字段映射顺序 + 自定义列顺序」保持一致，
    # 保证二维表列与 INSERT 字段一一对应。
    columns = ordered_columns(all_rows, DB.get("mapping") or [])
    preview_rows = [[normalize(row.get(col)) for col in columns] for row in all_rows[:PREVIEW_ROWS]]

    if SAVE_RESULT and all_rows:
        try:
            path = artifact("取数结果.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(all_rows, handle, ensure_ascii=False, indent=2, default=str)
            artifacts.append(os.path.basename(path))
            csv_path = artifact("取数结果.csv")
            with open(csv_path, "w", encoding="utf-8-sig", newline="") as handle:
                writer_csv = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
                writer_csv.writeheader()
                for row in all_rows:
                    writer_csv.writerow({k: normalize(v) for k, v in row.items()})
            artifacts.append(os.path.basename(csv_path))
        except Exception as exc:
            log("保存结果文件失败：%s" % exc)

    writer.close()
    sp_sdk.progress(100)
    log("")
    log("======== 取数完成 ========")

    # 完整性校验：接口说有多少条，就必须抓到多少条
    if mode == "date" and day_totals:
        expected_total = sum(day_totals.values())
    complete = True
    if expected_total and extracted_total < expected_total:
        complete = False
        log("警告：接口总数 %d 条，实际只抓到 %d 条（差 %d 条），本次未抓全"
            % (expected_total, extracted_total, expected_total - extracted_total))
    if truncated:
        complete = False
    if complete and expected_total:
        log("完整性校验通过：接口总数 %d 条，实际抓取 %d 条" % (expected_total, extracted_total))
    log("请求 %d 次，抓取 %d 条，处理后 %d 条，入库成功 %d 行，失败 %d 行，入库前删除 %d 行，在线表写入 %d 行"
        % (requested, extracted_total, len(all_rows), writer.inserted, writer.failed,
           writer.deleted, online_writer.inserted))

    sp_sdk.result(
        管道=name,
        接口=("影刀任务 " + str(SOURCE.get("schedule_uuid") or "-")) if SOURCE_TYPE == "yingdao" else url,
        账号=ACCOUNT.get("name") or "",
        请求次数=requested,
        页数=len(page_stats),
        接口总数=expected_total,
        抓取完整=complete,
        # 按天抓取时记录覆盖的业务日期，看板据此把一次区间任务铺到每一天
        业务日期=[day.strftime("%Y-%m-%d") for day in day_list][:400] if mode == "date" else [],
        抓取条数=extracted_total,
        提取条数=len(all_rows),
        入库成功=writer.inserted,
        入库失败=writer.failed,
        入库前删除=writer.deleted,
        试运行=bool(DB.get("dry_run")),
        目标表=(DB.get("table") or "") if DB.get("enabled") else "",
        源字段=source_columns,
        JSON键=json_keys,
        目标列=columns,
        预览={"columns": columns, "rows": preview_rows, "total": len(all_rows)},
        原始行=bounded_rows(raw_snapshot),
        每页统计=page_stats,
        响应示例={"json": bounded_json(sample_json) if sample_json is not None else None,
                  "text": "" if sample_json is not None else sample_raw[:20000]},
        附件=artifacts,
        入库错误=writer.errors[:5],
        在线表=("已写入 %d 行" % online_writer.inserted) if ONLINE.get("enabled") else "未启用",
        在线表成功=online_writer.inserted,
        在线表失败=online_writer.failed,
        在线表目标=("%s/%s" % (ONLINE.get("workbook_id"), ONLINE.get("sheet_id"))) if ONLINE.get("enabled") else "",
        在线表错误=online_writer.errors[:5],
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

PIPELINE_DEFAULT_CONFIG: dict = {
    "name": "",
    # 数据来源：http=调接口取数；yingdao=调影刀流程（输出参数里放 JSON 行数据）
    "source": {
        "type": "http",
        "schedule_uuid": "",
        "robot_uuid": "",
        "output_param": "",
        "params": [],
        "poll_interval": 5,
        "wait_timeout": 600,
    },
    "request": {
        "url": "",
        "method": "GET",
        "headers": {},
        "params": {},
        "body": "",
        "body_type": "none",
        "timeout": 30,
        "retry": 1,
        "retry_delay": 2,
        "verify_ssl": True,
        "account": "",
        # 可选：先请求一个「令牌页」再正则提取令牌，请求参数/请求体里用 {{token}} 引用
        "token": {"url": "", "regex": ""},
    },
    "paging": {
        "mode": "none",
        "param": "page",
        "page_size_param": "",
        "page_size": 0,
        "start": 1,
        "start_offset": 0,
        "max_pages": 1,
        "max_rows": 0,
        "cursor_path": "",
        "cursor_param": "cursor",
        "stop_when_total": "",
        "stop_when_empty": True,
        "delay": 0,
        # mode=date 时用：不填 = 只跑前一天；填了就按区间逐天抓取
        "date_start": "",
        "date_end": "",
    },
    "extract": {"path": "", "keys": [], "flatten": True},
    "process": {"enabled": False, "timing": "all", "code": ""},
    "db": {
        "enabled": False,
        "datasource_id": 0,
        "table": "",
        "mode": "all",
        "mapping": [],
        # 自定义数据列：抓取数据里没有、需要运行期补的列（业务日期/店铺/平台等）
        "columns": [],
        "sql": "",
        "batch_size": 500,
        "truncate_before": False,
        # 入库前按这些列删除已有数据（默认 子店铺名称 + 业务日期），避免库里出现重复行
        "delete_before": False,
        "delete_keys": ["sub_shop_name", "statistical_date"],
        "dry_run": False,
        # 允许入库 0 行：有些任务当天本来就没数据（休息日等），勾选后看板不按异常算
        "allow_empty": False,
    },
    # 在线表（钉钉）写入：与「入库」独立，可同时开启
    "online_table": {
        "enabled": False,
        "account": "",            # 钉钉应用账号：在「平台账号」里创建「钉钉」平台账号，扩展字段填 appKey/appSecret
        "workbook_id": "",        # 在线表格 workbookId（表格 URL 中取）
        "sheet_id": "",           # 工作表 sheetId / 标题
        "write_mode": "overwrite",  # overwrite=覆盖原数据 / append=追加到末尾
        "header": True,           # 首行是否写表头（列名）
        "start_row": 1,           # 数据起始行（header=True 时表头占 start_row 行的上一行）
    },
    "output": {"log_json_chars": 4000, "preview_rows": 50, "save_raw": True, "save_result": True},
}
