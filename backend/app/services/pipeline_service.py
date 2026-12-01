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
    """校验管道配置，返回错误列表（空表示通过）。"""
    errors: list[str] = []
    request = config.get("request") or {}
    source = config.get("source") or {}
    source_type = (source.get("type") or "http").lower()
    if source_type == "yingdao":
        # 影刀来源：调影刀流程取输出参数，不需要接口地址
        if not (source.get("schedule_uuid") or "").strip():
            errors.append("请填写影刀任务的 scheduleUuid（影刀控制台 → 任务管理 → 右键获取）")
        params = source.get("params")
        if params is not None and not isinstance(params, list):
            errors.append("「应用运行参数」需要是 JSON 数组（[{name, value, type}, ...]）")
        try:
            int(source.get("wait_timeout") or 600)
        except (TypeError, ValueError):
            errors.append("「等待超时」需要是数字（秒）")
    else:
        if not (request.get("url") or "").strip():
            errors.append("请填写接口地址")
        if not str(request.get("url") or "").startswith(("http://", "https://", "{{")):
            errors.append("接口地址需以 http:// 或 https:// 开头")

    from . import cookie_sink, integrations

    selected = [str(a).strip() for a in (request.get("accounts") or []) if str(a).strip()]
    if not selected and (request.get("account") or "").strip():
        selected = [request.get("account").strip()]
    for account in selected:
        ref = cookie_sink.parse_ref(account)
        if ref:
            # 引用 Cookie 存储表（cookie_store）里的一行：平台名称 + 店铺名称 + 子店铺名称
            cfg = integrations.get(db, integrations.KEY_COOKIE)
            cookie = cookie_sink.read_cookie(db, cfg, ref["platform_name"], ref["shop_name"], ref["sub_shop_name"])
            if not cookie and not preview:
                label = cookie_sink.account_label(ref["platform_name"], ref["shop_name"], ref["sub_shop_name"])
                errors.append(f"Cookie 存储表里找不到账号「{label}」的 Cookie，请先在「平台账号」执行登录")
        else:
            credential = db.query(Credential).filter(Credential.name == account).first()
            if not credential:
                errors.append(f"账号「{account}」不存在")
            elif not credential.cookie_enc and not preview:
                errors.append(f"账号「{account}」还没有 Cookie，请先在「平台账号」中登录")

    extract = config.get("extract") or {}
    keys = extract.get("keys") or []
    for index, key in enumerate(keys, 1):
        if not (key.get("source") or "").strip():
            errors.append(f"字段提取第 {index} 行缺少来源字段")
        if not (key.get("target") or "").strip():
            errors.append(f"字段提取第 {index} 行缺少目标名称")

    process = config.get("process") or {}
    if process.get("enabled") and not (process.get("code") or "").strip():
        errors.append("已启用 Python 处理节点，但处理代码为空")

    database = config.get("db") or {}
    if database.get("enabled"):
        datasource = db.get(DataSource, int(database.get("datasource_id") or 0))
        if not datasource:
            errors.append("请选择要写入的数据源")
        elif datasource.read_only and not (database.get("dry_run") or preview):
            errors.append(f"数据源「{datasource.name}」开启了只读保护，无法写入")
        if not (database.get("table") or "").strip() and not (database.get("sql") or "").strip():
            errors.append("请填写目标表名，或提供自定义 INSERT 语句")
        mapping = database.get("mapping") or []
        for index, item in enumerate(mapping, 1):
            if not (item.get("source") or "").strip() or not (item.get("column") or "").strip():
                errors.append(f"字段映射第 {index} 行需要同时填写 JSON 字段与数据库列名")
        custom_sql = (database.get("sql") or "").strip()
        # 字段映射的数据库列必须是目标表里真实存在的列（JSON 键与列名可以不同，但列得存在）
        wanted_columns = [str(m.get("column") or "").strip() for m in mapping]
        wanted_columns = [c for c in wanted_columns if c]
        if datasource and not custom_sql and wanted_columns:
            try:
                real = {str(c.get("name") or "").strip().lower()
                        for c in db_executor.describe_table(datasource, database.get("table") or "")}
            except Exception:
                real = set()
            absent = [c for c in wanted_columns if c.lower() not in real] if real else []
            if absent:
                errors.append(
                    "字段映射的数据库列在表 %s 里不存在：%s（请点「读取列」后从真实列里选）"
                    % (database.get("table") or "", "、".join(absent))
                )
        if custom_sql and ": " in custom_sql and not mapping:
            pass
        if custom_sql and not custom_sql.lower().startswith(("insert", "replace", "update", "merge")):
            errors.append("自定义 SQL 需要是写入语句（INSERT / REPLACE / MERGE）")
        # 自定义列：只允许「账号数据 / 运行时参数」下拉绑定，或固定文本
        for index, item in enumerate(database.get("columns") or [], 1):
            name = str(item.get("name") or item.get("column") or "").strip()
            if not name:
                errors.append(f"自定义列第 {index} 行缺少列名")
                continue
            source = str(item.get("source") or "").strip()
            if not source or source == "text":
                continue   # 旧配置（无 source）与固定文本都不限制
            if not (source.startswith("account:") or source.startswith("var:")):
                errors.append(f"自定义列「{name}」的取值来源只能是账号数据、运行时参数或固定文本")
            elif not str(item.get("value") or "").strip():
                errors.append(f"自定义列「{name}」还没有选择具体的数据项")
        # 入库前删除：判断列必须是本次会写进去的列，否则删不掉旧数据（或误删）
        if database.get("delete_before"):
            keys = [str(k).strip() for k in (database.get("delete_keys") or []) if str(k).strip()]
            if not keys:
                errors.append("已启用「入库前删除旧数据」，请至少指定一个判断列")
            else:
                written = {str(m.get("column") or "").strip() for m in mapping}
                written |= {str(c.get("name") or c.get("column") or "").strip()
                            for c in (database.get("columns") or [])}
                # sub_shop_name 缺失时运行期会自动改用 shop_name（很多表存的是逐行店铺名）
                missing = [k for k in keys if k not in written
                           and not (k == "sub_shop_name" and "shop_name" in written)]
                if missing:
                    errors.append("入库前删除的判断列「%s」不在写入列里，请先在字段映射或自定义列里配置"
                                  % "、".join(missing))

    # 在线表（钉钉）写入校验
    online = config.get("online_table") or {}
    if online.get("enabled"):
        acct = (online.get("account") or "").strip()
        if not acct:
            errors.append("在线表：请选择钉钉应用凭证（在「平台账号」中创建「钉钉」平台账号并填写 appKey/appSecret）")
        else:
            cred = db.query(Credential).filter(Credential.name == acct).first()
            if not cred:
                errors.append(f"在线表：凭证「{acct}」不存在")
        if not (online.get("workbook_id") or "").strip():
            errors.append("在线表：请填写 workbookId（表格 URL 中取）")
        if not (online.get("sheet_id") or "").strip():
            errors.append("在线表：请填写 sheetId（工作表标识）")
        if (online.get("write_mode") or "overwrite") not in ("append", "overwrite"):
            errors.append("在线表：写入模式只能是 append（追加）或 overwrite（覆盖）")
    return errors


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
    """把管道配置转换成任务参数（含账号引用与数据源连接串）。"""
    payload = copy.deepcopy(config)
    payload.pop("_account", None)
    _req = config.get("request") or {}
    account = (_req.get("account") or "").strip()
    if not account:
        # 多选账号（request.accounts）在单次运行/预览里取第一个
        _accs = [str(a).strip() for a in (_req.get("accounts") or []) if str(a).strip()]
        account = _accs[0] if _accs else ""

    database = payload.get("db") or {}
    datasource = None
    if database.get("enabled"):
        datasource = db.get(DataSource, int(database.get("datasource_id") or 0))
        if datasource:
            database["dsn"] = db_executor.build_url(datasource)
            database["kind"] = datasource.kind
            database["datasource_name"] = datasource.name
        else:
            database["dsn"] = ""
        # 所有接口取数默认入库两列：业务日期 statistical_date（运行当天）+ sub_shop_name（Cookie 对应子店铺）
        _ensure_default_columns(datasource, database)
    if preview:
        database["dry_run"] = True
        payload.setdefault("paging", {})["max_pages"] = 1
        payload.setdefault("paging", {})["stop_when_total"] = ""
        payload.setdefault("output", {})["log_json_chars"] = 20000

    params: dict = {"_pipeline": payload}
    needs_credential = False
    if account:
        from . import cookie_sink

        if cookie_sink.parse_ref(account):
            # 引用 Cookie 存储表里的一行（平台名称 + 店铺名称 + 子店铺名称），运行期读取 Cookie
            params["_account"] = "{{cookieref:%s}}" % account
        else:
            # 交给 resolve_params 在运行时解密注入（含 Cookie），不落库
            params["_account"] = "{{cred:%s}}" % account
            needs_credential = True
    return params, ([account] if needs_credential else [])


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
    """清空目标表（多账号批量运行时由接口层统一执行一次）。

    单账号运行时仍由运行器自己清；多账号是一个账号一个任务，若每个任务都清，
    最后只会剩下最后一个账号的数据，所以这里在入队前统一清一次，
    并把各任务的 truncate_before 关掉。
    """
    database = config.get("db") or {}
    table = str(database.get("table") or "").strip()
    if not table:
        raise ValueError("未配置目标表，无法清空")
    datasource = db.get(DataSource, int(database.get("datasource_id") or 0))
    if datasource is None:
        raise ValueError("目标数据源不存在，无法清空")
    from sqlalchemy import text

    engine = db_executor.get_engine(datasource)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM %s" % table))
    return table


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
    """把管道转成一次任务。"""
    builtin = builtin_scripts.builtin_script(db, "pipeline")
    if not builtin:
        raise ValueError("内置取数管道未初始化，请重启平台服务")
    merged = merge_config(pipeline.config, config)
    if preview:
        merged.setdefault("db", {})["dry_run"] = True
    if dry_run:
        merged.setdefault("db", {})["dry_run"] = True
    merged["name"] = pipeline.name

    errors = validate(db, merged, preview=preview or dry_run)
    if errors:
        raise ValueError("；".join(errors[:4]))

    params, accounts = build_pipeline_params(db, merged, preview=preview)
    run = runner.create_run(
        db,
        builtin,
        params,
        trigger_type="preview" if preview else trigger_type,
        triggered_by=triggered_by,
        timeout_seconds=builtin.timeout_seconds,
    )
    run.kind = PIPELINE_KIND
    run.pipeline_id = pipeline.id
    run.pipeline_name = pipeline.name
    db.commit()
    db.refresh(run)
    return run


def create_account_runs(
    db: Session,
    pipeline: Pipeline,
    *,
    config: dict | None = None,
    triggered_by: str = "",
    trigger_type: str = "schedule",
) -> list[Run]:
    """按配置里的账号批量建任务（定时任务用）：一个账号一个任务，清表只清一次。

    与界面「运行」的行为一致：多选账号 → 每个账号各跑一遍（同一批次、并行排队）；
    只选了一个账号 → 单任务。
    """
    merged = merge_config(pipeline.config, config)
    accounts = pipeline_accounts(merged)
    database = merged.get("db") or {}
    truncate_once = bool(database.get("truncate_before")) and bool(database.get("enabled"))
    if len(accounts) <= 1:
        request = merged.setdefault("request", {})
        if accounts:
            request["account"] = accounts[0]
        request.pop("accounts", None)
        return [create_run(db, pipeline, config=merged, triggered_by=triggered_by,
                           trigger_type=trigger_type)]

    batch_id = uuid.uuid4().hex
    runs: list[Run] = []
    for index, ref in enumerate(accounts):
        sub_config = copy.deepcopy(merged)
        request = sub_config.setdefault("request", {})
        request["account"] = ref
        request.pop("accounts", None)
        sub_config["_account_index"] = index
        sub_config["_account_total"] = len(accounts)
        if truncate_once:
            sub_config.setdefault("db", {})["truncate_before"] = False
        run = create_run(db, pipeline, config=sub_config, triggered_by=triggered_by,
                         trigger_type=trigger_type)
        run.batch_id = batch_id
        runs.append(run)
    if truncate_once:
        # 入队后、执行前统一清一次，避免各账号互相清掉数据
        truncate_table(db, merged)
    db.commit()
    return runs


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
    """在服务端运行「Python 处理」代码，返回输出行与日志（供配置向导的控制台即时验证）。

    语义与内置运行器的处理节点保持一致。可用固定变量：
    rows / columns / df / pd / page / log / json / re / dig / ctx。
    原始数据来自「抓一页看看 JSON」抓取到的数据；输出写回 rows 或 result，
    既支持 list[dict]，也支持二维列表（df.values.tolist()），按 columns 顺序入库。
    """
    import contextlib
    import io

    context = context or {}
    logs: list[str] = []
    stdout = io.StringIO()

    def _log(*args):
        logs.append(" ".join(str(a) for a in args))

    def _dig(obj, path, default=None):
        if not path:
            return obj
        cur = obj
        for part in re.split(r"[.\[\]]+", str(path)):
            if not part:
                continue
            if isinstance(cur, list):
                try:
                    cur = cur[int(part)]
                    continue
                except (ValueError, IndexError):
                    return default
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return default
        return cur

    source_rows = [dict(r) if isinstance(r, dict) else r for r in (rows or [])]
    fixed_columns = [str(c) for c in (columns or []) if str(c).strip()]
    if not fixed_columns:
        for r in source_rows:
            if isinstance(r, dict):
                for k in r.keys():
                    if k not in fixed_columns:
                        fixed_columns.append(k)
    namespace = {
        "rows": source_rows,
        "columns": fixed_columns,
        "page": int(context.get("page") or 0),
        "log": _log,
        "json": json,
        "re": re,
        "dig": _dig,
        "ctx": {
            "接口": context.get("url") or "",
            "页": int(context.get("page") or 0),
            "条数": len(source_rows),
            "账号": context.get("account") or "",
        },
    }
    try:
        import pandas as pd

        namespace["pd"] = pd
        namespace["df"] = pd.DataFrame(source_rows) if source_rows else pd.DataFrame()
    except Exception:  # noqa: BLE001
        namespace["pd"] = None
        namespace["df"] = None

    error = ""
    try:
        with contextlib.redirect_stdout(stdout):
            exec(compile(code, "<pipeline_process_preview>", "exec"), namespace)  # noqa: S102
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"

    printed = [line for line in stdout.getvalue().splitlines() if line.strip()]
    result_rows = namespace.get("rows")
    if result_rows is None or result_rows is source_rows:
        # rows 未被重新赋值时，允许用固定变量 result 作为输出
        alt = namespace.get("result")
        if isinstance(alt, list):
            result_rows = alt
    if result_rows is None:
        result_rows = source_rows
    try:
        import pandas as pd

        if isinstance(result_rows, pd.DataFrame):
            result_rows = json.loads(
                result_rows.to_json(orient="records", force_ascii=False, date_format="iso")
            )
    except Exception:  # noqa: BLE001
        pass
    if not isinstance(result_rows, list):
        error = error or "处理代码必须把结果写回 rows / result（列表或二维列表）或 pandas DataFrame"
        result_rows = []
    # 二维列表输出：按固定列顺序映射（df.values.tolist() 直接可用）
    if result_rows and isinstance(result_rows[0], (list, tuple)):
        result_rows = [dict(zip(fixed_columns, list(item))) for item in result_rows]

    clean: list[dict] = []
    for item in result_rows:
        if isinstance(item, dict):
            clean.append({k: _normalize_value(v) for k, v in item.items()})
        else:
            clean.append({"value": _normalize_value(item)})

    if clean:
        out_columns = list(clean[0].keys())
    elif fixed_columns:
        out_columns = list(fixed_columns)
    elif source_rows and isinstance(source_rows[0], dict):
        out_columns = list(source_rows[0].keys())
    else:
        out_columns = []

    return {
        "ok": not error,
        "error": error,
        "logs": logs + printed,
        "columns": out_columns,
        "rows": clean[:200],
        "count_in": len(source_rows),
        "count_out": len(clean),
    }
