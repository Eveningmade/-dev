"""运行看板：按「任务（接口取数管道）× 店铺（账号）× 日期」汇总运行情况。"""
from __future__ import annotations

import copy
import json
import math
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, selectinload

from ..deps import current_user, db_session, require_operator
from ..security import decrypt_json, encrypt_json
from ..models import Credential, Pipeline, Run, Schedule, User
from ..services import cookie_sink, login_service, pipeline_service, run_brief, runner, script_manager
from ._common import audit

router = APIRouter(prefix="/api/board", tags=["看板"])

LOGIN_HINTS = ("登录失效", "需要登录", "未登录", "cookie", "Cookie", "凭证", "401", "403")
# 任务行合并各店铺结果时的优先级：只要有一个店铺异常，整个任务当天就算异常
STATUS_ORDER = ("running", "login", "failed", "no_data", "partial", "success", "canceled")


def _label_of(ref: str) -> str:
    """账号标识 → 展示名：Cookie 存储表引用取子店铺名，其余原样。"""
    return run_brief.label_of(ref)


def _platforms_of(configured: list[str], platforms_map: dict[str, str]) -> list[str]:
    """管道用到的账号所属平台。

    与 pipeline_service.account_platforms 同口径，只是账号→平台已批量查好。
    """
    platforms: list[str] = []
    for account in configured:
        ref = cookie_sink.parse_ref(account)
        name = ref["platform_name"] if ref else platforms_map.get(account, "")
        name = str(name or "").strip()
        if name and name not in platforms:
            platforms.append(name)
    return platforms


class _BoardRun:
    """看板用的任务投影：只有标量字段 + 小摘要。

    绝不加载 runs.result / runs.params：这两列是几十 KB 的 JSON，
    几百个管道跑满十几天就是几百 MB，正是看板卡死的根因。
    """

    __slots__ = (
        "id", "pipeline_id", "pipeline_name", "status", "error", "trigger_type",
        "queued_at", "started_at", "finished_at", "duration_ms", "credential_name",
        "brief",
    )

    def __init__(self, row) -> None:
        (
            self.id, self.pipeline_id, self.pipeline_name, self.status, self.error,
            self.trigger_type, self.queued_at, self.started_at, self.finished_at,
            self.duration_ms, self.credential_name, brief,
        ) = row
        self.brief = brief if isinstance(brief, dict) else {}


def _account_ref(run) -> str:
    """任务运行时实际使用的账号标识（Cookie 存储表引用或平台账号名）。"""
    return str(_brief_of(run).get("account_ref") or "").strip()


def _account_label(run) -> str:
    """店铺 / 账号展示名：优先 Cookie 存储表的子店铺名。"""
    label = str(_brief_of(run).get("account_label") or "").strip()
    if label:
        return label
    ref = _account_ref(run)
    if ref:
        return _label_of(ref)
    return run.credential_name or run.pipeline_name or "默认账号"


def _sub_label(sub: Credential) -> str:
    """子账号（仓库）展示名，与管道运行接口的口径保持一致。"""
    extra = decrypt_json(sub.extra_enc) or {}
    return str(extra.get("warehouse") or sub.shop_name or sub.name or "").strip()


def _credential_maps(
    db: Session, names: set[str]
) -> tuple[dict[str, str], dict[str, list[tuple[str, str]]], dict[str, dict]]:
    """一次性查出「账号 → 平台」「父账号 → 仓库子账号」「账号 → 登录态」。

    原来每个管道的每个账号都单独查一次（几百个管道就是几百条 SQL），这里合并成两条。
    """
    names = {str(name or "").strip() for name in names if str(name or "").strip()}
    platforms: dict[str, str] = {}
    subs: dict[str, list[tuple[str, str]]] = {}
    logins: dict[str, dict] = {}
    if not names:
        return platforms, subs, logins
    for cred in db.query(Credential).filter(Credential.name.in_(names)).all():
        platforms[cred.name] = str(cred.platform or "")
        logins[cred.name] = {
            "id": cred.id,
            "status": str(cred.login_status or "unknown"),
            "shop_name": str(cred.shop_name or ""),
        }
    parents = (
        db.query(Credential)
        .options(selectinload(Credential.subs))
        .filter(Credential.is_sub.isnot(True), Credential.name.in_(names))
        .all()
    )
    for parent in parents:
        items: list[tuple[str, str]] = []
        for sub in (parent.subs or []):
            if not sub.enabled:
                continue
            items.append((str(sub.name or "").strip(), _sub_label(sub)))
            logins.setdefault(str(sub.name or "").strip(), {
                "id": sub.id,
                "status": str(sub.login_status or "unknown"),
                "shop_name": str(sub.shop_name or ""),
            })
        subs[parent.name] = items
    return platforms, subs, logins


def _brief_of(run) -> dict:
    """取运行摘要：看板投影用 .brief，ORM 任务用 result_brief；老记录现场算一次。"""
    brief = getattr(run, "brief", None)
    if isinstance(brief, dict) and brief:
        return brief
    brief = getattr(run, "result_brief", None)
    if isinstance(brief, dict) and brief:
        return brief
    params = getattr(run, "params", None)
    result = getattr(run, "result", None)
    if params is None and result is None:
        return {}
    return run_brief.build_brief(
        params, result, getattr(run, "credential_name", "") or "",
        getattr(run, "pipeline_name", "") or "",
    )


def _configured_accounts(
    configured: list[str], subs_map: dict[str, list[tuple[str, str]]]
) -> tuple[set[str], set[str]]:
    """接口里已配置的账号 →（账号标识集合, 展示名集合）。

    平台账号下开了「仓库子账号」的，运行时会按仓库拆成多个任务，任务里记录
    的是子账号名，所以子账号同样算作「已配置」。
    """
    refs: set[str] = set()
    labels: set[str] = set()
    for raw in configured:
        ref = str(raw or "").strip()
        if not ref:
            continue
        refs.add(ref)
        labels.add(_label_of(ref))
        if ref.startswith("cookie_store|"):
            continue
        for name, label in subs_map.get(ref, ()):
            if name:
                refs.add(name)
            if label:
                labels.add(label)
    return refs, labels


def _ingest_empty(run: _BoardRun, allow_empty: bool = False) -> bool:
    """运行成功但一行都没入库 —— 按异常算。

    常见原因：字段映射对不上、接口结构变了、账号没数据。
    只统计真正要入库的任务（配置了目标表 / 在线表），试运行不算；
    管道勾选了「允许入库 0 行」时也不算（休息日这类本来就无数据）。
    """
    if allow_empty:
        return False
    brief = _brief_of(run)
    if not brief.get("has_result") or brief.get("dry_run"):
        return False
    if brief.get("target_table"):
        return int(brief.get("written") or 0) <= 0
    if brief.get("online_table"):
        return int(brief.get("online_written") or 0) <= 0
    fetched = int(brief.get("fetched") or 0)
    extracted = int(brief.get("extracted") or 0)
    return fetched > 0 and extracted <= 0


def _ingest_brief(run) -> dict:
    brief = _brief_of(run)
    if not brief.get("has_result"):
        return {}
    return {
        name: brief[name]
        for name in ("fetched", "extracted", "written")
        if brief.get(name) is not None
    }


def _effective_runs(runs: list[_BoardRun]) -> list[_BoardRun]:
    """去掉手动取消的那些：取消不代表当天没跑成。"""
    return [run for run in runs if (run.status or "").lower() != "canceled"]


def _cell_status(runs: list[_BoardRun], allow_empty: bool = False) -> str:
    """同一天可能跑多次：以「最后一次有效运行」为准。

    定时任务每次都按当天参数运行，前面失败、后面重跑成功说明数据已经补齐，
    应该算正常，而不是一直挂着「部分成功」。
    """
    effective = _effective_runs(runs)
    if not effective:
        return "canceled" if runs else ""
    latest = max(effective, key=lambda run: run.id or 0)
    status = (latest.status or "").lower()
    if status in ("queued", "running"):
        return "running"
    if status == "success":
        return "no_data" if _ingest_empty(latest, allow_empty) else "success"
    if status == "warning":
        # 抓取不完整：按「部分成功」出黄灯，点开能看到接口总数与实际抓取数
        return "partial"
    if status in ("failed", "timeout"):
        error = (latest.error or "") + str(_brief_of(latest).get("error") or "")
        return "login" if any(hint in error for hint in LOGIN_HINTS) else "failed"
    return status or ""


def _failed_before(runs: list[_BoardRun]) -> int:
    """最后一次成功之前失败过几次（用于标记「失败后重试成功」）。"""
    effective = _effective_runs(runs)
    if not effective:
        return 0
    latest = max(effective, key=lambda run: run.id or 0)
    if (latest.status or "").lower() != "success":
        return 0
    return sum(
        1 for run in effective
        if run is not latest and (run.status or "").lower() in ("failed", "timeout")
    )


def _merge_status(statuses: list[str]) -> str:
    """把任务下各店铺当天的状态合成任务级状态：任一店铺异常 → 任务异常。"""
    flags = {status for status in statuses if status}
    for status in STATUS_ORDER:
        if status in flags:
            return status
    return ""


def _run_day(run: _BoardRun):
    """任务归属的业务日期：补录任务按补录那一天算，其余按实际开始/排队日期。

    按月补录的任务锚在该月 1 号（看板是「任务 × 日期」网格，一个月只能占一个格子）。
    """
    brief = _brief_of(run)
    backfill = str(brief.get("business_date") or "").strip()
    if backfill:
        try:
            return datetime.strptime(backfill[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    month = str(brief.get("business_month") or "").strip()
    if month:
        try:
            return datetime.strptime(month[:7] + "-01", "%Y-%m-%d").date()
        except ValueError:
            pass
    stamp = run.started_at or run.queued_at or run.finished_at
    return stamp.date() if stamp else None


def _run_days(run: _BoardRun) -> list[date]:
    """这次运行覆盖了哪些业务日期。

    普通任务一天一个 run；按日期区间抓取的任务一次跑几十天，会把业务日期列表
    记在摘要里，看板据此把这一条铺到区间内的每一天。
    """
    days: list[date] = []
    for text in (_brief_of(run).get("business_dates") or []):
        try:
            days.append(datetime.strptime(str(text)[:10], "%Y-%m-%d").date())
        except ValueError:
            continue
    if days:
        return days
    day = _run_day(run)
    return [day] if day else []


def _run_business_month(run: _BoardRun) -> str:
    """月度管道这次运行实际入库的业务月份（配置用 {{last_month}} 时 = 运行月的上一个月）。"""
    month = str(_brief_of(run).get("business_month") or "").strip()[:7]
    if month:
        return month
    day = _run_day(run)
    if not day:
        return ""
    return (day.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _uses_last_month(config: dict) -> bool:
    """管道配置里是否用 {{last_month}} 取数（月度报表：每天跑上月数据）。"""
    try:
        return "{{last_month" in json.dumps(config, ensure_ascii=False)
    except (TypeError, ValueError):
        return False


def _run_brief(run: Run) -> dict:
    """单元格里带上当天这批任务，界面可以直接列出来挑着看日志。"""
    stamp = run.started_at or run.queued_at or run.finished_at
    return {
        "id": run.id,
        "status": (run.status or "").lower(),
        "trigger_type": run.trigger_type or "",
        "started_at": stamp.strftime("%m-%d %H:%M") if stamp else "",
        "error": (run.error or "")[:120],
        **_ingest_brief(run),
    }


def _cell_payload(day_runs: list[Run], allow_empty: bool = False) -> dict:
    """一天的格子：状态 + 最新那条任务。

    历史数据只看最新一次结果（前面失败、后面重跑成功就是正常），
    所以点开格子也只展示最后那次运行的日志。
    """
    ordered = sorted(day_runs, key=lambda run: (run.id or 0))
    effective = _effective_runs(ordered)
    latest = (effective or ordered or [None])[-1]
    brief = _run_brief(latest) if latest else {}
    status = _cell_status(day_runs, allow_empty)
    detail = (latest.error or "")[:180] if latest else ""
    if status == "no_data" and brief:
        detail = "抓取 %d 条 / 提取 %d 条 / 入库 %d 行" % (
            brief.get("fetched", 0), brief.get("extracted", 0), brief.get("written", 0))
    elif latest and _brief_of(latest).get("complete") is False:
        latest_brief = _brief_of(latest)
        detail = "抓取不完整：接口总数 %s 条，实际抓取 %s 条" % (
            latest_brief.get("expected") if latest_brief.get("expected") is not None else "-",
            latest_brief.get("fetched") or 0,
        )
    return {
        "status": status,
        "count": len(day_runs),
        "run_id": latest.id if latest else None,
        "error": detail,
        "recovered": _failed_before(day_runs),
        "runs": [_run_brief(run) for run in ([latest] if latest else [])],
    }


def _status_totals(groups: list[dict]) -> dict:
    """汇总按「任务 × 天」统计：收起店铺时看到的数字与方块一致。"""
    totals = {"success": 0, "partial": 0, "failed": 0, "login": 0, "no_data": 0,
              "running": 0, "empty": 0}
    for group in groups:
        for status in (group.get("day_status") or {}).values():
            key = status or "empty"
            totals[key] = totals.get(key, 0) + 1
    return totals


_BOARD_COLUMNS = (
    Run.id, Run.pipeline_id, Run.pipeline_name, Run.status, Run.error,
    Run.trigger_type, Run.queued_at, Run.started_at, Run.finished_at,
    Run.duration_ms, Run.credential_name, Run.result_brief,
)


def _ensure_briefs(db: Session, runs: list[_BoardRun]) -> None:
    """老记录还没有摘要：只对这几个 id 读一次大字段，算完写回，之后永久加速。"""
    missing = [run.id for run in runs if not run.brief]
    if not missing:
        return
    updated: dict[int, dict] = {}
    for start in range(0, len(missing), 500):
        chunk = missing[start:start + 500]
        rows = (
            db.query(Run.id, Run.params, Run.result, Run.credential_name, Run.pipeline_name)
            .filter(Run.id.in_(chunk))
            .all()
        )
        for run_id, params, result, credential_name, pipeline_name in rows:
            updated[run_id] = run_brief.build_brief(
                params, result, credential_name or "", pipeline_name or ""
            )
    if not updated:
        return
    db.execute(update(Run), [{"id": key, "result_brief": value} for key, value in updated.items()])
    db.commit()
    for run in runs:
        if run.id in updated:
            run.brief = updated[run.id]


def _load_board_runs(
    db: Session,
    day_since: datetime,
    month_since: datetime,
    daily_ids: list[int],
    monthly_ids: list[int],
) -> list[_BoardRun]:
    """只取标量列 + 小摘要，不碰 result / params 两个大 JSON。"""
    conditions = []
    if daily_ids:
        conditions.append(and_(
            Run.pipeline_id.in_(daily_ids),
            or_(Run.queued_at >= day_since, Run.started_at >= day_since),
        ))
    if monthly_ids:
        conditions.append(and_(
            Run.pipeline_id.in_(monthly_ids),
            or_(Run.queued_at >= month_since, Run.started_at >= month_since),
        ))
    if not conditions:
        return []
    stmt = select(*_BOARD_COLUMNS).where(or_(*conditions)).order_by(Run.id.desc())
    runs = [_BoardRun(row) for row in db.execute(stmt).all()]
    _ensure_briefs(db, runs)
    return runs


_DATE_VAR_HINTS = ("{{date", "{{today", "{{yesterday", "{{yyyymmdd", "{{day")


def _supports_date_range(config: dict) -> bool:
    """能不能用 paging.mode=date 一次跑完一个日期区间。

    - 已经是按天抓取的管道：直接可以；
    - 按页抓取但请求里用了日期变量（{{date_slash}} 等）：可以临时切成按天模式；
    - 请求里没有日期变量（日期写死在参数里）：只能一天一个任务。
    """
    paging = config.get("paging") or {}
    mode = str(paging.get("mode") or "").lower()
    if mode == "date":
        return True
    if mode != "page":
        return False
    request = config.get("request") or {}
    text = json.dumps(
        {key: request.get(key) for key in ("url", "params", "body")}, ensure_ascii=False, default=str
    )
    return any(hint in text for hint in _DATE_VAR_HINTS)


def _short_reason(text: str) -> str:
    """从整段报错里挑出人看得懂的那一行（traceback 最后一行通常是异常信息）。"""
    content = str(text or "").strip()
    if not content:
        return ""
    for line in reversed(content.splitlines()):
        line = line.strip()
        if line and not line.startswith(("File ", "Traceback", "at ")):
            return line[:160]
    return content[-160:]


def _date_ranges(days: list[date]) -> list[tuple[date, date]]:
    """把日期列表合并成连续区间，补录时一段只生成一个任务。"""
    ranges: list[tuple[date, date]] = []
    for day in sorted(set(days)):
        if ranges and (day - ranges[-1][1]).days == 1:
            ranges[-1] = (ranges[-1][0], day)
        else:
            ranges.append((day, day))
    return ranges


def _slice(items: list, page: int, size: int) -> tuple[int, int, list]:
    """按页切片，并把越界页码夹到最后一页（删管道后不会出现空白页）。"""
    pages = max(1, math.ceil(len(items) / size))
    page = min(max(1, page), pages)
    start = (page - 1) * size
    return page, pages, items[start:start + size]


@router.get("/runs")
def board_runs(
    days: int = Query(14, ge=1, le=60),
    months: int = Query(24, ge=1, le=60),
    platform: str = Query("", description="按平台筛选（留空=全部）"),
    day_page: int = Query(1, ge=1, description="按天任务第几页"),
    month_page: int = Query(1, ge=1, description="按月任务第几页"),
    page_size: int = Query(10, ge=1, le=50, description="每页任务数"),
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    """看板数据：按天任务看最近 N 天，月度任务看最近 M 个月。

    月度任务（配置里用 {{last_month}} 取数，如慧经营-商品利润分析）一个月只跑一次，
    按天铺开没有意义，所以单独按「业务月份」归格；其余任务仍按天。
    """
    today = date.today()
    day_list = [today - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    first_of_month = today.replace(day=1)
    month_list = []
    for offset in range(months - 1, -1, -1):
        year = first_of_month.year + (first_of_month.month - 1 - offset) // 12
        month_no = (first_of_month.month - 1 - offset) % 12 + 1
        month_list.append(date(year, month_no, 1))
    day_keys = [day.isoformat() for day in day_list]
    month_keys = [m.strftime("%Y-%m") for m in month_list]
    day_since = datetime.combine(day_list[0], datetime.min.time())
    month_since = datetime.combine(month_list[0], datetime.min.time())

    # 回收站里的管道不进看板
    pipelines = db.query(Pipeline).filter(Pipeline.deleted_at.is_(None)).order_by(Pipeline.id).all()
    pipeline_map = {p.id: p for p in pipelines}
    configs: dict[int, dict] = {}
    configured_map: dict[int, list[str]] = {}
    for pipeline in pipelines:
        config = pipeline_service.merge_config(None, pipeline.config)
        configs[pipeline.id] = config
        configured_map[pipeline.id] = pipeline_service.pipeline_accounts(config)
    # 所有管道用到的账号一次查完（否则几百个管道就是几百条 credential 查询）
    account_names = {name for names in configured_map.values() for name in names}
    platforms_map, subs_map, login_info = _credential_maps(db, account_names)
    # 接口里配置的账号就是看板的账号白名单：没配置的店铺即便有历史运行记录也不展示
    pipeline_meta: dict[int, dict] = {}
    for pipeline in pipelines:
        config = configs[pipeline.id]
        configured = configured_map[pipeline.id]
        refs, account_labels = _configured_accounts(configured, subs_map)
        pipeline_meta[pipeline.id] = {
            "config": config,
            "configured": configured,
            "labels": [_label_of(ref) for ref in configured],
            "refs": refs,
            "account_labels": account_labels,
            "mode": "month" if _uses_last_month(config) else "day",
            "platforms": _platforms_of(configured, platforms_map),
        }

    # 管道 → 定时任务（用于标记「不定时 / 已停用」）
    scheduled: dict[int, str] = {}
    for schedule in db.query(Schedule).all():
        ids = [pid for pid in (schedule.pipeline_ids or []) if pid]
        if not ids and schedule.pipeline_id:
            ids = [schedule.pipeline_id]
        for pid in ids:
            if schedule.enabled:
                scheduled[pid] = schedule.name
            else:
                scheduled.setdefault(pid, "")

    # 按天 / 按月分窗：月度管道只看月份窗口，日更管道只看最近几天，
    # 不必为了月报表去扫两年的全部运行记录
    daily_ids = [pid for pid, meta in pipeline_meta.items() if meta["mode"] == "day"]
    monthly_ids = [pid for pid, meta in pipeline_meta.items() if meta["mode"] == "month"]
    runs = _load_board_runs(db, day_since, month_since, daily_ids, monthly_ids)

    # 结构：pipeline_id -> account -> [runs]（先收集，再按任务口径归到「天」或「月」）
    collected: dict[int, dict[str, list[Run]]] = {}
    names: dict[int, str] = {}
    for run in runs:
        if not run.pipeline_id:
            continue
        meta = pipeline_meta.get(run.pipeline_id)
        if not meta:
            continue
        account = _account_label(run)
        # 接口里配置了账号的，只保留这些账号（含仓库子账号）的运行结果
        if meta["configured"]:
            ref = _account_ref(run)
            if not (ref and ref in meta["refs"]) and account not in meta["account_labels"]:
                continue
        names.setdefault(run.pipeline_id, run.pipeline_name or "")
        collected.setdefault(run.pipeline_id, {}).setdefault(account, []).append(run)

    def build_rows(by_account, account_names, monthly, allow_empty):
        """按任务口径把 run 分进格子：按天的用运行日期，按月的用业务月份。"""
        col_keys = month_keys if monthly else day_keys
        allowed = set(col_keys)

        def keys_of(run):
            if monthly:
                month = _run_business_month(run)
                return [month] if month else []
            return [day.isoformat() for day in _run_days(run)]

        rows = []
        account_status: dict[str, dict[str, str]] = {}
        for account in account_names:
            grouped: dict[str, list[Run]] = {}
            for run in by_account.get(account, []):
                for key in keys_of(run):
                    if key and key in allowed:
                        grouped.setdefault(key, []).append(run)
            cells = {}
            statuses = {}
            for key in col_keys:
                cell_runs = grouped.get(key, [])
                statuses[key] = _cell_status(cell_runs, allow_empty)
                cells[key] = _cell_payload(cell_runs, allow_empty)
            account_status[account] = statuses
            ok = sum(1 for s in statuses.values() if s in ("success", "partial"))
            rows.append({
                "account": account,
                "cells": cells,
                "ok_days": ok,
                "rate": round(ok / len(col_keys) * 100) if col_keys else 0,
            })
        # 任务行：把各店铺同一格的状态合并，任一店铺异常 → 任务那格算异常
        merged = {key: _merge_status([st[key] for st in account_status.values()]) for key in col_keys}
        ok_days = sum(1 for s in merged.values() if s == "success")
        return rows, merged, ok_days, len(col_keys)

    groups = []
    for pid, by_account in collected.items():
        pipeline = pipeline_map.get(pid)
        meta = pipeline_meta.get(pid) or {}
        config = meta.get("config") or {}
        platforms = meta.get("platforms") or []
        monthly = _uses_last_month(config)
        # 行顺序以接口配置的账号为准，多出来的（如仓库子账号）排在后面
        account_names = [label for label in (meta.get("labels") or []) if label]
        for label in by_account.keys():
            if label not in account_names:
                account_names.append(label)
        allow_empty = bool((config.get("db") or {}).get("allow_empty"))
        rows, day_status, ok_days, base = build_rows(by_account, account_names, monthly, allow_empty)
        groups.append({
            "pipeline_id": pid,
            "name": (pipeline.name if pipeline else "") or names.get(pid) or f"管道 #{pid}",
            "platform": "、".join(platforms) if platforms else "",
            "enabled": bool(pipeline.enabled) if pipeline else False,
            "schedule_name": scheduled.get(pid, ""),
            "scheduled": pid in scheduled and bool(scheduled.get(pid)),
            "mode": "month" if monthly else "day",
            "accounts": rows,
            "day_status": day_status,
            "ok_days": ok_days,
            "rate": round(ok_days / base * 100) if base else 0,
        })

    # 有配置但窗口内没跑过的管道也列出来，方便一眼看出漏跑 / 没定时
    listed = {group["pipeline_id"] for group in groups}
    for pipeline in pipelines:
        if pipeline.id in listed:
            continue
        meta = pipeline_meta.get(pipeline.id) or {}
        configured = meta.get("configured") or []
        if not configured:
            continue
        config = meta.get("config") or {}
        platforms = meta.get("platforms") or []
        monthly = _uses_last_month(config)
        rows, day_status, ok_days, _base = build_rows({}, meta.get("labels") or [], monthly, False)
        groups.append({
            "pipeline_id": pipeline.id,
            "name": pipeline.name,
            "platform": "、".join(platforms) if platforms else "",
            "enabled": bool(pipeline.enabled),
            "schedule_name": scheduled.get(pipeline.id, ""),
            "scheduled": bool(scheduled.get(pipeline.id)),
            "mode": "month" if monthly else "day",
            "accounts": rows,
            "day_status": day_status,
            "ok_days": ok_days,
            "rate": 0,
        })

    groups.sort(key=lambda g: (-g["rate"], g["name"]))

    # 登录失效清单：最近运行里出现「需登录」格子的店铺 + 账号库里标了失效的账号
    login_accounts: list[dict] = []
    seen_login: set[str] = set()

    def add_login_account(name: str, credential_id: int, status: str, detail: str = "") -> None:
        key = name or str(credential_id)
        if not key or key in seen_login:
            return
        seen_login.add(key)
        login_accounts.append({
            "credential_id": credential_id,
            "name": name,
            "status": status,
            "status_text": "登录失效" if status == "invalid" else "登录态不完整",
            "detail": _short_reason(detail),
        })

    for group in groups:
        for row in group.get("accounts") or []:
            cells = (row.get("cells") or {}).values()
            login_cells = [cell for cell in cells if cell.get("status") == "login"]
            if not login_cells:
                continue
            detail = next((cell.get("error") or "" for cell in login_cells if cell.get("error")), "")
            info = login_info.get(row.get("account")) or {}
            add_login_account(str(row.get("account") or ""), int(info.get("id") or 0), "invalid", detail)

    for meta in pipeline_meta.values():
        for ref in meta["configured"]:
            text = str(ref or "").strip()
            name = text.split("|")[-1] if text.startswith("cookie_store|") else text
            info = login_info.get(name) or {}
            status = str(info.get("status") or "").lower()
            if status in ("invalid", "partial"):
                add_login_account(name, int(info.get("id") or 0), status)

    # 平台下拉选项取自全部任务，不受当前筛选影响
    platforms: list[str] = []
    for group in groups:
        for name in (group["platform"] or "").split("、"):
            name = name.strip()
            if name and name not in platforms:
                platforms.append(name)
    if platform:
        groups = [g for g in groups if platform in (g["platform"] or "").split("、")]

    def section(group_list):
        t = _status_totals(group_list)
        base = [g for g in group_list if g["scheduled"]] or group_list
        rate = round(sum(g["rate"] for g in base) / len(base)) if base else 0
        return {
            "rate": rate,
            "success": t["success"],
            "partial": t["partial"],
            "failed": t["failed"],
            "login": t["login"],
            "no_data": t["no_data"],
            "running": t["running"],
            "empty": t["empty"],
            "abnormal": t["failed"] + t["login"] + t["partial"] + t["no_data"],
            "groups": len(group_list),
            "scheduled": sum(1 for g in group_list if g["scheduled"]),
        }

    day_groups = [g for g in groups if g.get("mode") != "month"]
    month_groups = [g for g in groups if g.get("mode") == "month"]
    totals = _status_totals(groups)
    summary = section(groups)
    # 分页只切列表：上面的完整率、成功/异常计数、平台选项都基于全量，翻页不会变化
    day_page_no, day_pages, day_slice = _slice(day_groups, day_page, page_size)
    month_page_no, month_pages, month_slice = _slice(month_groups, month_page, page_size)
    return {
        "days": [
            {"date": day.isoformat(), "weekday": "一二三四五六日"[day.weekday()], "today": day == today}
            for day in day_list
        ],
        # 月度任务的列（业务月份），与 days 并列返回，前端按任务口径各用各的
        "months": [
            {
                "month": m.strftime("%Y-%m"),
                "label": "%d月" % m.month,
                "year": m.year,
                "current": m.year == today.year and m.month == today.month,
            }
            for m in month_list
        ],
        # 只返回当页：按天当页在前、按月当页在后，前端仍按 mode 拆表
        "groups": day_slice + month_slice,
        # 分页元信息（total 是全量条数，不是当页条数）
        "day_page": {
            "page": day_page_no,
            "pages": day_pages,
            "total": len(day_groups),
            "page_size": page_size,
        },
        "month_page": {
            "page": month_page_no,
            "pages": month_pages,
            "total": len(month_groups),
            "page_size": page_size,
        },
        "platforms": sorted(platforms),
        "platform": platform,
        # 登录失效的账号：看板顶部横幅 + 一键重新登录
        "login_accounts": login_accounts,
        "summary": summary,
        "summary_day": section(day_groups),
        "summary_month": section(month_groups),
        "counts": {
            "day": len(day_groups),
            "month": len(month_groups),
            "success": totals["success"],
        },
    }

@router.post("/relogin")
def relogin_accounts(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """看板一键重新登录：按平台登录链路把失效账号重跑一遍。"""
    ids = [int(str(value)) for value in (payload.get("credential_ids") or []) if str(value).isdigit()]
    if not ids:
        raise HTTPException(400, "请选择要重新登录的账号")
    credentials = db.query(Credential).filter(Credential.id.in_(ids)).all()
    if not credentials:
        raise HTTPException(404, "账号不存在")
    result = login_service.batch_runs(
        db, credentials, "login", triggered_by=f"看板重新登录：{user.username}"
    )
    if result.get("created"):
        runner.local_executor.notify_new_task()
    audit(
        db, request, user.username, "看板重新登录",
        f"{len(result.get('created') or [])} 个账号",
        "、".join(str(item.get("name") or "") for item in result.get("created") or [])[:200],
    )
    return result


@router.post("/runs/{run_id}/retry")
def retry_board_run(
    run_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """看板里直接重试：沿用原任务当天、原店铺的参数，只补这一个任务。"""
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "任务不存在")
    if not run.pipeline_id:
        raise HTTPException(400, "只有接口取数任务支持在看板里重试")
    pipeline = db.get(Pipeline, run.pipeline_id)
    if not pipeline:
        raise HTTPException(400, "取数管道已删除，无法重试")
    if not pipeline.enabled:
        raise HTTPException(400, "取数管道已停用")
    config = copy.deepcopy((run.params or {}).get("_pipeline") or {})
    if not config:
        raise HTTPException(400, "原任务没有保存管道配置，无法重试")
    # 重试只补这一个店铺：无论如何都不能再清整表，否则会把别的店铺数据清掉
    config.setdefault("db", {})["truncate_before"] = False
    try:
        new_run = pipeline_service.create_run(
            db, pipeline, config=config,
            triggered_by=user.username, trigger_type="retry",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "看板重试任务", f"run#{run_id} -> run#{new_run.id}")
    return {
        "id": new_run.id,
        "pipeline_id": new_run.pipeline_id,
        "status": new_run.status,
        "batch_id": new_run.batch_id,
        "trigger_type": new_run.trigger_type,
    }

def _account_ref_map(config: dict) -> dict[str, str]:
    """看板上的店铺名 -> 管道配置里的账号引用。"""
    refs = {}
    for ref in pipeline_service.pipeline_accounts(config):
        label = ref.split("|")[-1] if ref.startswith("cookie_store|") else ref
        if label:
            refs[label] = ref
    return refs


@router.post("/runs/backfill")
def backfill_runs(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """补录缺失数据（支持批量）。

    三种用法：
    - 单个格子：{pipeline_id, accounts:[店铺], dates:[日期]}
    - 按日期批量：{pipeline_ids:[...], start_date, end_date, include_failed, dry_run}
    - 按月批量：{pipeline_ids:[...], period:"month", month:"2026-09", include_failed, dry_run}
      月度任务（配置里用 {{last_month}} 取数，如「慧经营-商品利润分析」）整月只跑一次；
      按天抓取的任务自动展开成该月的每一天。
    已经成功的日期一律跳过，避免重复抓取；失败日期默认也跳过，勾选后才重跑。
    """
    raw_ids = payload.get("pipeline_ids")
    ids: list[int] = []
    if isinstance(raw_ids, list):
        for value in raw_ids:
            text = str(value).strip()
            if text.isdigit():
                ids.append(int(text))
    if not ids and str(payload.get("pipeline_id") or "").strip().isdigit():
        ids.append(int(payload["pipeline_id"]))
    if not ids:
        raise HTTPException(400, "请选择要补录的接口取数任务")

    pipelines: list[Pipeline] = []
    for pid in dict.fromkeys(ids):
        pipeline = db.get(Pipeline, pid)
        if not pipeline:
            raise HTTPException(400, f"取数管道 #{pid} 不存在")
        pipelines.append(pipeline)

    def parse_day(value) -> date | None:
        text = str(value or "").strip()[:10]
        if not text:
            return None
        try:
            return datetime.strptime(text, "%Y-%m-%d").date()
        except ValueError:
            return None

    def parse_month(value) -> date | None:
        text = str(value or "").strip()[:7]
        if not text:
            return None
        try:
            return datetime.strptime(text + "-01", "%Y-%m-%d").date()
        except ValueError:
            return None

    today = date.today()
    period = "month" if str(payload.get("period") or "").strip().lower() == "month" else "date"
    month_label = ""
    days: list[date] = []
    if period == "month":
        month_first = parse_month(payload.get("month"))
        if month_first is None:
            raise HTTPException(400, "请选择要补录的月份（YYYY-MM）")
        if month_first > today:
            raise HTTPException(400, "不能补录未来月份")
        month_label = month_first.strftime("%Y-%m")
        month_last = (month_first.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        if month_last > today:  # 补当月时只到今天就够了
            month_last = today
        days = [month_first + timedelta(days=offset)
                for offset in range((month_last - month_first).days + 1)]
    else:
        for value in payload.get("dates") or []:
            day = parse_day(value)
            if day and day <= today and day not in days:
                days.append(day)
        if not days:
            end = parse_day(payload.get("end_date")) or today
            start = parse_day(payload.get("start_date")) or (end - timedelta(days=13))
            if start > end:
                start, end = end, start
            if end > today:
                end = today
            if (end - start).days > 92:
                raise HTTPException(400, "补录范围太大（最多 92 天），请缩小日期区间")
            days = [start + timedelta(days=offset) for offset in range((end - start).days + 1)]
        days = sorted(set(days))
    if not days:
        raise HTTPException(400, "请选择要补录的日期（不能是未来日期）")

    include_failed = bool(payload.get("include_failed"))
    dry_run = bool(payload.get("dry_run"))
    wanted = [str(item).strip() for item in (payload.get("accounts") or []) if str(item).strip()]

    created: list[dict] = []
    planned: list[dict] = []
    skipped: list[dict] = []
    since = datetime.combine(days[0], datetime.min.time())

    for pipeline in pipelines:
        if not pipeline.enabled:
            skipped.append({
                "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                "account": "", "date": "", "reason": "管道已停用",
            })
            continue
        config = pipeline_service.merge_config(None, pipeline.config)
        refs = _account_ref_map(config)
        labels = [item for item in (wanted or list(refs.keys())) if item in refs]
        if not labels:
            continue

        # 月度任务（配置取 {{last_month}}）按月补录时整月一次运行就够，别的任务仍按天展开
        mode = str((config.get("paging") or {}).get("mode") or "").lower()
        monthly = period == "month" and mode != "date"
        track_month = monthly and _uses_last_month(config)

        # 已成功的日期直接跳过；failed 只在勾选「连失败一起补」时才重跑
        existing: dict[tuple[str, str], str] = {}
        existing_month: dict[tuple[str, str], str] = {}
        for run in (
            db.query(Run)
            .filter(Run.pipeline_id == pipeline.id)
            .filter((Run.queued_at >= since) | (Run.started_at >= since))
            .all()
        ):
            run_days = _run_days(run)
            status = (run.status or "").lower()
            if not run_days or status not in ("success", "warning", "queued", "running", "failed", "timeout"):
                continue
            # 成功但一行没入库 → 视同没补上，补录时要重新跑
            if status == "success" and _ingest_empty(run, bool((config.get("db") or {}).get("allow_empty"))):
                status = "no_data"
            if track_month:
                month_key = (_account_label(run), _run_business_month(run))
                if month_key[1] and existing_month.get(month_key) != "success":
                    existing_month[month_key] = status
            # 一次区间任务可能覆盖多天，逐天记录，避免把已成功的日期又补一遍
            for day in run_days:
                key = (_account_label(run), day.isoformat())
                if existing.get(key) == "success":
                    continue
                existing[key] = status

        if monthly:
            for label in labels:
                key = (label, month_label)
                status = existing_month.get(key)
                reason = ""
                if status == "success":
                    reason = "该月已成功"
                elif status in ("queued", "running"):
                    reason = "该月正在排队/运行"
                elif status in ("failed", "timeout", "warning") and not include_failed:
                    reason = "该月已有失败记录（勾选「连失败日期一起补」可重跑）"
                item = {
                    "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                    "account": label, "date": days[0].isoformat(), "month": month_label,
                }
                if reason:
                    skipped.append({
                        "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                        "account": label, "date": month_label, "reason": reason,
                    })
                    continue
                if dry_run:
                    planned.append(item)
                    existing_month[key] = "queued"
                    continue
                sub = copy.deepcopy(config)
                request_cfg = sub.setdefault("request", {})
                request_cfg["account"] = refs[label]
                request_cfg.pop("accounts", None)
                sub["_account_index"] = 0
                sub["_account_total"] = 1
                sub["_backfill_month"] = month_label
                # 按月补录同样不能清表（月度任务靠 delete_before 按业务日期覆盖）
                sub.setdefault("db", {})["truncate_before"] = False
                try:
                    run = pipeline_service.create_run(
                        db, pipeline, config=sub,
                        triggered_by=f"看板补录：{user.username}", trigger_type="manual",
                    )
                except ValueError as exc:
                    skipped.append({
                        "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                        "account": label, "date": month_label, "reason": str(exc),
                    })
                    continue
                created.append({**item, "id": run.id})
                existing_month[key] = "queued"
            continue

        # 支持按天抓取的接口：一个账号 × 一段连续日期 = 1 个任务，
        # 不再 10 账号 × 30 天生成 300 个任务
        if _supports_date_range(config) and not _uses_last_month(config):
            for label in labels:
                pending: list[date] = []
                for day in days:
                    key = (label, day.isoformat())
                    status = existing.get(key)
                    if status == "success":
                        skipped.append({
                            "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                            "account": label, "date": key[1], "reason": "当天已成功",
                        })
                        continue
                    if status in ("queued", "running"):
                        skipped.append({
                            "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                            "account": label, "date": key[1], "reason": "当天正在排队/运行",
                        })
                        continue
                    if status in ("failed", "timeout", "warning") and not include_failed:
                        skipped.append({
                            "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                            "account": label, "date": key[1],
                            "reason": "当天已有失败记录（勾选「连失败日期一起补」可重跑）",
                        })
                        continue
                    pending.append(day)
                for start, end in _date_ranges(pending):
                    span = start.isoformat() if start == end else "%s ~ %s" % (
                        start.isoformat(), end.isoformat())
                    item = {
                        "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                        "account": label, "date": span,
                        "start_date": start.isoformat(), "end_date": end.isoformat(),
                        "days": (end - start).days + 1,
                    }
                    if dry_run:
                        planned.append(item)
                        continue
                    sub = copy.deepcopy(config)
                    request_cfg = sub.setdefault("request", {})
                    request_cfg["account"] = refs[label]
                    request_cfg.pop("accounts", None)
                    sub["_account_index"] = 0
                    sub["_account_total"] = 1
                    # 区间任务自己按天算业务日期，这里不能再钉死某一天
                    sub.pop("_backfill_date", None)
                    sub.setdefault("db", {})["truncate_before"] = False
                    paging = sub.setdefault("paging", {})
                    paging["mode"] = "date"
                    paging["date_start"] = start.isoformat()
                    paging["date_end"] = end.isoformat()
                    try:
                        run = pipeline_service.create_run(
                            db, pipeline, config=sub,
                            triggered_by=f"看板补录：{user.username}", trigger_type="manual",
                        )
                    except ValueError as exc:
                        skipped.append({
                            "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                            "account": label, "date": span, "reason": str(exc),
                        })
                        continue
                    created.append({**item, "id": run.id})
            continue

        for label in labels:
            for day in days:
                key = (label, day.isoformat())
                status = existing.get(key)
                reason = ""
                if status == "success":
                    reason = "当天已成功"
                elif status in ("queued", "running"):
                    reason = "当天正在排队/运行"
                elif status in ("failed", "timeout", "warning") and not include_failed:
                    reason = "当天已有失败记录（勾选「连失败日期一起补」可重跑）"
                if reason:
                    skipped.append({
                        "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                        "account": label, "date": key[1], "reason": reason,
                    })
                    continue
                item = {
                    "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                    "account": label, "date": key[1],
                }
                if dry_run:
                    planned.append(item)
                    existing[key] = "queued"
                    continue
                sub = copy.deepcopy(config)
                request_cfg = sub.setdefault("request", {})
                request_cfg["account"] = refs[label]
                request_cfg.pop("accounts", None)
                sub["_account_index"] = 0
                sub["_account_total"] = 1
                if _uses_last_month(config):
                    # 月度口径的任务不支持按日补：{{last_month}} 会按运行当天解析成「上月」，
                    # 补某一天时抓到的其实是上个月的数据，入库业务日期也会错位一个月。
                    # 这里改成按该日所在月份整月补录，保证取数与入库月份一致。
                    sub.pop("_backfill_date", None)
                    sub["_backfill_month"] = key[1][:7]
                else:
                    sub["_backfill_date"] = key[1]
                # 补录只补这一天，绝不能清表
                sub.setdefault("db", {})["truncate_before"] = False
                paging = sub.setdefault("paging", {})
                if (paging.get("mode") or "") == "date":
                    paging["date_start"] = key[1]
                    paging["date_end"] = key[1]
                try:
                    run = pipeline_service.create_run(
                        db, pipeline, config=sub,
                        triggered_by=f"看板补录：{user.username}", trigger_type="manual",
                    )
                except ValueError as exc:
                    skipped.append({
                        "pipeline_id": pipeline.id, "pipeline_name": pipeline.name,
                        "account": label, "date": key[1], "reason": str(exc),
                    })
                    continue
                created.append({**item, "id": run.id})
                existing[key] = "queued"

    if not dry_run:
        db.commit()
        if created:
            runner.local_executor.notify_new_task()
        audit(
            db, request, user.username, "看板补录",
            f"{len(pipelines)} 条任务",
            f"{len(created)} 个任务：" + "、".join(
                f"{item['date']}/{item['account']}" for item in created[:10]
            ),
        )
    return {
        "dry_run": dry_run,
        "period": period,
        "month": month_label,
        "created": created,
        "planned": planned,
        "skipped": skipped,
        "pipeline_count": len(pipelines),
        "summary": {
            "planned": len(planned) if dry_run else len(created),
            "created": len(created),
            "skipped": len(skipped),
        },
    }

WDK_KEYS = ("WDK_SECRET", "WDK_UA", "WDKSESSID", "X-XSRF-TOKEN")


def _account_ref_of(db: Session, pipeline_id, label: str) -> tuple[str, str, str]:
    """看板上的「店铺」→ 账号来源。

    返回 (label, 引用, 来源)：来源是 cookie（Cookie 存储表）或 credential（平台账号）。
    """
    pipeline = db.get(Pipeline, int(pipeline_id or 0))
    if not pipeline:
        raise HTTPException(404, "取数管道不存在")
    config = pipeline_service.merge_config(None, pipeline.config)
    wanted = str(label or "").strip()
    all_accounts = pipeline_service.pipeline_accounts(config)
    # 只把真正的 cookie_store|… 引用当成 Cookie 存储表来源，其它都是平台账号
    refs = {name: ref for name, ref in _account_ref_map(config).items()
            if cookie_sink.parse_ref(ref)}
    creds = [name for name in all_accounts if not cookie_sink.parse_ref(name)]
    if wanted and wanted in refs:
        return wanted, refs[wanted], "cookie"
    if not wanted:
        if refs:
            return next(iter(refs.items())) + ("cookie",)
        if creds:
            return creds[0], creds[0], "credential"
        raise HTTPException(400, "该管道没有配置账号")
    for name in creds:
        if name == wanted or name.split("-")[-1] == wanted:
            return wanted, name, "credential"
    if refs:
        raise HTTPException(404, f"管道里没有这个店铺：{wanted}")
    raise HTTPException(400, "该管道没有配置账号")


def _credential_cookies(db: Session, name: str) -> tuple[Credential, list[dict]]:
    credential = db.query(Credential).filter(Credential.name == name).first()
    if not credential:
        raise HTTPException(404, f"平台账号不存在：{name}")
    value = decrypt_json(credential.cookie_enc) or []
    return credential, (value if isinstance(value, list) else [])


@router.get("/accounts/wdk")
def wdk_state(
    pipeline_id: int = Query(0),
    account: str = Query(""),
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    """查看某个店铺的门户登录态现状（只返回有没有、长度，不返回值）。"""
    label, ref, kind = _account_ref_of(db, pipeline_id, account)
    if kind == "cookie":
        payload = script_manager.cookie_account_payload(db, ref)
        items = payload.get("cookies") or []
    else:
        _credential, items = _credential_cookies(db, ref)
    cookies = {c.get("name"): c.get("value") for c in items if isinstance(c, dict)}
    return {
        "account": label,
        "ref": ref,
        "source": kind,
        "cookie_count": len(cookies),
        "keys": {key: len(str(cookies.get(key) or "")) for key in WDK_KEYS},
    }


@router.post("/accounts/wdk")
def save_wdk(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """只更新门户登录态这几个键（WDK_SECRET / WDK_UA / WDKSESSID / X-XSRF-TOKEN）。

    直接改 Cookie 存储表里那一行，其它 Cookie 原样保留；避免整条覆盖时把别的键弄丢或漏更新。
    """
    label, ref, kind = _account_ref_of(
        db, payload.get("pipeline_id"), str(payload.get("account") or ""))
    values: dict[str, str] = {}
    raw_text = str(payload.get("cookie_text") or "").strip()
    if raw_text:
        for piece in raw_text.replace("\\n", ";").split(";"):
            piece = piece.strip()
            if "=" in piece:
                name, _, value = piece.partition("=")
                if name.strip() in WDK_KEYS and value.strip():
                    values[name.strip()] = value.strip()
    for key, value in (payload.get("values") or {}).items():
        name = str(key).strip()
        if name in WDK_KEYS and str(value or "").strip():
            values[name] = str(value).strip()
    if not values:
        raise HTTPException(400, "请填写要更新的 Cookie（至少一个）")
    if kind == "cookie":
        try:
            result = cookie_sink.update_cookie_keys(db, ref, values)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    else:
        from datetime import datetime

        credential, items = _credential_cookies(db, ref)
        if not items:
            raise HTTPException(400, "该平台账号还没有 Cookie，请先执行一次登录")
        updated = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("name") in values:
                item["value"] = values[item["name"]]
                updated.append(item["name"])
        missing = [key for key in values if key not in updated]
        for key in missing:
            items.append({"name": key, "value": values[key], "domain": "", "path": "/"})
            updated.append(key)
        credential.cookie_enc = encrypt_json(items)
        credential.cookie_count = len(items)
        credential.cookie_updated_at = datetime.now()
        db.commit()
        result = {
            "updated": sorted(set(updated)),
            "cookie_count": len(items),
            "rows": 1,
            "account": label,
        }
    audit(db, request, user.username, "更新门户登录态", label, "、".join(result["updated"]))
    result["account"] = label
    result["source"] = kind
    required = {"WDK_SECRET", "WDK_UA", "WDKSESSID"}
    if required.issubset(values):
        result["warning"] = ""
    elif set(values) == {"WDKSESSID"}:
        result["warning"] = "已只更新 WDKSESSID；若仍返回 500，再把 WDK_SECRET / WDK_UA 换成同一次登录的值"
    else:
        result["warning"] = (
            "只更新了部分键：如果仍然 500，请把 WDK_SECRET / WDK_UA / WDKSESSID 三个一起换成同一次登录的值")
    return result
