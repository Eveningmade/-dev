# -*- coding: utf-8 -*-
"""智能助手 Skill 注册表。

把平台已有能力（取数管道、任务状态、管道列表）包装成可被自然语言调用的 Skill。
Agent 只做「意图识别 -> 选 Skill -> 调后台 API -> 整理结果」这件事，真正的 RPA
执行仍然走平台原有的 pipelines.run_pipeline，不重复实现一套调度逻辑。
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..models import Pipeline, Run, User
from . import permissions, pipeline_service


@dataclass
class Skill:
    name: str
    description: str
    examples: list[str]
    keywords: list[str]
    handler: Callable
    label: str = ""
    icon: str = "terminal"
    departments: tuple[str, ...] = ()  # 为空表示所有部门可用


_SKILLS: dict[str, Skill] = {}


def register(skill: Skill) -> None:
    _SKILLS[skill.name] = skill


def all_skills() -> list[Skill]:
    return list(_SKILLS.values())


def get_skill(name: str) -> Skill | None:
    return _SKILLS.get(name)


def match(message: str) -> tuple[Skill | None, dict]:
    """极简意图识别：斜杠指令优先，其次关键词打分。

    不引入大模型依赖也能跑通链路；后续把这里替换成 LangChain / WorkBuddy 的
    function calling 时，只需保持返回 (skill, params) 的契约不变。
    """
    text = (message or "").strip()
    low = text.lower()
    params: dict = {}

    slash = re.match(r"^/([a-z_]+)\s*(.*)$", low)
    if slash and slash.group(1) in _SKILLS:
        params["raw"] = slash.group(2).strip()
        return _SKILLS[slash.group(1)], params

    hit = re.search(r"(?:管道|任务|#)\s*(\d+)", text)
    if hit:
        params["pipeline_id"] = int(hit.group(1))
    hit = re.search(r"(?:run|任务)\s*#?(\d+)", low)
    if hit:
        params["run_id"] = int(hit.group(1))

    # 列举意图优先：这类句子里常同时出现「取数」，不能让它误触发抓取
    if any(key in low for key in ("有哪些", "哪些任务", "任务列表", "列一下", "能抓什么", "能抓哪些")):
        return _SKILLS["list_pipelines"], params

    # 日报总结：先看是不是要「数找人」式的汇总
    if any(key in low for key in ("日报", "昨日抓取", "昨天抓了", "抓取日报", "汇总报告")):
        return _SKILLS["daily_digest"], params

    # 固定指标速览：直接给结论 + BI 深挖入口，不在对话里重画复杂看板
    if any(key in low for key in ("怎么样", "消耗多少", "同比", "环比")):
        return _SKILLS["bi_summary"], params

    # 明细/筛选意图：一次性表格结果，弥补 BI 固定主题域的盲区
    if any(key in low for key in (
        "找出", "查一下", "明细", "记录", "大于", "小于", "超过", "低于",
        "筛选", "失败", "异常", "哪几条",
    )):
        return _SKILLS["data_query"], params

    # 数据洞察意图：对比 / 趋势 / 图表 / 统计类问题交给语义层生成结构化图表
    if any(key in low for key in (
        "对比", "趋势", "柱状图", "折线图", "饼图", "图表",
        "统计", "多少", "排名", "排行", "top", "分析", "占比",
    )):
        return _SKILLS["data_query"], params

    best: Skill | None = None
    best_score = 0
    for skill in _SKILLS.values():
        score = sum(1 for keyword in skill.keywords if keyword in low)
        if score > best_score:
            best, best_score = skill, score
    return (best if best_score else None), params


def _pick_pipeline(db: Session, params: dict, message: str, allowed_ids: list[int] | None = None) -> Pipeline | None:
    pipeline_id = params.get("pipeline_id")
    if pipeline_id:
        pipeline = db.get(Pipeline, int(pipeline_id))
        if pipeline and not pipeline.deleted_at and (allowed_ids is None or pipeline.id in allowed_ids):
            return pipeline
        return None

    low = (message or "").lower()
    aliases = (
        ("巨量", "qc_ebp"),
        ("千川", "qc_ebp"),
        ("product_ad", "qc_ebp"),
        ("罗盘", "zbjmx"),
        ("慧经营", "hjy"),
    )
    for keyword, token in aliases:
        if keyword.lower() in low:
            query = db.query(Pipeline).filter(Pipeline.code.like(f"%{token}%"), Pipeline.deleted_at.is_(None))
            if allowed_ids is not None:
                query = query.filter(Pipeline.id.in_(allowed_ids))
            pipeline = query.first()
            if pipeline:
                return pipeline

    count_query = db.query(Run.pipeline_id, func.count(Run.id).label("times")).filter(Run.pipeline_id.isnot(None))
    if allowed_ids is not None:
        count_query = count_query.filter(Run.pipeline_id.in_(allowed_ids))
    row = count_query.group_by(Run.pipeline_id).order_by(func.count(Run.id).desc()).first()
    if row:
        pipeline = db.get(Pipeline, row[0])
        if pipeline and pipeline.enabled and not pipeline.deleted_at and (allowed_ids is None or pipeline.id in allowed_ids):
            return pipeline
    fallback = db.query(Pipeline).filter(Pipeline.deleted_at.is_(None))
    if allowed_ids is not None:
        fallback = fallback.filter(Pipeline.id.in_(allowed_ids))
    return fallback.order_by(Pipeline.id.desc()).first()


_PIPELINE_ALIASES = (
    ("巨量", "qc_ebp"),
    ("千川", "qc_ebp"),
    ("product_ad", "qc_ebp"),
    ("罗盘", "zbjmx"),
    ("慧经营", "hjy"),
)


def _pick_pipeline_by_name(db: Session, name: str, allowed_ids: list[int] | None = None) -> Pipeline | None:
    low = (name or "").lower()
    for keyword, token in _PIPELINE_ALIASES:
        if keyword.lower() in low:
            query = db.query(Pipeline).filter(Pipeline.code.like(f"%{token}%"), Pipeline.deleted_at.is_(None))
            if allowed_ids is not None:
                query = query.filter(Pipeline.id.in_(allowed_ids))
            return query.first()
    return None


def _run_card(pipeline: Pipeline | None, data: dict) -> dict:
    run_id = data.get("id") or data.get("run_id")
    status = data.get("status") or "queued"
    summary = data.get("summary") or {}
    return {
        "type": "run",
        "title": (pipeline.name if pipeline else data.get("pipeline_name")) or "取数任务",
        "run_id": run_id,
        "status": status,
        "rows": summary.get("入库成功") or summary.get("提取条数") or 0,
        "extracted": summary.get("提取条数") or 0,
        "batch_id": data.get("batch_id") or "",
        "sub_runs": data.get("sub_runs") or 0,
        "progress": int(data.get("progress") or 0),
        "error": data.get("error") or "",
        "url": f"/runs/{run_id}" if run_id else "",
        "exports": {
            "result": f"/api/export/result-by-run?run_id={run_id}",
            "dict": f"/api/export/dict?pipeline_id={pipeline.id}" if pipeline else "",
        } if run_id else {},
    }


def _status_label(status: str) -> str:
    return {
        "success": "执行成功",
        "failed": "执行失败",
        "running": "正在执行",
        "queued": "排队中",
        "timeout": "执行超时",
        "canceled": "已取消",
    }.get(status or "", status or "未知状态")


def _daily_fetch(
    db: Session, user: User, request, message: str, params: dict
) -> dict:
    from ..routers import pipelines as pipelines_router

    name = (params.get("raw") or message or "").strip() or "今天"
    allowed = permissions.allowed_pipelines(db, user)
    if not allowed:
        return {"reply": permissions.DENIED_REPLY, "card": None}
    allowed_ids = [row.id for row in allowed]
    pipeline = _pick_pipeline_by_name(db, name, allowed_ids) or _pick_pipeline(db, params, message, allowed_ids)
    if not pipeline:
        return {"reply": permissions.DENIED_REPLY, "card": None}
    if not pipeline.enabled:
        return {"reply": f"任务「{pipeline.name}」当前已停用，无法抓取。", "card": None}

    config = copy.deepcopy(pipeline.config or {})
    paging = config.setdefault("paging", {})
    # 按天抓取的任务：把历史补录区间收敛到今天；月度任务保持原来的月口径。
    if str(paging.get("mode") or "") == "date" or paging.get("date_start"):
        today = date.today().isoformat()
        paging["date_start"] = today
        paging["date_end"] = today

    wait = max(0, min(int(params.get("wait_seconds") or 6), 30))
    run_payload = {"config": config, "wait_seconds": wait}
    if params.get("dry_run"):
        run_payload["dry_run"] = True
    try:
        data = pipelines_router.run_pipeline(pipeline.id, run_payload, request, user, db)
    except HTTPException as exc:
        return {"reply": f"启动「{pipeline.name}」失败：{exc.detail}", "card": None}

    card = _run_card(pipeline, data)
    if params.get("dry_run"):
        card["dry_run"] = True
    status = card["status"]
    if status == "success":
        prefix = "【试运行】" if params.get("dry_run") else ""
        reply = f"{prefix}「{pipeline.name}」今日数据已抓取完成，入库 {card['rows']} 条。详情见下方卡片。"
    elif status in ("queued", "running"):
        reply = f"正在为您调度「{pipeline.name}」今日抓取，当前{_status_label(status)}。"
    else:
        reply = f"「{pipeline.name}」{_status_label(status)}：{card['error'] or '请查看日志'}"
    return {"reply": reply, "card": card}


def _run_status(db: Session, user: User, request, message: str, params: dict) -> dict:
    run_id = params.get("run_id")
    if not run_id:
        pending = db.query(Run).filter(Run.status.in_(("queued", "running"))).order_by(Run.id.desc()).first()
        if not pending:
            return {"reply": "当前没有正在执行或排队的任务。", "card": None}
        run_id = pending.id
    run = db.get(Run, int(run_id))
    if not run:
        return {"reply": f"没有找到任务 #{run_id}。", "card": None}
    if run.pipeline_id:
        target = db.get(Pipeline, run.pipeline_id)
        if target and not permissions.pipeline_allowed(target, user):
            return {"reply": permissions.DENIED_REPLY, "card": None}
    data = run.to_dict()
    summary = run.result if isinstance(run.result, dict) else {}
    if "result" in summary and isinstance(summary["result"], dict):
        summary = summary["result"]
    data["summary"] = summary
    card = {
        "type": "run",
        "title": run.pipeline_name or run.script_name or "任务",
        "run_id": run.id,
        "status": run.status,
        "rows": summary.get("入库成功") or summary.get("提取条数") or 0,
        "extracted": summary.get("提取条数") or 0,
        "progress": int(run.progress or 0),
        "error": run.error or "",
        "url": f"/runs/{run.id}",
        "exports": {
            "result": f"/api/export/result-by-run?run_id={run.id}",
            "dict": f"/api/export/dict?pipeline_id={run.pipeline_id}" if run.pipeline_id else "",
        },
    }
    return {
        "reply": f"任务 #{run.id} 当前{_status_label(run.status)}，进度 {card['progress']}%。",
        "card": card,
    }


def _list_pipelines(db: Session, user: User, request, message: str, params: dict) -> dict:
    items = permissions.allowed_pipelines(db, user)[:12]
    if not items:
        return {"reply": "目前还没有启用的取数任务。", "card": None}

    rows = []
    for item in items:
        last = (
            db.query(Run)
            .filter(Run.pipeline_id == item.id)
            .order_by(Run.id.desc())
            .first()
        )
        last_status = last.status if last else ""
        rows.append({
            "id": item.id,
            "name": item.name,
            "code": item.code,
            "status": last_status,
            "status_label": _status_label(last_status) if last_status else "尚未运行",
            "last_run_at": (str(last.finished_at or last.queued_at)[:16] if last else ""),
        })
    card = {
        "type": "list",
        "title": f"可用取数任务 · {len(rows)} 项",
        "items": rows,
        "hint": "点击「运行」直接抓今天的数据，或在上方搜索框按名称筛选。",
    }
    return {"reply": "已整理成任务卡片，可直接运行或搜索筛选。", "card": card}


def _data_query(
    db: Session, user: User, request, message: str, params: dict
) -> dict:
    from ..routers import insights as insights_router

    return insights_router.query(
        {"message": message, "pipeline_id": params.get("pipeline_id")}, user, db
    )


def _bi_summary(
    db: Session, user: User, request, message: str, params: dict
) -> dict:
    """模式一：给结论，复杂下钻交给 BI / 数据洞察页。"""
    from ..routers import insights as insights_router

    result = insights_router.query(
        {"message": message, "pipeline_id": params.get("pipeline_id")}, user, db
    )
    card = result.get("card") or {}
    rows = card.get("rows") or []
    if not rows:
        return {"reply": "暂时没有查到该指标的数据。", "card": None}
    latest = rows[-1]
    value = latest.get("value") if isinstance(latest, dict) else 0
    semantic = card.get("semantic") or {}
    metric_cn = semantic.get("metric_cn") or "指标"
    reply = f"{metric_cn} {float(value or 0):,.2f}。详细维度建议到 BI 看板继续下钻。"
    return {
        "reply": reply,
        "card": {
            "type": "link",
            "title": "详细 BI 看板",
            "label": "点击查看详细 BI 看板",
            "target": "insights",
            "summary": card.get("summary", ""),
            "metric": card.get("title", ""),
        },
    }


def _daily_digest(
    db: Session, user: User, request, message: str, params: dict
) -> dict:
    """模式二：定时任务跑完后主动生成摘要，不在对话里堆原始明细。"""
    from ..routers import insights as insights_router

    since = datetime.now() - timedelta(days=1)
    runs = (
        db.query(Run)
        .filter(Run.queued_at >= since)
        .order_by(Run.id.desc())
        .limit(100)
        .all()
    )
    total = len(runs)
    success = sum(1 for run in runs if run.status == "success")
    failed = sum(1 for run in runs if run.status in ("failed", "timeout", "canceled"))
    by_pipeline: dict[str, dict] = {}
    for run in runs:
        name = run.pipeline_name or run.script_name or "未命名任务"
        item = by_pipeline.setdefault(name, {"times": 0, "rows": 0})
        item["times"] += 1
        item["rows"] += int(pipeline_service.run_summary(run).get("入库成功") or 0)

    items = [f"最近 24 小时共执行 {total} 次任务，成功 {success} 次，失败/取消 {failed} 次。"]
    for name, stat in sorted(by_pipeline.items(), key=lambda kv: kv[1]["rows"], reverse=True)[:5]:
        items.append(f"「{name}」执行 {stat['times']} 次，入库 {stat['rows']:,} 行。")

    try:
        detail = insights_router.query({"message": "昨天巨量引擎的消耗"}, user, db)
        rows = (detail.get("card") or {}).get("rows") or []
        if rows:
            value = rows[-1].get("value") or 0
            items.append(f"昨日巨量引擎消耗合计 {float(value):,.2f}，详细数据已同步至业务库。")
    except Exception:  # noqa: BLE001 - 摘要不能因为某一个指标失败而整体失败
        pass

    return {
        "reply": "抓取日报已生成，关键变化如下。",
        "card": {
            "type": "digest",
            "title": "昨日抓取日报",
            "items": items,
            "summary": f"{total} 次任务 · {success} 成功 · {failed} 失败",
        },
    }


register(
    Skill(
        name="daily_fetch",
        description="运行一个接口取数任务；默认抓今天，可按任务名称指定",
        examples=["帮我抓取今天的数据", "跑一下巨量引擎的数据", "抓取慧经营今天的数据", "运行管道 22"],
        keywords=["抓取", "爬取", "采集", "跑一下", "运行", "取数", "今天的数据", "执行"],
        handler=_daily_fetch,
        label="每日取数",
        icon="refresh",
    )
)
register(
    Skill(
        name="run_status",
        description="查询最近或指定任务的运行状态",
        examples=["任务进度", "任务 #123 跑完了吗", "最近的任务状态"],
        keywords=["进度", "状态", "跑完", "结果", "status"],
        handler=_run_status,
        label="运行状态",
        icon="chart",
    )
)
register(
    Skill(
        name="list_pipelines",
        description="列出平台当前可调用的取数任务",
        examples=["有哪些取数任务", "能抓哪些数据"],
        keywords=["有哪些", "列表", "哪些任务", "能抓", "任务列表"],
        handler=_list_pipelines,
        label="任务列表",
        icon="file",
    )
)
register(
    Skill(
        name="data_query",
        description="基于字段语义层查询业务数据并生成图表（只读）",
        examples=[
            "对比上个月和这个月巨量引擎的消耗，画个柱状图",
            "最近7天慧经营订单趋势",
            "巨量引擎消耗按计划排名",
        ],
        keywords=["对比", "趋势", "图表", "统计", "多少", "排名", "分析", "占比"],
        handler=_data_query,
        label="数据洞察",
        icon="chart",
        departments=("电商", "财务", "运营"),
    )
)
register(
    Skill(
        name="bi_summary",
        description="直接给出固定指标结论，并引导到 BI 看板下钻",
        examples=["今天巨量引擎的消耗怎么样？", "今天慧经营订单多少"],
        keywords=["怎么样", "消耗多少", "同比", "环比"],
        handler=_bi_summary,
        label="指标速览",
        icon="chart",
        departments=("电商", "财务", "运营"),
    )
)
register(
    Skill(
        name="daily_digest",
        description="汇总最近 24 小时抓取结果，生成日报摘要",
        examples=["生成昨日抓取日报", "昨天抓了多少数据"],
        keywords=["日报", "昨日抓取", "昨天抓了", "汇总报告"],
        handler=_daily_digest,
        label="抓取日报",
        icon="file",
        departments=("电商", "运营"),
    )
)
