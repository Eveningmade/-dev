# -*- coding: utf-8 -*-
"""数据洞察：语义层 + 受控 Text-to-SQL + 血缘概览。

不把自然语言直接拼成可执行 SQL：表名与字段全部来自字段字典白名单，
只允许 SELECT 聚合，日期/指标/维度由受控规则解析，结果仍走只读数据源。
"""
from __future__ import annotations

import re
import time
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import DataSource, Pipeline, Run, User
from ..services import db_executor, permissions, pipeline_service
from .exports import _as_dict, _dict_columns, _SAFE_NAME

router = APIRouter(prefix="/api/insights", tags=["数据洞察"])

_QUERY_INTENT = (
    "对比", "环比", "同比", "趋势", "柱状图", "折线图", "饼图", "图表",
    "统计", "多少", "排名", "排行", "top", "分析", "占比",
)

_TABLE_ALIASES = (
    ("巨量", "qc_ebp"), ("千川", "qc_ebp"), ("product_ad", "qc_ebp"),
    ("慧经营", "hjy"), ("罗盘", "zbjmx"), ("猫超", "tmcs"),
    ("电商平台A", "tmcs"), ("品牌新享", "tmcs"), ("库存", "tmcs"),
)


def _datasource_of(pipeline: Pipeline, db: Session) -> DataSource | None:
    cfg = _as_dict(pipeline.config)
    ds_id = (cfg.get("db") or {}).get("datasource_id")
    if ds_id:
        ds = db.get(DataSource, int(ds_id))
        if ds and ds.enabled:
            return ds
    return (
        db.query(DataSource)
        .filter(DataSource.kind == "sqlserver", DataSource.enabled.is_(True))
        .first()
    )


def _table_of(pipeline: Pipeline) -> str:
    table = ((_as_dict(pipeline.config).get("db") or {}).get("table") or "").strip()
    if not _SAFE_NAME.match(table):
        raise HTTPException(400, "该任务没有有效的数据表")
    return table


def _pipelines(db: Session) -> list[Pipeline]:
    return (
        db.query(Pipeline)
        .filter(Pipeline.deleted_at.is_(None), Pipeline.enabled.is_(True))
        .order_by(Pipeline.id)
        .all()
    )


def _pick_pipeline(db: Session, message: str, user: User, pipeline_id: int | None = None) -> Pipeline:
    allowed = permissions.allowed_pipelines(db, user)
    if not allowed:
        raise HTTPException(403, permissions.DENIED_REPLY)
    if pipeline_id:
        for pipeline in allowed:
            if pipeline.id == int(pipeline_id):
                return pipeline
        raise HTTPException(403, permissions.DENIED_REPLY)
    low = (message or "").lower()
    for keyword, token in _TABLE_ALIASES:
        if keyword.lower() in low:
            for pipeline in allowed:
                if token in (pipeline.code or "").lower() or token in (pipeline.name or "").lower():
                    return pipeline
            raise HTTPException(403, permissions.DENIED_REPLY)
    for pipeline in allowed:
        if pipeline.id == 22:
            return pipeline
    return allowed[0]


def _columns_of(pipeline: Pipeline, db: Session) -> list[dict]:
    ds = _datasource_of(pipeline, db)
    if not ds:
        raise HTTPException(400, "没有可用的业务数据源")
    return _dict_columns(ds, _table_of(pipeline))


def _date_column(columns: list[dict]) -> str:
    for col in columns:
        if col["column"].lower() == "statistical_date":
            return col["column"]
    for col in columns:
        text_value = (col["column"] + " " + col["cn"]).lower()
        if "日期" in text_value or "date" in text_value or "时间" in text_value:
            return col["column"]
    return ""


_ID_LIKE = ("id", "anchor_id", "ad_id")
# 编码/编号/状态/类型类字段即使内容是数字，也是维度而不是可求和指标
_CODE_HINT = ("code", "编码", "编号", "status", "状态", "type", "类型")
_DATE_HINT = ("date", "time", "日期", "时间", "月份")
_NUMERIC_TYPE_WORDS = ("int", "float", "decimal", "numeric", "money", "real", "double")
_NUMERIC_NAME_WORDS = ("消耗", "金额", "订单", "数量", "库存", "条数")

# 文本列采样结果缓存：(数据源, 表) -> (时间戳, 可当数值用的列名)
_SAMPLE_CACHE: dict[tuple[int, str], tuple[float, set[str]]] = {}


def _to_number(value: Any) -> float | None:
    """把「1,234.50」「￥88」「12%」这类文本转成数字，转不了返回 None。"""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    for token in (",", "¥", "￥", "$", " "):
        text = text.replace(token, "")
    if text.endswith("%"):
        text = text[:-1]
    try:
        return float(text)
    except ValueError:
        return None


# 文本数值里常见的装饰字符，SQL 里先去掉再转 DECIMAL
_CLEAN_TOKENS = (",", "¥", "￥", "$", "%")


def _decimal_expr(column: str, kind: str = "") -> str:
    """把可能是文本（含千分位、货币符号）的列安全转成 DECIMAL 参与聚合。

    SQL Server 用 TRY_CAST，遇到「暂无」「--」这类脏值转成 NULL 而不是整条查询报错。
    """
    expr = f"NULLIF([{column}], '')"
    for token in _CLEAN_TOKENS:
        expr = f"REPLACE({expr}, '{token}', '')"
    if (kind or "").lower() == "sqlserver":
        return f"TRY_CAST({expr} AS DECIMAL(18,4))"
    return f"CAST({expr} AS DECIMAL(18,4))"


def _is_id_column(name: str) -> bool:
    """主键/编码/状态类字段不参与指标：id、skuid、merchant_code、live_status…"""
    low = (name or "").lower()
    if low in _ID_LIKE or low.endswith("id"):
        return True
    return any(hint in low for hint in _CODE_HINT)


def _sample_numeric_columns(
    ds: DataSource, table: str, columns: list[dict], limit: int = 200
) -> set[str]:
    """采样少量数据，识别「以文本存储的数值列」。

    取数管道入库时为了不因类型报错，常把列统一建成 nvarchar；
    这类列在字段字典里不是数值类型，但内容确实是数字，仍应参与统计。
    """
    names = [col["column"] for col in columns if col.get("column")]
    if not names:
        return set()
    sql = "SELECT " + ", ".join(f"[{name}]" for name in names) + f" FROM [{table}]"
    try:
        data = db_executor.execute_query(ds, sql, limit=limit)
    except Exception:  # noqa: BLE001 连接异常时退化为原逻辑
        return set()

    rows = data.get("rows") or []
    header = data.get("columns") or names
    if len(rows) < 3:
        return set()

    numeric: set[str] = set()
    for idx, name in enumerate(header):
        if name not in names:
            continue
        lowered = name.lower()
        if _is_id_column(lowered):
            continue
        if any(hint in lowered for hint in _DATE_HINT):
            continue
        filled = [row[idx] for row in rows if row[idx] not in (None, "")]
        if len(filled) < 3:
            continue
        ok = sum(1 for value in filled if _to_number(value) is not None)
        if ok / len(filled) >= 0.8:
            numeric.add(name)
    return numeric


def _sampled_columns(ds: DataSource, table: str, columns: list[dict], ttl: int = 300) -> set[str]:
    """带缓存地采样，避免每次打开页面都扫一遍全表。"""
    key = (ds.id or 0, table)
    now = time.time()
    cached = _SAMPLE_CACHE.get(key)
    if cached and now - cached[0] < ttl:
        return cached[1]
    result = _sample_numeric_columns(ds, table, columns)
    _SAMPLE_CACHE[key] = (now, result)
    return result


def _numeric_columns(columns: list[dict], sampled: set[str] | None = None) -> list[dict]:
    sampled = sampled or set()
    result = []
    for col in columns:
        name = col["column"].lower()
        dtype = (col.get("type") or "").lower()
        if _is_id_column(name):
            continue
        if any(word in dtype for word in _NUMERIC_TYPE_WORDS):
            result.append(col)
            continue
        if col.get("numeric_like") or col["column"] in sampled:
            result.append({**col, "numeric_like": True})
            continue
        if any(word in (col["cn"] + " " + name) for word in _NUMERIC_NAME_WORDS):
            result.append(col)
    return result


def _mark_numeric_like(
    pipeline: Pipeline, db: Session, table: str, columns: list[dict]
) -> list[dict]:
    """表里没有声明数值字段时，采样后给「内容其实是数字」的文本列打标记。

    前端据此放开「开始分析」入口，真正的取值仍在 SQL 里 CAST。
    """
    if not columns or _numeric_columns(columns):
        return columns
    ds = _datasource_of(pipeline, db)
    if not ds:
        return columns
    try:
        sampled = _sampled_columns(ds, table, columns)
    except Exception:  # noqa: BLE001 采样失败不影响表结构展示
        return columns
    if not sampled:
        return columns
    return [
        {**col, "numeric_like": True} if col.get("column") in sampled else col
        for col in columns
    ]


def _match_column(columns: list[dict], keywords: tuple[str, ...], prefer: tuple[str, ...] = ()) -> dict | None:
    for token in prefer:
        for col in columns:
            if col["column"].lower() == token:
                return col
    for keyword in keywords:
        for col in columns:
            if keyword.lower() in (col["cn"] + " " + col["column"]).lower():
                return col
    return None


def _date_range(message: str) -> tuple[str, str]:
    today = date.today()
    low = message or ""
    if "上个月" in low and ("这个月" in low or "本月" in low):
        first = today.replace(day=1)
        prev_last = first - timedelta(days=1)
        return prev_last.replace(day=1).isoformat(), today.isoformat()
    if "上个月" in low:
        this_first = today.replace(day=1)
        last = this_first - timedelta(days=1)
        return last.replace(day=1).isoformat(), last.isoformat()
    if "这个月" in low or "本月" in low:
        return today.replace(day=1).isoformat(), today.isoformat()
    if "昨天" in low:
        yesterday = today - timedelta(days=1)
        return yesterday.isoformat(), yesterday.isoformat()
    if "今天" in low:
        return today.isoformat(), today.isoformat()
    match = re.search(r"最近\s*(\d+)\s*天|近\s*(\d+)\s*天", low)
    if match:
        days = int(match.group(1) or match.group(2))
        return (today - timedelta(days=max(days - 1, 0))).isoformat(), today.isoformat()
    return "", ""


def _metric_of(columns: list[dict], message: str, sampled: set[str] | None = None) -> dict:
    numeric = _numeric_columns(columns, sampled)
    if not numeric:
        raise HTTPException(400, "该表没有可统计的数值字段")
    low = message or ""
    if "消耗" in low or "花费" in low or "cost" in low.lower():
        col = _match_column(numeric, ("消耗", "花费", "cost"), ("overall_cost", "total_cost", "basic_cost"))
        if col:
            return col
    if "订单" in low or "order" in low.lower():
        col = _match_column(numeric, ("订单", "order"), ("total_order_count", "order_count"))
        if col:
            return col
    if "gmv" in low.lower() or "成交" in low or "销售" in low:
        col = _match_column(numeric, ("gmv", "成交", "销售"), ("total_gmv_amount", "gmv"))
        if col:
            return col
    if "库存" in low or "stock" in low.lower():
        col = _match_column(numeric, ("库存", "stock"), ("stock", "stock_count"))
        if col:
            return col
    return numeric[0]


def _dimension_of(columns: list[dict], message: str, date_col: str) -> tuple[str, str, bool]:
    low = (message or "").lower()
    monthly = any(word in low for word in ("上个月", "这个月", "本月", "按月", "月份", "环比"))
    if monthly or "按天" in low or "每天" in low:
        return date_col, "日期", monthly
    if "店铺" in low:
        col = _match_column(columns, ("店铺", "shop", "store"), ("shop_name", "store_name"))
        if col:
            return col["column"], "店铺", False
    if "计划" in low or "账号" in low or "内容平台C号" in low:
        # ad_name/ad_id 才是「计划」，anchor_name 是达人/内容平台C号，优先级放在后面
        col = _match_column(
            columns, ("计划", "账号", "内容平台C号", "anchor", "ad_id"),
            ("ad_name", "ad_id", "anchor_name"),
        )
        if col:
            return col["column"], "计划", False
    if "商品" in low:
        col = _match_column(columns, ("商品", "product", "item"), ("product_name", "item_name"))
        if col:
            return col["column"], "商品", False
    return date_col, "日期", False


def _aggregate_monthly(rows: list[list], value_index: int = 1) -> list[list]:
    totals: dict[str, float] = {}
    for row in rows:
        key = str(row[0])[:7]
        try:
            value = float(row[value_index] or 0)
        except (TypeError, ValueError):
            value = 0.0
        totals[key] = totals.get(key, 0.0) + value
    return [[key, round(value, 2)] for key, value in sorted(totals.items())]


def _detail_intent(message: str) -> bool:
    low = (message or "").lower()
    return any(key in low for key in (
        "找出", "查一下", "明细", "记录", "大于", "小于", "超过", "低于",
        "筛选", "失败", "异常", "哪几条",
    ))


def _compare_filters(columns: list[dict], message: str) -> list[tuple[str, str, float]]:
    filters: list[tuple[str, str, float]] = []
    patterns = (
        (r"([\u4e00-\u9fa5A-Za-z_]+)\s*(?:大于|超过|>)\s*([0-9]+(?:\.[0-9]+)?)", ">"),
        (r"([\u4e00-\u9fa5A-Za-z_]+)\s*(?:小于|低于|<)\s*([0-9]+(?:\.[0-9]+)?)", "<"),
    )
    for pattern, operator in patterns:
        for hit in re.finditer(pattern, message or ""):
            col = _match_column(columns, (hit.group(1),))
            if col:
                filters.append((col["column"], operator, float(hit.group(2))))
    return filters


def _detail_result(
    message: str, pipeline: Pipeline, ds: DataSource, columns: list[dict],
    table: str, db: Session,
) -> dict:
    low = (message or "").lower()
    if "失败" in low or "异常" in low:
        runs = (
            db.query(Run)
            .filter(Run.status.in_(("failed", "timeout")))
            .order_by(Run.id.desc())
            .limit(20)
            .all()
        )
        rows = [{
            "run_id": run.id,
            "任务": run.pipeline_name or run.script_name or "",
            "状态": run.status,
            "时间": str(run.queued_at or "")[:19],
            "触发": run.trigger_type or "",
            "错误": (run.error or "")[:120],
        } for run in runs]
        sql = "SELECT id, pipeline_name, status, queued_at, trigger_type, error FROM runs WHERE status IN ('failed','timeout') ORDER BY id DESC LIMIT 20"
        return {
            "reply": f"找到 {len(rows)} 条失败/超时任务，明细如下。",
            "card": {
                "type": "table",
                "title": "失败任务明细",
                "columns": [{"key": key, "label": key} for key in ("run_id", "任务", "状态", "时间", "触发", "错误")],
                "rows": rows,
                "sql": sql,
                "summary": f"共 {len(rows)} 行",
                "semantic": {"pipeline_id": pipeline.id, "table": "runs", "source": "platform"},
            },
        }

    names = [col["column"] for col in columns[:24]]
    date_col = _date_column(columns)
    start, end = _date_range(message)
    where: list[str] = []
    params: dict[str, Any] = {}
    if date_col and start:
        where.append(f"[{date_col}] >= :start")
        params["start"] = start
    if date_col and end:
        where.append(f"[{date_col}] <= :end")
        params["end"] = end
    for name, operator, value in _compare_filters(columns, message):
        param = "v" + str(len(params))
        where.append(f"{_decimal_expr(name, ds.kind)} {operator} :{param}")
        params[param] = value
    select = ", ".join(f"[{name}]" for name in names)
    sql = f"SELECT {select} FROM [{table}]"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY [{date_col}] DESC" if date_col else ""
    data = db_executor.execute_query(ds, sql, params, limit=100)
    rows = [dict(zip(data["columns"], row)) for row in data["rows"]]
    labels = {col["column"]: col["cn"] for col in columns}
    return {
        "reply": f"查到 {len(rows)} 条明细，已按字段字典显示中文列名。",
        "card": {
            "type": "table",
            "title": f"{pipeline.name} · 数据明细",
            "columns": [{"key": name, "label": labels.get(name, name)} for name in data["columns"]],
            "rows": rows,
            "sql": sql,
            "summary": f"共 {len(rows)} 行" + ("（已截断）" if data["truncated"] else ""),
            "semantic": {"pipeline_id": pipeline.id, "table": table, "date_start": start, "date_end": end},
        },
    }


@router.get("/tables")
def tables(user: User = Depends(current_user), db: Session = Depends(db_session)):
    result = []
    for pipeline in permissions.allowed_pipelines(db, user):
        cfg = _as_dict(pipeline.config)
        table = ((cfg.get("db") or {}).get("table") or "").strip()
        if not _SAFE_NAME.match(table):
            continue
        try:
            columns = _columns_of(pipeline, db)
        except HTTPException:
            columns = []
        columns = _mark_numeric_like(pipeline, db, table, columns)
        result.append({
            "pipeline_id": pipeline.id,
            "name": pipeline.name,
            "code": pipeline.code,
            "table": table,
            "datasource_id": (cfg.get("db") or {}).get("datasource_id"),
            "columns": columns,
            "date_column": _date_column(columns),
        })
    return result


@router.get("/tables/{table}/rows")
def browse_rows(
    table: str,
    pipeline_id: int | None = Query(None),
    date_start: str = "",
    date_end: str = "",
    keyword: str = "",
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    pipeline = _pick_pipeline(db, "", user, pipeline_id)
    if _table_of(pipeline) != table:
        raise HTTPException(400, "数据表与任务不匹配")
    ds = _datasource_of(pipeline, db)
    if not ds:
        raise HTTPException(400, "没有可用的业务数据源")
    columns = _columns_of(pipeline, db)
    names = [col["column"] for col in columns]
    date_col = _date_column(columns)
    where: list[str] = []
    params: dict[str, Any] = {}
    if date_col and date_start:
        where.append(f"[{date_col}] >= :date_start")
        params["date_start"] = date_start
    if date_col and date_end:
        where.append(f"[{date_col}] <= :date_end")
        params["date_end"] = date_end
    if keyword and names:
        like_cols = names[:3]
        parts = [f"CAST([{name}] AS VARCHAR(4000)) LIKE :kw" for name in like_cols]
        where.append("(" + " OR ".join(parts) + ")")
        params["kw"] = "%" + keyword + "%"
    sql = "SELECT " + ", ".join(f"[{name}]" for name in names) + f" FROM [{table}]"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += f" ORDER BY [{date_col}] DESC" if date_col else ""
    data = db_executor.execute_query(ds, sql, params, limit=limit)
    return {
        "table": table,
        "columns": columns,
        "rows": [dict(zip(data["columns"], row)) for row in data["rows"]],
        "rowcount": data["rowcount"],
        "truncated": data["truncated"],
        "sql": sql,
    }


@router.get("/tables/{table}/lineage")
def lineage(
    table: str,
    pipeline_id: int | None = Query(None),
    user: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    pipeline = _pick_pipeline(db, "", user, pipeline_id)
    if _table_of(pipeline) != table:
        raise HTTPException(400, "数据表与任务不匹配")
    runs = (
        db.query(Run)
        .filter(Run.pipeline_id == pipeline.id)
        .order_by(Run.id.desc())
        .limit(10)
        .all()
    )
    items = []
    for run in runs:
        cfg = _as_dict(run.params)
        inner = cfg.get("_pipeline") or cfg
        source = inner.get("source") or {}
        items.append({
            "run_id": run.id,
            "status": run.status,
            "trigger_type": run.trigger_type,
            "triggered_by": run.triggered_by,
            "queued_at": str(run.queued_at or "")[:19],
            "finished_at": str(run.finished_at or "")[:19],
            "worker_name": run.worker_name or "本机执行",
            "batch_id": run.batch_id or "",
            "source_type": source.get("type") or "",
            "source_url": str(source.get("url") or source.get("config", {}).get("url") or "")[:240],
            "rows": pipeline_service.run_summary(run).get("入库成功", 0),
        })
    return {"pipeline": pipeline.name, "table": table, "items": items}


@router.post("/query")
def query(
    payload: dict,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    message = (payload.get("message") or "").strip()
    if not message:
        raise HTTPException(400, "请输入分析问题")
    try:
        pipeline = _pick_pipeline(db, message, user, payload.get("pipeline_id"))
    except HTTPException as exc:
        if exc.status_code == 403:
            return {"reply": permissions.DENIED_REPLY, "card": None}
        raise
    table = _table_of(pipeline)
    ds = _datasource_of(pipeline, db)
    if not ds:
        raise HTTPException(400, "没有可用的业务数据源")
    columns = _columns_of(pipeline, db)
    if _detail_intent(message):
        return _detail_result(message, pipeline, ds, columns, table, db)
    date_col = _date_column(columns)
    # 字段全是文本类型时，采样判断哪些列其实是数字（入库时统一转成了文本）
    sampled = set() if _numeric_columns(columns) else _sampled_columns(ds, table, columns)
    metric = _metric_of(columns, message, sampled)
    dim_col, dim_label, monthly = _dimension_of(columns, message, date_col)
    start, end = _date_range(message)
    if not date_col:
        start = end = ""

    # 字典里的数值字段不少是 nvarchar（接口返回的字符串），统一转成 DECIMAL 再聚合
    metric_expr = f"SUM({_decimal_expr(metric['column'], ds.kind)})"
    sql = (
        f"SELECT [{dim_col}] AS [dim], {metric_expr} AS [value] "
        f"FROM [{table}]"
    )
    params: dict[str, Any] = {}
    if start and end:
        sql += f" WHERE [{date_col}] >= :start AND [{date_col}] <= :end"
        params = {"start": start, "end": end}
    sql += " GROUP BY [" + dim_col + "] ORDER BY [dim]"

    try:
        data = db_executor.execute_query(ds, sql, params, limit=2000)
    except Exception as exc:  # noqa: BLE001 让前端拿到可读提示，而不是 500
        raise HTTPException(400, f"统计查询执行失败：{str(exc)[:200]}") from exc
    rows = data["rows"]
    if monthly and rows:
        rows = _aggregate_monthly(rows)
    rows = rows[:30]
    total = 0.0
    for row in rows:
        try:
            total += float(row[1] or 0)
        except (TypeError, ValueError):
            continue

    low = message.lower()
    chart_type = "line" if any(word in low for word in ("趋势", "折线图", "走势")) else "bar"
    if "饼图" in low or "占比" in low:
        chart_type = "pie"
    metric_cn = metric["cn"]
    title = f"{pipeline.name} · {metric_cn}" + ("（按月）" if monthly else "")
    card = {
        "type": "chart",
        "title": title,
        "chart_type": chart_type,
        "columns": [{"key": "dim", "label": dim_label}, {"key": "value", "label": metric_cn}],
        "rows": [{"dim": str(row[0])[:20], "value": float(row[1] or 0)} for row in rows],
        "sql": sql,
        "semantic": {
            "pipeline_id": pipeline.id,
            "table": table,
            "metric": metric["column"],
            "metric_cn": metric_cn,
            "dimension": dim_col,
            "dimension_cn": dim_label,
            "date_start": start,
            "date_end": end,
        },
        "summary": f"共 {len(rows)} 个数据点，合计 {round(total, 2):,}",
    }
    return {
        "reply": f"已按语义字典把「{metric_cn}」作为指标生成{('折线图' if chart_type == 'line' else '柱状图')}，共 {len(rows)} 个数据点。",
        "card": card,
    }
