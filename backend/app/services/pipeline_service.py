"""接口取数管道编排：配置校验、参数构建、任务创建。

管道本身不直接执行，而是转换成一次「任务」交给内置脚本 `_builtin_pipeline`
在具备 `pipeline` 标签的节点上运行，从而复用日志、取消、超时、通知等能力。
"""
from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from ..models import Credential, DataSource, Pipeline, Run, Schedule, Script
from . import builtin_scripts, db_executor, runner
from .pipeline_source import PIPELINE_DEFAULT_CONFIG

PIPELINE_KIND = "pipeline"
# 回收站保留天数：删除的取数管道在这个天数内可以恢复，超时由定时任务彻底删除
RECYCLE_KEEP_DAYS = 7


def recycle_days_left(deleted_at, keep_days: int = RECYCLE_KEEP_DAYS) -> int:
    """回收站里还剩几天被彻底删除（至少 1，已到期为 0）。"""
    if not deleted_at:
        return 0
    left = keep_days - (datetime.now() - deleted_at).days
    return max(0, left)


def purge_expired_pipelines(db: Session, keep_days: int = RECYCLE_KEEP_DAYS) -> int:
    """彻底删除回收站里超过保留天数的管道（其定时任务随外键级联删除）。"""
    cutoff = datetime.now() - timedelta(days=keep_days)
    expired = (
        db.query(Pipeline)
        .filter(Pipeline.deleted_at.isnot(None), Pipeline.deleted_at < cutoff)
        .all()
    )
    if not expired:
        return 0
    for pipeline in expired:
        # pipeline_ids 是 JSON 列表，外键级联删不到，这里顺手把引用它的定时任务一并清掉
        for schedule in db.query(Schedule).all():
            ids = [str(x) for x in (schedule.pipeline_ids or [])]
            if str(pipeline.id) in ids:
                ids = [x for x in ids if x != str(pipeline.id)]
                schedule.pipeline_ids = [int(x) for x in ids if x.isdigit()]
                if not schedule.pipeline_ids and schedule.pipeline_id == pipeline.id:
                    db.delete(schedule)
                elif schedule.pipeline_id == pipeline.id:
                    schedule.pipeline_id = int(ids[0]) if ids else None
        db.delete(pipeline)
    db.commit()
    return len(expired)
TEMPLATES: list[dict] = [
    {
        "code": "page_json_orders",
        "name": "分页接口 → 字段映射入库（推荐）",
        "description": "按页码翻页请求，取 data.list 数组，只保留指定字段，按映射写入数据库",
        "config": {
            "request": {"method": "GET", "params": {"page": "{{page}}", "size": "{{page_size}}"}},
            "paging": {
                "mode": "page", "param": "page", "page_size_param": "size", "page_size": 50,
                "max_pages": 10, "stop_when_total": "data.total", "stop_when_empty": True, "delay": 0.5,
            },
            "extract": {"path": "data.list", "keys": [], "flatten": True},
            "db": {"enabled": True, "mode": "all", "batch_size": 500},
        },
    },
    {
        "code": "page_then_db",
        "name": "抓一页 → 处理 → 入库 → 下一页",
        "description": "逐页入库模式：适合数据量大、需要边抓边落库的场景（失败只影响当前页）",
        "config": {
            "request": {"method": "GET", "params": {"page": "{{page}}"}},
            "paging": {"mode": "page", "param": "page", "page_size": 0, "max_pages": 100, "delay": 0.3},
            "extract": {"path": "data.list", "flatten": True},
            "db": {"enabled": True, "mode": "page", "batch_size": 200},
            "output": {"save_raw": True, "save_result": True},
        },
    },
    {
        "code": "cursor_json_only",
        "name": "游标分页 + Python 处理（不入库）",
        "description": "用响应里的游标翻页，全部抓完后用 Python/pandas 处理，输出二维表与 CSV",
        "config": {
            "request": {"method": "POST", "body_type": "json", "body": {"cursor": "{{cursor}}", "limit": "{{page_size}}"}},
            "paging": {"mode": "cursor", "cursor_param": "cursor", "cursor_path": "data.next_cursor",
                       "page_size": 100, "max_pages": 50},
            "extract": {"path": "data.items", "flatten": True},
            "process": {"enabled": True, "timing": "all",
                        "code": "# rows 是全部页合并后的列表，df 是 pandas DataFrame（需安装 pandas）\n"
                                "# 示例：去重 + 金额转数字\n"
                                "# df['金额'] = df['金额'].astype(float)\n"
                                "# rows = df.drop_duplicates(subset=['订单号']).to_dict('records')\n"},
            "db": {"enabled": False},
        },
    },
    {
        "code": "single_preview",
        "name": "单次请求预览（输出 JSON）",
        "description": "只请求一次，原样输出返回的 JSON，用于调试接口与确认字段",
        "config": {
            "request": {"method": "GET"},
            "paging": {"mode": "none", "max_pages": 1},
            "extract": {"path": "", "flatten": True},
            "db": {"enabled": False},
        },
    },
    {
        "code": "yingdao_rows_to_db",
        "name": "影刀流程抓页面 → 字典表入库",
        "description": "调影刀任务抓页面数据（流程把 JSON 行放到输出参数 rows），按字段映射写入数据库表；"
                       "统计日期/店铺名可用 ={{today}} / ={{shop_name}} 静态列自动补",
        "config": {
            "source": {
                "type": "yingdao",
                "schedule_uuid": "",   # ← 影刀控制台 → 任务管理 → 右键获取
                "robot_uuid": "",
                "output_param": "rows",
                "params": [
                    {"name": "shop_name", "value": "{{shop_name}}", "type": "str"},
                    {"name": "date", "value": "{{today}}", "type": "str"},
                ],
                "poll_interval": 10,
                "wait_timeout": 600,
            },
            "request": {"method": "GET"},
            "paging": {"mode": "none"},
            "extract": {"path": "", "keys": [], "flatten": True},
            "process": {"enabled": False},
            "db": {"enabled": True, "mode": "all", "batch_size": 200, "mapping": []},
        },
    },
]


def default_config() -> dict:
    return copy.deepcopy(PIPELINE_DEFAULT_CONFIG)


def merge_config(base: dict | None, incoming: dict | None) -> dict:
    """深合并：以默认配置为底，叠加传入配置。"""
    result = default_config()
    if base:
        result = _deep_merge(result, base)
    if incoming:
        result = _deep_merge(result, incoming)
    return result


def _deep_merge(target: dict, source: dict) -> dict:
    for key, value in (source or {}).items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _deep_merge(target[key], value)
        elif isinstance(value, list):
            target[key] = copy.deepcopy(value)
        elif value is not None:
            target[key] = value
    return target


def templates() -> list[dict]:
    return [
        {"code": item["code"], "name": item["name"], "description": item["description"],
         "config": merge_config(item["config"], None)}
        for item in TEMPLATES
    ]


def validate(db: Session, config: dict, *, preview: bool = False) -> list[str]:
    # 示例版：核心实现已移除
    return []


# 所有接口取数默认入库的两列：业务日期（运行当天）与子店铺名称（Cookie 对应）
# {{date}}：按天抓取时=当天取数日期，其它情况=运行当天 —— 两种模式都对，不会把整个区间写成同一天
DEFAULT_COLUMNS = (("statistical_date", "{{date}}"), ("sub_shop_name", "{{sub_shop_name}}"))


def _ensure_default_columns(datasource, database: dict) -> None:
    """给管道补上默认入库列（statistical_date / sub_shop_name）。

    目标表里确实没有该列时跳过，避免写到没有该列的表上报错。
    """
    table = str(database.get("table") or "").strip()
    columns = list(database.get("columns") or [])
    existing = {str(c.get("name") or c.get("column") or "").strip() for c in columns}
    wanted = [(name, value) for name, value in DEFAULT_COLUMNS if name not in existing]
    if not wanted:
        return
    available = None
    if datasource and table:
        try:
            available = {col["name"] for col in db_executor.describe_table(datasource, table)}
        except Exception as exc:
            print(f"[pipeline] 读取表 {table} 结构失败，默认列按配置写入：{exc}")
            available = None
    for name, value in wanted:
        if available is None or name in available:
            columns.append({"name": name, "value": value})
    database["columns"] = columns


def build_pipeline_params(db: Session, config: dict, *, preview: bool = False) -> tuple[dict, list[str]]:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：管道参数构建")


def resolve_account_required(db: Session, config: dict) -> list[str]:
    """管道需要使用的平台账号（写入任务参数，运行时解密注入）。"""
    account = ((config.get("request") or {}).get("account") or "").strip()
    if not account:
        return []
    from . import cookie_sink

    if cookie_sink.parse_ref(account):
        return []  # Cookie 存储表引用不走平台账号预检
    return [account]


def truncate_table(db: Session, config: dict) -> str:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：目标表清空")


def create_run(
    db: Session,
    pipeline: Pipeline,
    *,
    config: dict | None = None,
    preview: bool = False,
    dry_run: bool = False,
    triggered_by: str = "",
    trigger_type: str = "manual",
) -> Run:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：取数任务创建")


def create_account_runs(
    db: Session,
    pipeline: Pipeline,
    *,
    config: dict | None = None,
    triggered_by: str = "",
    trigger_type: str = "schedule",
) -> list[Run]:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：批量取数任务创建")


def run_summary(run: Run) -> dict:
    """从任务结果里提炼管道摘要，供界面展示。"""
    result = run.result if isinstance(run.result, dict) else {}
    if "result" in result and isinstance(result["result"], dict):
        result = result["result"]
    return {
        "提取条数": result.get("提取条数", 0),
        "入库成功": result.get("入库成功", 0),
        "入库失败": result.get("入库失败", 0),
        "页数": result.get("页数", 0),
        "请求次数": result.get("请求次数", 0),
        "目标列": result.get("目标列") or [],
    }


def pipeline_accounts(config: dict) -> list[str]:
    """管道使用的账号（多选 accounts 优先，兼容单个 account）。"""
    request = config.get("request") or {}
    accounts = [str(a).strip() for a in (request.get("accounts") or []) if str(a).strip()]
    single = str(request.get("account") or "").strip()
    if single and single not in accounts:
        accounts.insert(0, single)
    return accounts


def account_platforms(db: Session, config: dict) -> list[str]:
    """管道用到的账号所属平台。

    Cookie 存储表引用（cookie_store|平台|店铺|子店铺）取「平台名称」那一列 —— 也就是落库时
    写进 Cookie 表的平台，而不是账号资料里的平台；其它情况取平台账号自身所属平台。
    """
    from . import cookie_sink

    platforms: list[str] = []
    for account in pipeline_accounts(config):
        ref = cookie_sink.parse_ref(account)
        if ref:
            name = ref["platform_name"]
        else:
            credential = db.query(Credential).filter(Credential.name == account).first()
            name = credential.platform if credential else ""
        name = str(name or "").strip()
        if name and name not in platforms:
            platforms.append(name)
    return platforms


def config_summary(config: dict) -> dict:
    """列表页展示用的配置摘要。"""
    request = config.get("request") or {}
    paging = config.get("paging") or {}
    database = config.get("db") or {}
    process = config.get("process") or {}

    # 月度任务：整月只跑一次，业务日期取 {{last_month}}。运行弹窗用「年+月」选择，
    # 提交的 config._backfill_month 由 runner 原生支持（覆盖 {{last_month}} 等变量）。
    # 显式 config.monthly=True 优先；否则从请求体特征自动识别。
    monthly = bool(config.get("monthly"))
    if not monthly:
        body = request.get("body")
        body_text = body if isinstance(body, str) else json.dumps(body or {}, ensure_ascii=False)
        monthly = '"datetype":"month"' in body_text.lower() or "{{last_month}}" in body_text

    mode_text = {
        "none": "单次请求",
        "page": f"按页码翻页（{paging.get('param') or 'page'}，每页 {paging.get('page_size') or '-'}）",
        "offset": "按偏移量翻页",
        "cursor": "游标翻页",
        "date": f"按日期区间逐天抓取（{paging.get('date_start') or '前一天'}）",
    }.get(paging.get("mode") or "none", paging.get("mode"))
    account = request.get("account") or ""
    if isinstance(account, str) and account.startswith("cookie_store|"):
        parts = account.split("|", 3)
        account = " / ".join(x for x in parts[1:4] if x) or account
    return {
        "method": request.get("method") or "GET",
        "url": request.get("url") or "",
        "account": account,
        "paging": mode_text,
        # 按天抓取时，运行弹窗里可以让用户临时指定日期区间（不改管道配置）
        "paging_mode": paging.get("mode") or "none",
        "date_start": paging.get("date_start") or "",
        "date_end": paging.get("date_end") or "",
        # 月度任务标记：运行弹窗显示「年+月」选择，提交 config._backfill_month
        "monthly": monthly,
        "max_pages": paging.get("max_pages") or 1,
        "extract_path": (config.get("extract") or {}).get("path") or "",
        "field_count": len(((config.get("extract") or {}).get("keys")) or []),
        "process": bool(process.get("enabled")),
        "process_timing": process.get("timing") or "all",
        "db_enabled": bool(database.get("enabled")),
        "db_mode": database.get("mode") or "all",
        "table": database.get("table") or "",
        "datasource_id": database.get("datasource_id") or 0,
        "mapping_count": len(database.get("mapping") or []),
        "custom_sql": bool((database.get("sql") or "").strip()),
        "dry_run": bool(database.get("dry_run")),
        "online_enabled": bool((config.get("online_table") or {}).get("enabled")),
        "online_mode": ((config.get("online_table") or {}).get("write_mode") or "overwrite")
        if (config.get("online_table") or {}).get("enabled") else None,
        "online_target": ("%s/%s" % (
            (config.get("online_table") or {}).get("workbook_id"),
            (config.get("online_table") or {}).get("sheet_id"),
        )) if (config.get("online_table") or {}).get("enabled") else None,
        "online_account": (config.get("online_table") or {}).get("account")
        if (config.get("online_table") or {}).get("enabled") else None,
    }


def preview_config_json(config: dict) -> str:
    return json.dumps(config, ensure_ascii=False, indent=2)


def _normalize_value(value):
    """把处理结果里的值转成可 JSON 序列化的基础类型（与内置运行器保持一致）。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    try:
        import datetime as _dt

        if isinstance(value, (_dt.date, _dt.datetime)):
            return value.isoformat()
    except Exception:  # noqa: BLE001
        pass
    try:
        from decimal import Decimal

        if isinstance(value, Decimal):
            return float(value)
    except Exception:  # noqa: BLE001
        pass
    return str(value)


def run_process_preview(
    rows: list, code: str, context: dict | None = None, columns: list | None = None
) -> dict:
    # 示例版：核心实现已移除
    raise NotImplementedError("示例版未实现：自定义处理代码预览")
