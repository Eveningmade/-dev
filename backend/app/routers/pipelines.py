"""接口取数管道：配置管理、单页预览、试运行、执行记录。"""
from __future__ import annotations

import copy
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..deps import current_user, db_session, require_operator
from ..models import Credential, DataSource, Pipeline, Platform, Run, User, now
from ..services import (
    builtin_scripts, cookie_sink, db_executor, integrations, pipeline_service, runtime_config,
    runner, script_manager,
)
from ._common import audit

router = APIRouter(prefix="/api/pipelines", tags=["取数管道"])

PROCESS_EXAMPLE = (
    "# 固定变量：\n"
    "#   rows    抓一页得到的原始数据（list[dict]），也是处理结果的出口\n"
    "#   df      pandas DataFrame（平台已内置 pandas / openpyxl，可直接 import）\n"
    "#   columns 固定列顺序（字段映射 + 自定义列），二维表 / 入库都用它\n"
    "#   ctx     上下文（接口、页、条数、账号）\n"
    "# 输出：把结果写回 rows（或 result）。支持 list[dict]，也支持二维列表。\n"
    "# 点「运行」可用「抓一页」拿到的原始数据即时在控制台查看结果 / 报错。\n"
    "\n"
    "# 示例：金额转数字、去重、只保留需要的列\n"
    "# df['金额'] = df['金额'].astype(float)\n"
    "# df = df.drop_duplicates(subset=['订单号'])\n"
    "# rows = df.to_dict('records')          # 方式一：list[dict]\n"
    "# rows = df.values.tolist()             # 方式二：二维列表（按 columns 顺序入库）\n"
    "# log('处理后', len(rows), '条')\n"
)


def _get_pipeline(db: Session, pipeline_id: int, include_deleted: bool = False) -> Pipeline:
    pipeline = db.get(Pipeline, pipeline_id)
    if not pipeline:
        raise HTTPException(404, "取数管道不存在")
    if pipeline.deleted_at and not include_deleted:
        raise HTTPException(404, "该取数管道已在回收站，可先恢复再操作")
    return pipeline


def _wait_run(db: Session, run_id: int, timeout: int = 300) -> Run:
    deadline = time.time() + timeout
    while time.time() < deadline:
        db.expire_all()
        run = db.get(Run, run_id)
        if run is None:
            raise HTTPException(404, "任务不存在")
        if run.status not in ("queued", "running"):
            return run
        time.sleep(0.6)
    db.expire_all()
    return db.get(Run, run_id)


def _run_payload(db: Session, run: Run) -> dict:
    data = run.to_dict()
    logs = runner.read_log(run.id, 0, 20_000)
    data["logs"] = logs
    result = run.result if isinstance(run.result, dict) else {}
    if "result" in result and isinstance(result["result"], dict):
        result = result["result"]
    data["summary"] = pipeline_service.run_summary(run)
    data["pipeline_result"] = result
    return data


def _account_platform_map(db: Session) -> dict:
    """账号 → 平台名称 全量映射（列表页「平台筛选」用）。

    包含平台账号（含仓库子账号，credentials_brief 里被过滤掉的那批）与 Cookie 存储表的
    每个账号引用；后者取表里写的平台名称。
    """
    mapping: dict[str, str] = {}
    for cred in db.query(Credential).all():
        name = str(cred.name or "").strip()
        if name:
            mapping[name] = cred.platform or ""
    try:
        for row in cookie_sink.read_accounts(db, integrations.get(db, integrations.KEY_COOKIE)):
            ref = str(row.get("ref") or "").strip()
            if ref:
                mapping[ref] = row.get("platform_name") or ""
    except Exception as exc:
        print(f"[pipelines] 读取 Cookie 存储表账号失败：{exc}")
    return mapping


def _dingtalk_accounts(db: Session, accounts: list) -> list:
    """筛出「钉钉」平台的账号，供接口取数「写入在线表」选择凭证。"""
    dingtalk_platform = db.query(Platform).filter(Platform.code == "dingtalk").first()
    if not dingtalk_platform:
        return []
    dt_ids = {c.id for c in db.query(Credential)
              .filter(Credential.platform_id == dingtalk_platform.id).all()}
    return [a for a in accounts if a.get("platform_id") in dt_ids]


# --------------------------------------------------------------------------- #
@router.get("/meta")
def meta(_: User = Depends(current_user), db: Session = Depends(db_session)):
    datasources = db.query(DataSource).all()
    accounts = script_manager.credentials_brief(db)
    return {
        "templates": pipeline_service.templates(),
        "default_config": pipeline_service.default_config(),
        "process_example": PROCESS_EXAMPLE,
        "source_types": [
            {"value": "http", "label": "HTTP 接口（请求返回 JSON）",
             "desc": "平台直接请求接口，按字段提取/映射后入库"},
            {"value": "browser", "label": "浏览器接口（页面自动签名）",
             "desc": "先用无头浏览器打开站点页面（带账号 Cookie），再在页面里请求接口，"
                     "签名/风控参数由站点脚本自动附加（如内容平台C罗盘的 a_bogus）；其余配置同 HTTP 接口"},
            {"value": "yingdao", "label": "影刀流程（RPA 抓页面）",
             "desc": "调影刀任务抓页面数据，流程把 JSON 行数据放到输出参数里，平台解析后入库"},
        ],
        "paging_modes": [
            {"value": "none", "label": "不翻页（单次请求）"},
            {"value": "page", "label": "页码翻页：page=1,2,3…"},
            {"value": "offset", "label": "偏移量翻页：offset=0,100,200…"},
            {"value": "cursor", "label": "游标翻页：用上一页返回的游标请求下一页"},
            {"value": "date", "label": "按日期区间：一天一次（不填日期=前一天）"},
        ],
        "datasources": [
            {"id": ds.id, "name": ds.name, "kind": ds.kind, "read_only": ds.read_only,
             "database": ds.database, "host": ds.host}
            for ds in datasources
        ],
        "accounts": accounts,
        # 平台账号的仓库子账号：账号选择器里要能勾选（历史管道用的就是这些子账号）
        "sub_accounts": script_manager.sub_credentials_brief(db),
        # 账号 → 平台名称（平台账号含仓库子账号 + Cookie 存储表引用）：列表页按平台筛选用
        "account_platforms": _account_platform_map(db),
        # Cookie 存储表（cookie_store）里的账号组合：平台名称 + 店铺名称 + 子店铺名称
        "cookie_accounts": cookie_sink.read_accounts(db, integrations.get(db, integrations.KEY_COOKIE)),
        "dingtalk_accounts": _dingtalk_accounts(db, accounts),
        "write_modes": [
            {"value": "overwrite", "label": "覆盖原数据（写入前清空目标范围）"},
            {"value": "append", "label": "追加到末尾（保留原数据，从下一行写）"},
        ],
        "builtin": builtin_scripts.builtin_info(),
        # 本机执行节点同时可跑的任务数：多账号运行时会按这个数并行，超出的排队
        "local_concurrency": runtime_config.local_worker_concurrency(db),
        "column_vars": [{"key": key, "label": label} for key, label in COLUMN_VARIABLES],
        "placeholder_help": [
            {"key": "{{page}}", "desc": "当前页码"},
            {"key": "{{offset}}", "desc": "当前偏移量"},
            {"key": "{{cursor}}", "desc": "当前游标（上一页返回）"},
            {"key": "{{page_size}}", "desc": "每页条数"},
            {"key": "{{today}}", "desc": "今天（2026-10-12，影刀参数与 =固定值 映射可用）"},
            {"key": "{{yesterday}}", "desc": "昨天（影刀参数与 =固定值 映射可用）"},
            {"key": "{{date}}", "desc": "取数日期（按天抓取时＝当天）"},
            {"key": "{{start_date}}", "desc": "取数区间开始日期"},
            {"key": "{{end_date}}", "desc": "取数区间结束日期"},
            {"key": "{{shop_name}}", "desc": "所选账号的店铺名称（影刀参数与 =固定值 映射可用）"},
            {"key": "{{platform_code}}", "desc": "所选账号的平台编码"},
            {"key": "{{timestamp}}", "desc": "当前时间戳（秒）"},
        ],
    }


ACCOUNT_FIELD_ORDER = (
    "platform_name", "shop_name", "sub_shop_name", "ptzh_shop_name", "warehouse",
    "sub_account_name", "sub_account_code", "name",
)

ACCOUNT_FIELD_LABELS = {
    "platform_name": "平台名称",
    "platform": "平台名称",
    "platform_code": "平台编码",
    "shop_name": "店铺名称",
    "sub_shop_name": "子店铺名称（仓库）",
    "ptzh_shop_name": "父店铺名称",
    "warehouse": "仓库名称",
    "sub_account_name": "子账号名称",
    "sub_account_code": "子账号编码",
    "name": "账号名称",
    "account_name": "账号名称",
    "username": "登录账号",
    "login_status": "登录状态",
    "update_time": "Cookie 更新时间",
}

# 自定义列可绑定的运行时参数（按天抓取时 date/start_date/end_date 才有“当天/区间”含义）
COLUMN_VARIABLES = (
    ("today", "业务日期（运行当天）"),
    ("yesterday", "业务日期（前一天）"),
    ("date", "取数日期（按天抓取＝当天）"),
    ("statistical_date", "取数日期（同「取数日期」，兼容旧配置）"),
    ("date_compact", "取数日期（20261001）"),
    ("date_slash", "取数日期（2026/10/01）"),
    ("start_date", "取数区间开始日期"),
    ("end_date", "取数区间结束日期"),
    ("now", "当前时间（yyyy-MM-dd HH:mm:ss）"),
    ("timestamp", "时间戳（秒）"),
    ("platform_name", "平台名称"),
    ("account_name", "账号名称"),
    ("pipeline_name", "管道名称"),
)


def _column_var_sample(key: str, values: dict) -> str:
    """运行时参数的示例值（按当前时间算一次，方便前端预显示）。"""
    from datetime import date, timedelta

    today = date.today()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    mapping = {
        "today": today.strftime("%Y-%m-%d"),
        "yesterday": (today - timedelta(days=1)).strftime("%Y-%m-%d"),
        "date": today.strftime("%Y-%m-%d"),
        "date_compact": today.strftime("%Y%m%d"),
        "date_slash": today.strftime("%Y/%m/%d"),
        "start_date": today.strftime("%Y-%m-%d"),
        "end_date": today.strftime("%Y-%m-%d"),
        "now": now,
        "timestamp": str(int(time.time())),
        "platform_name": str(values.get("platform_name") or ""),
        "account_name": str(values.get("name") or values.get("account_name") or ""),
        "pipeline_name": "",
    }
    return mapping.get(key, "")


@router.get("/account-fields")
def account_fields(account: str = "", db: Session = Depends(db_session),
                   user: User = Depends(current_user)):
    """自定义列可绑定的数据项：账号数据（Cookie 存储表该行 / 平台账号）+ 运行时参数。

    下拉选项按传入的账号动态生成：存储表里这一行有什么字段就能绑什么，
    选中后前端落成 source=account:<字段> / var:<参数>，值自动是 {{字段名}}。
    """
    values: dict = {}
    is_ref = bool(cookie_sink.parse_ref(account))
    if is_ref:
        ref = cookie_sink.parse_ref(account)
        try:
            # 用运行期的账号载荷：下拉里显示的值 == 占位符实际取到的值
            # （Cookie 存储表账号的 shop_name 就是子店铺/仓库名，父店铺名是 ptzh_shop_name）
            values = script_manager.cookie_account_payload(db, account)
            if not values:
                cfg = integrations.get(db, integrations.KEY_COOKIE)
                values = {name: "" for name in cookie_sink.table_columns(db, cfg)}
        except Exception as exc:
            print(f"[pipelines] 读取账号字段失败：{exc}")
    elif account:
        cred = db.query(Credential).filter(Credential.name == account).first()
        if cred:
            values = script_manager.credential_payload(cred)

    skipped = {"id", "platform_id", "login_status", "cookie_count", "cookies", "cookie_string",
               "password", "cookie_enc"}
    clean = {}
    for key, value in values.items():
        if key in skipped or str(key).lower().startswith("cookie"):
            continue
        if isinstance(value, (str, int, float, bool)):
            clean[key] = "" if value is None else value
    order = [k for k in ACCOUNT_FIELD_ORDER if k in clean]
    order += sorted(k for k in clean if k not in order)
    fields = []
    for key in order:
        text = str(clean.get(key) or "")
        fields.append({
            "key": key,
            "label": ACCOUNT_FIELD_LABELS.get(key, key),
            "value": text[:200],
            "empty": not text,
            "source": "account:%s" % key,
            "template": "{{%s}}" % key,
        })
    variables = [{
        "key": key,
        "label": label,
        "value": _column_var_sample(key, values),
        "source": "var:%s" % key,
        "template": "{{%s}}" % key,
    } for key, label in COLUMN_VARIABLES]
    return {
        "account": account,
        "kind": "cookie_ref" if is_ref else ("platform_account" if account else ""),
        "fields": fields,
        "vars": variables,
        "date_mode": True,
    }


@router.get("")
def list_pipelines(
    keyword: str = "",
    category: str = "",
    table: str = "",
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    query = db.query(Pipeline).filter(Pipeline.deleted_at.is_(None))
    if keyword:
        like = f"%{keyword}%"
        query = query.filter((Pipeline.name.like(like)) | (Pipeline.code.like(like)) | (Pipeline.description.like(like)))
    if category:
        query = query.filter(Pipeline.category == category)
    items = query.order_by(Pipeline.id.desc()).all()
    result = []
    tables: list[str] = []
    for item in items:
        data = item.to_dict()
        config = pipeline_service.merge_config(None, item.config)
        data["summary"] = pipeline_service.config_summary(config)
        # 列表页的「平台」筛选按 Cookie 存储表里写的平台名称来（而不是账号资料里的平台）
        data["summary"]["platforms"] = pipeline_service.account_platforms(db, config)
        data["summary"]["accounts"] = pipeline_service.pipeline_accounts(config)
        table_name = str(data["summary"].get("table") or "")
        if table_name and table_name not in tables:
            tables.append(table_name)
        run = db.get(Run, item.last_run_id) if item.last_run_id else None
        data["last_run"] = run.to_dict(with_result=False) if run else None
        data["running_count"] = (
            db.query(Run).filter(Run.pipeline_id == item.id, Run.status.in_(("queued", "running"))).count()
        )
        result.append(data)
    # 按入库表名筛选：支持只填一段（如 orders），不区分大小写
    wanted = str(table or "").strip().lower()
    if wanted:
        result = [
            row for row in result
            if wanted in str((row.get("summary") or {}).get("table") or "").lower()
        ]
    categories = sorted({p.category for p in items if p.category})
    return {"total": len(result), "items": result, "categories": categories, "tables": sorted(tables)}


@router.get("/recycle-bin")
def pipeline_recycle_bin(_: User = Depends(current_user), db: Session = Depends(db_session)):
    """回收站：删掉的取数管道先放这里，保留 7 天，到期自动彻底删除。"""
    pipeline_service.purge_expired_pipelines(db)  # 顺手清掉到期的
    items = (
        db.query(Pipeline)
        .filter(Pipeline.deleted_at.isnot(None))
        .order_by(Pipeline.deleted_at.desc())
        .all()
    )
    result = []
    for pipeline in items:
        data = pipeline.to_dict()
        config = pipeline_service.merge_config(None, pipeline.config)
        data["table"] = str((config.get("db") or {}).get("table") or "")
        data["days_left"] = pipeline_service.recycle_days_left(pipeline.deleted_at)
        result.append(data)
    return {
        "total": len(result),
        "items": result,
        "keep_days": pipeline_service.RECYCLE_KEEP_DAYS,
    }


@router.post("/recycle-bin/empty")
def pipeline_recycle_bin_empty(
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """清空回收站：把里面的管道全部彻底删除。"""
    items = db.query(Pipeline).filter(Pipeline.deleted_at.isnot(None)).all()
    for pipeline in items:
        db.delete(pipeline)
    db.commit()
    if items:
        audit(db, request, user.username, "清空取数管道回收站", f"{len(items)} 个管道")
    return {"ok": True, "deleted": len(items)}


@router.post("/{pipeline_id}/restore")
def restore_pipeline(
    pipeline_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """从回收站恢复取数管道。"""
    pipeline = _get_pipeline(db, pipeline_id, include_deleted=True)
    if not pipeline.deleted_at:
        raise HTTPException(400, "该取数管道不在回收站里")
    pipeline.deleted_at = None
    pipeline.deleted_by = ""
    pipeline.updated_at = now()
    db.commit()
    audit(db, request, user.username, "恢复取数管道", pipeline.name)
    return {"ok": True, "pipeline": pipeline.to_dict()}


@router.delete("/{pipeline_id}/purge")
def purge_pipeline(
    pipeline_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """彻底删除（不进回收站，不可恢复）。"""
    pipeline = _get_pipeline(db, pipeline_id, include_deleted=True)
    name = pipeline.name
    running = db.query(Run).filter(Run.pipeline_id == pipeline_id, Run.status.in_(("queued", "running"))).count()
    if running:
        raise HTTPException(400, f"该管道还有 {running} 个任务在执行，请先取消")
    db.delete(pipeline)
    db.commit()
    audit(db, request, user.username, "彻底删除取数管道", name)
    return {"ok": True}


@router.get("/{pipeline_id}")
def get_pipeline(pipeline_id: int, _: User = Depends(current_user), db: Session = Depends(db_session)):
    pipeline = _get_pipeline(db, pipeline_id)
    data = pipeline.to_dict()
    data["config"] = pipeline_service.merge_config(None, pipeline.config)
    data["summary"] = pipeline_service.config_summary(data["config"])
    data["summary"]["platforms"] = pipeline_service.account_platforms(db, data["config"])
    data["summary"]["accounts"] = pipeline_service.pipeline_accounts(data["config"])
    return data


@router.post("")
def create_pipeline(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请填写管道名称")
    config = pipeline_service.merge_config(None, payload.get("config") or {})
    errors = pipeline_service.validate(db, config)
    if errors:
        raise HTTPException(400, "；".join(errors[:4]))
    pipeline = Pipeline(
        code=script_manager.unique_code_for(db, Pipeline, name, fallback="pipeline"),
        name=name,
        category=payload.get("category") or "默认分组",
        description=payload.get("description") or "",
        config=config,
        enabled=bool(payload.get("enabled", True)),
        created_by=user.username,
    )
    db.add(pipeline)
    db.commit()
    db.refresh(pipeline)
    audit(db, request, user.username, "新建取数管道", pipeline.name)
    return pipeline.to_dict()


@router.put("/{pipeline_id}")
def update_pipeline(
    pipeline_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    pipeline = _get_pipeline(db, pipeline_id)
    if payload.get("config") is not None:
        config = pipeline_service.merge_config(pipeline.config, payload["config"])
        errors = pipeline_service.validate(db, config)
        if errors:
            raise HTTPException(400, "；".join(errors[:4]))
        pipeline.config = config
    for field in ("name", "category", "description"):
        if payload.get(field) is not None:
            setattr(pipeline, field, payload[field])
    if payload.get("enabled") is not None:
        pipeline.enabled = bool(payload["enabled"])
    pipeline.updated_at = now()
    db.commit()
    audit(db, request, user.username, "修改取数管道", pipeline.name)
    return pipeline.to_dict()


@router.delete("/{pipeline_id}")
def delete_pipeline(
    pipeline_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """删除 = 移入回收站（保留 7 天，可恢复；到期自动彻底删除）。"""
    pipeline = _get_pipeline(db, pipeline_id)
    running = db.query(Run).filter(Run.pipeline_id == pipeline_id, Run.status.in_(("queued", "running"))).count()
    if running:
        raise HTTPException(400, f"该管道还有 {running} 个任务在执行，请先取消")
    pipeline.deleted_at = now()
    pipeline.deleted_by = user.username  # 停用状态保持原样，恢复后按原配置继续
    db.commit()
    audit(db, request, user.username, "删除取数管道（移入回收站）", pipeline.name)
    return {
        "ok": True,
        "soft_deleted": True,
        "days": pipeline_service.RECYCLE_KEEP_DAYS,
        "message": f"已移入回收站，{pipeline_service.RECYCLE_KEEP_DAYS} 天内可恢复",
    }


@router.post("/validate")
def validate_config(payload: dict, _: User = Depends(current_user), db: Session = Depends(db_session)):
    config = pipeline_service.merge_config(None, payload.get("config") or {})
    errors = pipeline_service.validate(db, config, preview=bool(payload.get("preview")))
    return {"ok": not errors, "errors": errors, "summary": pipeline_service.config_summary(config)}


@router.post("/preview-sql")
def preview_sql(payload: dict, _: User = Depends(current_user), db: Session = Depends(db_session)):
    """根据字段映射生成将要执行的 INSERT 语句预览。"""
    config = pipeline_service.merge_config(None, payload.get("config") or {})
    database = config.get("db") or {}
    mapping = [m for m in (database.get("mapping") or []) if m.get("source") and m.get("column")]
    if database.get("sql"):
        return {"sql": database["sql"], "mode": "custom", "mapping": mapping}
    if not mapping:
        return {"sql": "", "mode": "auto", "mapping": [], "message": "还没有字段映射，运行时会按提取结果的全部字段自动生成"}
    columns = [m["column"] for m in mapping]
    placeholders = ", ".join(":%s" % c for c in columns)
    sql = "INSERT INTO %s (%s) VALUES (%s)" % (database.get("table") or "<表名>", ", ".join(columns), placeholders)
    return {"sql": sql, "mode": "auto", "mapping": mapping}


@router.get("/{pipeline_id}/runs")
def pipeline_runs(
    pipeline_id: int,
    limit: int = 20,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    _get_pipeline(db, pipeline_id)
    runs = (
        db.query(Run)
        .filter(Run.pipeline_id == pipeline_id)
        .order_by(Run.id.desc())
        .limit(min(limit, 100))
        .all()
    )
    return [r.to_dict(with_result=False) for r in runs]


# --------------------------------------------------------------------------- #
# 预览：抓一页并原样返回 JSON（不写库）
# --------------------------------------------------------------------------- #
@router.post("/preview")
def preview(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    config = pipeline_service.merge_config(None, payload.get("config") or {})
    pipeline_id = payload.get("pipeline_id")
    if pipeline_id:
        pipeline = _get_pipeline(db, int(pipeline_id))
    else:
        pipeline = Pipeline(id=None, code="preview", name=config.get("name") or "临时预览", config=config)
    config.setdefault("db", {})["dry_run"] = True
    try:
        run = pipeline_service.create_run(
            db, pipeline, config=config, preview=True,
            triggered_by=user.username, trigger_type="preview",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    runner.local_executor.notify_new_task()
    finished = _wait_run(db, run.id, timeout=int(payload.get("wait_seconds") or 180))
    audit(db, request, user.username, "预览取数接口", pipeline.name)
    data = _run_payload(db, finished)
    result = data["pipeline_result"] or {}
    data["source_columns"] = result.get("源字段") or []
    data["json_keys"] = result.get("JSON键") or []
    data["target_columns"] = result.get("目标列") or []
    data["sample_rows"] = result.get("预览") or {"columns": [], "rows": []}
    data["raw_rows"] = result.get("原始行") or []
    data["response_sample"] = result.get("响应示例") or {}
    return data


@router.post("/process-preview")
def process_preview(payload: dict, _: User = Depends(require_operator)):
    """在服务端直接运行「Python 处理」代码，即时验证处理结果。

    原始数据由前端传上来（来自「抓一页看看 JSON」抓到的那一批数据），
    因此处理代码里用到的 rows / df 就是前面抓到的数据。
    """
    code = (payload.get("code") or "").strip()
    rows = payload.get("rows")
    if not code:
        raise HTTPException(400, "处理代码为空，请先编写处理代码")
    if not isinstance(rows, list) or not rows:
        raise HTTPException(400, "还没有可用的原始数据，请先在「抓一页看看 JSON」抓取数据")
    context = payload.get("context") or {}
    columns = payload.get("columns") or []
    try:
        return pipeline_service.run_process_preview(rows, code, context, columns)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, f"运行处理代码失败：{exc}") from exc


@router.get("/{pipeline_id}/accounts")
def pipeline_accounts(
    pipeline_id: int,
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    """该管道使用的账号，以及账号下的仓库子账号（供「按需选择运行几个账号」）。"""
    from ..security import decrypt_json

    pipeline = _get_pipeline(db, pipeline_id)
    account = ((pipeline.config.get("request") or {}).get("account") or "").strip()
    if not account:
        return {"account": "", "has_subs": False, "subs": []}
    parent = (
        db.query(Credential)
        .filter(Credential.name == account, Credential.is_sub.isnot(True))
        .first()
    )
    if not parent:
        return {"account": account, "has_subs": False, "subs": []}
    subs = []
    for sub in (parent.subs or []):
        if not sub.enabled:
            continue
        extra = decrypt_json(sub.extra_enc) or {}
        subs.append({
            "id": sub.id,
            "warehouse": (extra.get("warehouse") or sub.shop_name or sub.name or "").strip(),
            "login_status": sub.login_status or "unknown",
            "cookie_count": sub.cookie_count or 0,
        })
    return {
        "account": parent.name,
        "shop_name": parent.shop_name or "",
        "platform_name": parent.platform or "",
        "has_subs": bool(subs),
        "subs": subs,
    }


@router.post("/{pipeline_id}/run")
def run_pipeline(
    pipeline_id: int,
    payload: dict | None = None,
    request: Request = None,  # type: ignore[assignment]
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    payload = payload or {}
    pipeline = _get_pipeline(db, pipeline_id)
    if not pipeline.enabled and not payload.get("force"):
        raise HTTPException(400, "管道已停用")
    dry_run = bool(payload.get("dry_run"))
    config = pipeline_service.merge_config(pipeline.config, payload.get("config") or {})
    if dry_run:
        config.setdefault("db", {})["dry_run"] = True

    # 运行目标账号：
    #   1) 配置里多选了账号（request.accounts）→ 每个账号各跑一遍、并行；
    #   2) 只选了一个带「仓库子账号」的平台账号 → 按仓库展开；
    #   3) 否则就是单个账号。
    def _label_of(ref):
        parsed = cookie_sink.parse_ref(ref)
        if parsed:
            return cookie_sink.account_label(parsed["platform_name"], parsed["shop_name"], parsed["sub_shop_name"])
        return ref

    def _label_from_sub(sub):
        from ..security import decrypt_json

        return (decrypt_json(sub.extra_enc) or {}).get("warehouse") or sub.shop_name or sub.name

    targets = []  # [(账号标识, 展示名)]
    if not dry_run:
        req = config.get("request") or {}
        selected = [str(a).strip() for a in (req.get("accounts") or []) if str(a).strip()]
        if selected:
            targets = [(a, _label_of(a)) for a in selected]
        else:
            account = (req.get("account") or "").strip()
            if account:
                parent = (
                    db.query(Credential)
                    .filter(Credential.name == account, Credential.is_sub.isnot(True))
                    .first()
                )
                if parent:
                    all_subs = [s for s in (parent.subs or []) if s.enabled]
                    sub_ids = payload.get("sub_ids")
                    if sub_ids is None:
                        picked = all_subs          # 未指定：按全部仓库运行
                    else:
                        wanted = {int(i) for i in sub_ids}
                        picked = [s for s in all_subs if s.id in wanted]
                        if not picked:
                            raise HTTPException(400, "请至少选择一个要运行的账号")
                    targets = [(s.name, _label_from_sub(s)) for s in picked]

    try:
        if len(targets) > 1:
            batch_id = uuid.uuid4().hex
            runs = []
            skipped = []
            labels = []
            # 多账号 = 一个账号一个任务：清表只能做一次，否则后跑的账号会把前面的数据清掉
            database = config.get("db") or {}
            truncate_once = bool(database.get("truncate_before")) and bool(database.get("enabled")) \
                and not dry_run
            total = len(targets)
            for index, (ref, label) in enumerate(targets):
                sub_config = copy.deepcopy(config)
                sub_config.setdefault("request", {})["account"] = ref
                sub_config["request"].pop("accounts", None)
                sub_config["_account_index"] = index
                sub_config["_account_total"] = total
                if truncate_once:
                    sub_config.setdefault("db", {})["truncate_before"] = False
                try:
                    sub_run = pipeline_service.create_run(
                        db, pipeline, config=sub_config,
                        triggered_by=user.username, trigger_type="manual",
                    )
                except ValueError as exc:
                    skipped.append({"name": label, "reason": str(exc)})
                    continue
                sub_run.batch_id = batch_id
                runs.append(sub_run)
                labels.append(label)
            if not runs:
                raise HTTPException(400, "所选账号都无法运行：" + (skipped[0]["reason"] if skipped else "未知原因"))
            db.commit()
            if truncate_once:
                # 入队后、通知执行前统一清一次：失败就把这批任务撤掉，避免清完表却没数据写入
                try:
                    pipeline_service.truncate_table(db, config)
                except Exception as exc:
                    for sub_run in runs:
                        db.delete(sub_run)
                    db.commit()
                    raise HTTPException(400, "清空目标表失败，已取消本次运行：%s" % exc) from exc
            first = runs[0]
            pipeline.last_run_id = first.id
            pipeline.last_run_at = now()
            pipeline.last_status = "queued"
            db.commit()
            runner.local_executor.notify_new_task()
            audit(db, request, user.username, "运行取数管道", pipeline.name,
                  f"按 {len(runs)} 个账号并行运行 batch#{batch_id[:8]}")
            data = first.to_dict()
            data["sub_runs"] = len(runs)
            data["batch_id"] = batch_id
            data["sub_names"] = labels
            if skipped:
                data["skipped"] = skipped
            return data

        # 单账号 / 试运行：把多选收敛成一个账号
        req = config.setdefault("request", {})
        if targets:
            req["account"] = targets[0][0]
        elif not (req.get("account") or "").strip() and (req.get("accounts") or []):
            req["account"] = str(req["accounts"][0])
        req.pop("accounts", None)
        run = pipeline_service.create_run(
            db, pipeline, config=config, dry_run=dry_run,
            triggered_by=user.username,
            trigger_type="preview" if dry_run else "manual",
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    pipeline.last_run_id = run.id
    pipeline.last_run_at = now()
    pipeline.last_status = "queued"
    db.commit()
    runner.local_executor.notify_new_task()
    audit(db, request, user.username, "运行取数管道", pipeline.name, f"run#{run.id}")

    wait = int(payload.get("wait_seconds") or 0)
    if wait > 0:
        finished = _wait_run(db, run.id, timeout=min(wait, 900))
        return _run_payload(db, finished)
    return run.to_dict()


@router.post("/{pipeline_id}/copy")
def copy_pipeline(
    pipeline_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    pipeline = _get_pipeline(db, pipeline_id)
    clone = Pipeline(
        code=script_manager.unique_code_for(db, Pipeline, pipeline.name + " 副本", fallback="pipeline"),
        name=pipeline.name + "（副本）",
        category=pipeline.category,
        description=pipeline.description,
        config=pipeline_service.merge_config(None, pipeline.config),
        enabled=False,
        created_by=user.username,
    )
    db.add(clone)
    db.commit()
    audit(db, request, user.username, "复制取数管道", pipeline.name)
    return clone.to_dict()


@router.get("/{pipeline_id}/ddl")
def target_table_ddl(
    pipeline_id: int,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """读取目标表结构，便于对齐字段映射。"""
    pipeline = _get_pipeline(db, pipeline_id)
    database = (pipeline.config or {}).get("db") or {}
    datasource = db.get(DataSource, int(database.get("datasource_id") or 0))
    if not datasource:
        raise HTTPException(400, "未配置数据源")
    table = database.get("table") or ""
    if not table:
        raise HTTPException(400, "未配置目标表")
    try:
        return {"columns": db_executor.describe_table(datasource, table)}
    except Exception as exc:
        raise HTTPException(400, f"读取表结构失败：{exc}") from exc


@router.post("/suggest-mapping")
def suggest_mapping(payload: dict, _: User = Depends(current_user)):
    """按名称相似度把源字段与目标表的列配对，减少手工映射工作量。"""
    sources = [str(s) for s in payload.get("sources") or []]
    columns = [str(c.get("name") if isinstance(c, dict) else c) for c in payload.get("columns") or []]
    mapping = []
    used = set()
    for source in sources:
        clean = source.split(".")[-1]
        match = ""
        for column in columns:
            if column in used:
                continue
            if column == source or column == clean or column.lower() == clean.lower():
                match = column
                break
        if not match:
            for column in columns:
                if column in used:
                    continue
                if clean in column or column in clean:
                    match = column
                    break
        if match:
            used.add(match)
        mapping.append({"source": source, "column": match or clean})
    return {"mapping": mapping}
