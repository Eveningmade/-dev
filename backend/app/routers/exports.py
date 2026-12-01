"""执行结果 / 字典表导出：按需从业务库生成 Excel，不再依赖运行产物。"""
from __future__ import annotations

import io
import json
import re
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..deps import db_session, require_operator
from ..models import DataSource, Pipeline, Run, User
from ..services import db_executor
from ._common import audit

router = APIRouter(prefix="/api/export", tags=["导出"])

_SAFE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_EXPORT_ROWS = 200000


def _as_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            return json.loads(value or "{}")
        except Exception:
            return {}
    return {}


def _table_of(pipeline: Pipeline) -> str:
    cfg = _as_dict(pipeline.config)
    table = ((cfg.get("db") or {}).get("table") or "").strip()
    if not _SAFE_NAME.match(table):
        raise HTTPException(400, "该任务没有有效的目标数据表，无法导出")
    return table


def _business_date_of(run: Run) -> list[str]:
    """从 run 的 config 摘要推断本次运行的业务日期，供「从执行记录导出」使用。"""
    cfg = _as_dict(run.params)
    inner = cfg.get("_pipeline") or cfg
    paging = inner.get("paging") or {}
    dates: list[str] = []
    bm = inner.get("_backfill_month")
    if bm:
        y, m = str(bm).split("-")[:2]
        # 月度任务：覆盖该月 1 日到月末
        if int(m) == 12:
            nxt = date(int(y) + 1, 1, 1)
        else:
            nxt = date(int(y), int(m) + 1, 1)
        last = date.fromordinal(nxt.toordinal() - 1)
        return ["%s-%s-01" % (y, m), last.isoformat()]
    bd = inner.get("_backfill_date")
    if bd:
        dates.append(str(bd))
    for key in ("date_start", "date_end"):
        v = paging.get(key)
        if v:
            dates.append(str(v)[:10])
    return dates[:2] if len(dates) >= 2 else (dates * 2 if dates else [])


def _dict_columns(ds: DataSource, table: str) -> list[dict]:
    """取字段字典：优先 {table}_dict，否则用 INFORMATION_SCHEMA 现场生成。"""
    dict_table = table + "_dict"
    engine = db_executor.get_engine(ds)
    with engine.connect() as conn:
        exists = conn.execute(text(
            "SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME=:t"), {"t": dict_table}).scalar()
        if exists:
            rows = conn.execute(text(
                "SELECT column_name, column_name_cn, data_type, remark FROM [%s] ORDER BY order_no" % dict_table)).fetchall()
            result = []
            for r in rows:
                name = str(r[0] or "").strip()
                if not name:
                    continue
                result.append({
                    "column": name,
                    "cn": str(r[1] or "").strip() or name,
                    "type": str(r[2] or "").strip(),
                    "remark": str(r[3] or "").strip(),
                })
            if result:
                return result
        # 回退：物理表列
        rows = conn.execute(text(
            "SELECT COLUMN_NAME, DATA_TYPE, CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS "
            "WHERE TABLE_NAME=:t ORDER BY ORDINAL_POSITION"), {"t": table}).fetchall()
        return [{
            "column": str(r[0]),
            "cn": str(r[0]),
            "type": str(r[1]) + ("(%s)" % r[2] if r[2] else ""),
            "remark": "",
        } for r in rows]


def _xlsx(headers: list[str], rows: list[list], sheet: str = "数据") -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(headers)
    head_fill = PatternFill("solid", fgColor="D9EAF7")
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
    for row in rows:
        ws.append(["" if v is None else v for v in row])
    for i, h in enumerate(headers, 1):
        width = max(12, min(40, len(str(h)) * 2 + 4))
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _filename(name: str) -> str:
    safe = re.sub(r'[\\/:*?"<>|]+', "_", name)
    return "attachment; filename*=UTF-8''" + __import__("urllib.parse", fromlist=["quote"]).quote(safe)


@router.get("/result")
def export_result(
    pipeline_id: int = Query(..., description="任务 ID"),
    start: str | None = Query(None, description="业务日期起，YYYY-MM-DD"),
    end: str | None = Query(None, description="业务日期止，YYYY-MM-DD"),
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """按业务日期从目标表查询数据，用字典表中文字段作为列标签导出 Excel。"""
    pipe = db.get(Pipeline, pipeline_id)
    if not pipe:
        raise HTTPException(404, "任务不存在")
    table = _table_of(pipe)
    ds = db.query(DataSource).filter(DataSource.kind == "sqlserver").first()
    if not ds:
        raise HTTPException(400, "未配置 SQL Server 数据源")

    cols = _dict_columns(ds, table)
    if not cols:
        raise HTTPException(400, "目标表没有可导出的字段")
    names = [c["column"] for c in cols]
    if "statistical_date" not in names:
        raise HTTPException(400, "目标表没有业务日期字段 statistical_date，无法按日期导出")

    # 探测业务日期格式：月度任务存 YYYY-MM，日度任务存 YYYY-MM-DD
    # 统一按字符串前缀比较，两种格式都能正确过滤
    engine0 = db_executor.get_engine(ds)
    with engine0.connect() as c0:
        sample = c0.execute(text(
            "SELECT TOP 1 statistical_date FROM [%s] WHERE statistical_date IS NOT NULL" % table)).scalar()
    date_len = len(str(sample)) if sample else 10

    def cut(s: str) -> str:
        return s[:date_len] if date_len in (7, 10) else s

    where = ""
    params: dict = {}
    if start and end:
        if start > end:
            raise HTTPException(400, "开始日期不能晚于结束日期")
        where = " WHERE statistical_date >= :start AND statistical_date <= :end"
        params = {"start": cut(start), "end": cut(end)}
    elif start:
        where = " WHERE statistical_date = :start"
        params = {"start": cut(start)}

    sql = "SELECT %s FROM [%s]%s ORDER BY statistical_date" % (
        ", ".join("[%s]" % n for n in names), table, where)
    engine = db_executor.get_engine(ds)
    with engine.connect() as conn:
        result = conn.execute(text(sql), params)
        rows = result.fetchmany(MAX_EXPORT_ROWS)
        data = []
        for r in rows:
            data.append([db_executor.repair_sqlserver_text(v) if isinstance(v, str) else v for v in r])

    content = _xlsx([c["cn"] for c in cols], data, sheet="取数结果")
    return StreamingResponse(
        io.BytesIO(content),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": _filename("%s_取数结果_%s.xlsx" % (
            pipe.name, start or "全部"))},
    )


@router.get("/result-by-run")
def export_result_by_run(
    run_id: int = Query(..., description="执行记录 ID"),
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """从某次执行记录自动推断业务日期并导出（月度任务自动展开整月）。"""
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "执行记录不存在")
    if not run.pipeline_id:
        raise HTTPException(400, "该执行记录没有关联任务")
    dates = _business_date_of(run)
    return export_result(run.pipeline_id, dates[0] if dates else None,
                         dates[1] if dates else None, _, db)


@router.get("/dict")
def export_dict(
    pipeline_id: int = Query(..., description="任务 ID"),
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """按「慧经营-商品利润分析字典表」格式导出该任务对应的字段字典。"""
    pipe = db.get(Pipeline, pipeline_id)
    if not pipe:
        raise HTTPException(404, "任务不存在")
    table = _table_of(pipe)
    ds = db.query(DataSource).filter(DataSource.kind == "sqlserver").first()
    if not ds:
        raise HTTPException(400, "未配置 SQL Server 数据源")
    cols = _dict_columns(ds, table)

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "字段字典"
    # 第 1 行：任务信息（与既有字典表模板一致）
    ws.append(["RPA表名", pipe.name, "数据库表名称", table, "", "", "", ""])
    # 第 2 行：表头
    ws.append(["序号", "RPA表字段", "数据库字段", "字段类型", "字段类型（中文）",
               "字段长度", "是否作为唯一参数", "备注"])
    for row in ws.iter_rows(min_row=1, max_row=2):
        for c in row:
            c.font = Font(bold=True)
            c.fill = PatternFill("solid", fgColor="D9EAF7")
            c.alignment = Alignment(horizontal="center", vertical="center")
    for idx, c in enumerate(cols, 1):
        dtype = c["type"].upper()
        if "INT" in dtype:
            cn_type = "整数"
        elif "DECIMAL" in dtype or "MONEY" in dtype or "FLOAT" in dtype or "NUMERIC" in dtype:
            cn_type = "数值"
        elif "DATE" in dtype:
            cn_type = "日期"
        else:
            cn_type = "文本"
        length = re.search(r"\((\d+)", c["type"])
        ws.append([idx, c["cn"], c["column"], c["type"], cn_type,
                   length.group(1) if length else "", "", c["remark"]])
    for col, width in zip("ABCDEFGH", (8, 26, 26, 18, 16, 10, 18, 46)):
        ws.column_dimensions[col].width = width
    ws.freeze_panes = "A3"

    buf = io.BytesIO()
    wb.save(buf)
    return StreamingResponse(
        io.BytesIO(buf.getvalue()),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": _filename("%s-字典表.xlsx" % pipe.name)},
    )
