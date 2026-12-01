"""凭证库（店铺账号密码）、公司数据库连接、执行节点管理。"""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..config import settings
from ..deps import current_user, db_session, require_admin, require_operator
from ..models import Credential, DataSource, Pipeline, Platform, Run, Script, User, Worker, now
from ..security import decrypt_json, decrypt_text, encrypt_json, encrypt_text, random_key
from ..services import db_executor, runtime_config
from ._common import audit, content_disposition, split_tags

router = APIRouter(prefix="/api", tags=["资源"])

KINDS = [
    {"value": "mysql", "label": "MySQL / MariaDB", "default_port": 3306, "driver": "PyMySQL"},
    {"value": "sqlserver", "label": "SQL Server", "default_port": 1433, "driver": "pymssql"},
    {"value": "postgres", "label": "PostgreSQL", "default_port": 5432, "driver": "psycopg2-binary"},
    {"value": "oracle", "label": "Oracle", "default_port": 1521, "driver": "oracledb"},
    {"value": "sqlite", "label": "SQLite 文件", "default_port": 0, "driver": "内置"},
]

CSV_HEADER = ["名称", "平台", "店铺", "账号", "密码", "备注"]


# --------------------------------------------------------------------------- #
# 凭证库
# --------------------------------------------------------------------------- #
@router.get("/credentials")
def list_credentials(
    keyword: str = "",
    platform_id: int = 0,
    login_status: str = "",
    _: User = Depends(current_user),
    db: Session = Depends(db_session),
):
    query = db.query(Credential).filter(Credential.is_sub.isnot(True))
    if keyword:
        like = f"%{keyword}%"
        query = query.filter(
            (Credential.name.like(like))
            | (Credential.platform.like(like))
            | (Credential.shop_name.like(like))
            | (Credential.username.like(like))
        )
    if platform_id:
        query = query.filter(Credential.platform_id == platform_id)
    if login_status:
        query = query.filter(Credential.login_status == login_status)
    platforms = {p.id: p for p in db.query(Platform).all()}
    result = []
    for credential in query.order_by(Credential.id.desc()).all():
        data = credential.to_dict()
        platform = platforms.get(credential.platform_id)
        data["platform_name"] = platform.name if platform else credential.platform or ""
        result.append(data)
    return result


def _apply_platform(credential: Credential, db: Session, platform_id) -> None:
    if platform_id in (None, "", 0):
        return
    platform = db.get(Platform, int(platform_id))
    if platform:
        credential.platform_id = platform.id
        credential.platform = platform.name


@router.post("/credentials")
def create_credential(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请填写账号名称")
    if db.query(Credential).filter(Credential.name == name).first():
        raise HTTPException(400, "该名称已存在")
    credential = Credential(
        name=name,
        platform=payload.get("platform") or "",
        shop_name=payload.get("shop_name") or "",
        username=payload.get("username") or "",
        password_enc=encrypt_text(payload.get("password") or ""),
        extra_enc=encrypt_json(payload.get("extra") or {}),
        remark=payload.get("remark") or "",
        enabled=bool(payload.get("enabled", True)),
        login_headless=bool(payload.get("login_headless", True)),
        auto_relogin=bool(payload.get("auto_relogin", True)),
        fallback_manual_login=bool(payload.get("fallback_manual_login", True)),
        disabled_channels=[item for item in (payload.get("disabled_channels") or [])
                           if item in {"auto", "yingdao", "manual"}],
        warehouses=payload.get("warehouses") or [],
    )
    _apply_platform(credential, db, payload.get("platform_id"))
    db.add(credential)
    db.commit()
    audit(db, request, user.username, "新建平台账号", name)
    return credential.to_dict()


@router.put("/credentials/{credential_id}")
def update_credential(
    credential_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = db.get(Credential, credential_id)
    if not credential:
        raise HTTPException(404, "账号不存在")
    for field in ("platform", "shop_name", "username", "remark"):
        if payload.get(field) is not None:
            setattr(credential, field, payload[field])
    if payload.get("name"):
        credential.name = payload["name"]
    if payload.get("password"):
        credential.password_enc = encrypt_text(payload["password"])
    if payload.get("extra") is not None:
        credential.extra_enc = encrypt_json(payload["extra"])
    if payload.get("enabled") is not None:
        credential.enabled = bool(payload["enabled"])
    if payload.get("login_headless") is not None:
        credential.login_headless = bool(payload["login_headless"])
    if payload.get("auto_relogin") is not None:
        credential.auto_relogin = bool(payload["auto_relogin"])
    if payload.get("fallback_manual_login") is not None:
        credential.fallback_manual_login = bool(payload["fallback_manual_login"])
    if payload.get("disabled_channels") is not None:
        valid = {"auto", "yingdao", "manual"}
        credential.disabled_channels = [
            item for item in (payload["disabled_channels"] or []) if item in valid
        ]
    if "platform_id" in payload:
        credential.platform_id = int(payload["platform_id"]) if payload["platform_id"] else None
        if credential.platform_id is None:
            credential.platform = payload.get("platform") or ""
        else:
            _apply_platform(credential, db, credential.platform_id)
    credential.updated_at = now()
    db.commit()
    audit(db, request, user.username, "修改平台账号", credential.name)
    return credential.to_dict()


@router.delete("/credentials/{credential_id}")
def delete_credential(
    credential_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    credential = db.get(Credential, credential_id)
    if not credential:
        raise HTTPException(404, "账号不存在")
    db.delete(credential)
    db.commit()
    audit(db, request, user.username, "删除平台账号", credential.name)
    return {"ok": True}


@router.post("/credentials/{credential_id}/reveal")
def reveal_credential(
    credential_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    credential = db.get(Credential, credential_id)
    if not credential:
        raise HTTPException(404, "账号不存在")
    return credential.to_dict(reveal=True)


@router.get("/credentials/export")
def export_credentials(
    with_password: str = "0",
    user: User = Depends(require_admin),
    db: Session = Depends(db_session),
):
    """导出凭证。默认脱敏，with_password=1 时包含明文密码（仅管理员）。"""
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    extra_keys: list[str] = []
    rows = db.query(Credential).order_by(Credential.id).all()
    for item in rows:
        for key in decrypt_json(item.extra_enc).keys():
            if key not in extra_keys:
                extra_keys.append(key)
    writer.writerow(CSV_HEADER + extra_keys)
    for item in rows:
        extra = decrypt_json(item.extra_enc)
        writer.writerow(
            [
                item.name,
                item.platform,
                item.shop_name,
                item.username,
                decrypt_text(item.password_enc) if with_password == "1" else "",
                item.remark,
            ]
            + [extra.get(key, "") for key in extra_keys]
        )
    buffer.seek(0)
    return PlainTextResponse(
        "\ufeff" + buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": content_disposition("店铺账号.csv")},
    )


@router.post("/credentials/import")
def import_credentials(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """从 CSV 文本批量导入/更新凭证（首行表头，额外列自动成为扩展字段）。"""
    text = (payload.get("text") or "").lstrip("\ufeff")
    if not text.strip():
        raise HTTPException(400, "CSV 内容为空")
    reader = csv.DictReader(io.StringIO(text))
    created, updated = 0, 0
    for row in reader:
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items() if k}
        name = row.get("名称") or row.get("name") or ""
        if not name:
            continue
        extra = {
            key: value
            for key, value in row.items()
            if key not in CSV_HEADER and key.lower() not in ("name", "password") and value
        }
        credential = db.query(Credential).filter(Credential.name == name).first()
        if credential:
            credential.platform = row.get("平台") or credential.platform
            credential.shop_name = row.get("店铺") or credential.shop_name
            credential.username = row.get("账号") or credential.username
            if row.get("密码"):
                credential.password_enc = encrypt_text(row["密码"])
            if extra:
                merged = decrypt_json(credential.extra_enc)
                merged.update(extra)
                credential.extra_enc = encrypt_json(merged)
            credential.remark = row.get("备注") or credential.remark
            updated += 1
        else:
            db.add(
                Credential(
                    name=name,
                    platform=row.get("平台") or "",
                    shop_name=row.get("店铺") or "",
                    username=row.get("账号") or "",
                    password_enc=encrypt_text(row.get("密码") or ""),
                    extra_enc=encrypt_json(extra),
                    remark=row.get("备注") or "",
                )
            )
            created += 1
    db.commit()
    audit(db, request, user.username, "导入凭证", f"新增 {created} / 更新 {updated}")
    return {"created": created, "updated": updated}


# --------------------------------------------------------------------------- #
# 公司数据库
# --------------------------------------------------------------------------- #
@router.get("/datasources/kinds")
def datasource_kinds(_: User = Depends(current_user)):
    """数据库类型 + 本机驱动是否已就绪（安装脚本已内置全部驱动，缺失时会给出安装命令）。"""
    status = db_executor.driver_status()
    result = []
    for item in KINDS:
        info = dict(item)
        driver = status.get(item["value"], {})
        info["driver_ready"] = bool(driver.get("installed"))
        info["driver_version"] = driver.get("version", "")
        info["driver_module"] = driver.get("module", "")
        info["driver_error"] = driver.get("error", "")
        info["install_hint"] = db_executor.DRIVER_HINT.get(item["value"], "")
        result.append(info)
    return result


def _datasource_dict(db: Session, ds: DataSource) -> dict:
    """带「连接状态 + 引用统计」的数据库配置字典（与列表接口保持一致）。"""
    data = ds.to_dict()
    data["connected"] = ds.last_test_ok is True
    data["script_count"] = db.query(Script).filter(Script.datasource_id == ds.id).count()
    data["pipeline_count"] = sum(
        1
        for (config,) in db.query(Pipeline.config).all()
        if int(((config or {}).get("db") or {}).get("datasource_id") or 0) == ds.id
    )
    return data


@router.get("/datasources")
def list_datasources(_: User = Depends(current_user), db: Session = Depends(db_session)):
    """数据库配置列表：带「连接状态」与「被多少任务 / 取数管道引用」。"""
    script_counts = dict(
        db.query(Script.datasource_id, func.count(Script.id)).group_by(Script.datasource_id).all()
    )
    # 取数管道把目标库写在 config.db 里，数量不多，直接遍历统计
    pipeline_counts: dict[int, int] = {}
    for row in db.query(Pipeline.id, Pipeline.config).all():
        target = ((row[1] or {}).get("db") or {}).get("datasource_id")
        if target:
            pipeline_counts[int(target)] = pipeline_counts.get(int(target), 0) + 1
    result = []
    for ds in db.query(DataSource).order_by(DataSource.id.desc()).all():
        data = ds.to_dict()
        data["connected"] = ds.last_test_ok is True
        data["script_count"] = script_counts.get(ds.id, 0)
        data["pipeline_count"] = pipeline_counts.get(ds.id, 0)
        result.append(data)
    return result


@router.post("/datasources")
def create_datasource(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请填写数据源名称")
    if db.query(DataSource).filter(DataSource.name == name).first():
        raise HTTPException(400, "该名称已存在")
    ds = DataSource(
        name=name,
        kind=payload.get("kind") or "mysql",
        host=payload.get("host") or "",
        port=int(payload.get("port") or 0),
        database=payload.get("database") or "",
        username=payload.get("username") or "",
        password_enc=encrypt_text(payload.get("password") or ""),
        options=payload.get("options") or {},
        read_only=bool(payload.get("read_only", True)),
        enabled=bool(payload.get("enabled", True)),
        remark=payload.get("remark") or "",
    )
    db.add(ds)
    db.commit()
    audit(db, request, user.username, "新建数据源", name)
    return _datasource_dict(db, ds)


@router.put("/datasources/{datasource_id}")
def update_datasource(
    datasource_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    for field in ("name", "kind", "host", "database", "username", "remark"):
        if payload.get(field) is not None:
            setattr(ds, field, payload[field])
    if payload.get("port") is not None:
        ds.port = int(payload["port"] or 0)
    if payload.get("password"):
        ds.password_enc = encrypt_text(payload["password"])
    if payload.get("options") is not None:
        ds.options = payload["options"]
    if payload.get("read_only") is not None:
        ds.read_only = bool(payload["read_only"])
    if payload.get("enabled") is not None:
        ds.enabled = bool(payload["enabled"])
    ds.updated_at = now()
    db.commit()
    db_executor.dispose(ds.id)
    audit(db, request, user.username, "修改数据源", ds.name)
    return _datasource_dict(db, ds)


@router.delete("/datasources/{datasource_id}")
def delete_datasource(
    datasource_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    db_executor.dispose(ds.id)
    db.delete(ds)
    db.commit()
    audit(db, request, user.username, "删除数据源", ds.name)
    return {"ok": True}


@router.post("/datasources/{datasource_id}/test")
def test_datasource(
    datasource_id: int,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    ok, message = db_executor.test_connection(ds)
    ds.last_test_at = now()
    ds.last_test_ok = ok
    ds.last_test_msg = message[:480]
    db.commit()
    return {"ok": ok, "message": message}


@router.post("/datasources/{datasource_id}/connect")
def connect_datasource(
    datasource_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """建立连接：真连一次库并记录连接状态（成功后顺带返回库里有多少张表）。"""
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据库配置不存在")
    ok, message = db_executor.test_connection(ds)
    tables = 0
    if ok:
        try:
            tables = len(db_executor.list_tables(ds))
        except Exception:
            tables = 0
    ds.last_test_at = now()
    ds.last_test_ok = ok
    ds.last_test_msg = message[:480]
    db.commit()
    audit(db, request, user.username, "连接数据库", ds.name, "成功" if ok else f"失败：{message[:200]}")
    return {"ok": ok, "message": message, "tables": tables, "datasource": _datasource_dict(db, ds)}


@router.post("/datasources/{datasource_id}/disconnect")
def disconnect_datasource(
    datasource_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    """断开连接：释放连接池，任务再复用该库时会自动重连。"""
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据库配置不存在")
    db_executor.dispose(ds.id)
    ds.last_test_ok = None
    ds.last_test_msg = "已断开连接"
    db.commit()
    audit(db, request, user.username, "断开数据库", ds.name)
    return {"ok": True, "datasource": _datasource_dict(db, ds)}


@router.post("/datasources/{datasource_id}/query")
def query_datasource(
    datasource_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    sql = payload.get("sql") or ""
    if not sql.strip():
        raise HTTPException(400, "SQL 不能为空")
    try:
        result = db_executor.execute_query(ds, sql, payload.get("params") or {}, int(payload.get("limit") or 500))
    except (PermissionError, RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(400, f"执行失败: {exc}") from exc
    audit(db, request, user.username, "执行 SQL", ds.name, sql[:300])
    return result


@router.get("/datasources/{datasource_id}/tables")
def datasource_tables(
    datasource_id: int,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    try:
        return db_executor.list_tables(ds)
    except Exception as exc:
        raise HTTPException(400, f"读取表失败: {exc}") from exc


@router.get("/datasources/{datasource_id}/describe")
def datasource_describe(
    datasource_id: int,
    table: str,
    _: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    ds = db.get(DataSource, datasource_id)
    if not ds:
        raise HTTPException(404, "数据源不存在")
    try:
        return db_executor.describe_table(ds, table)
    except Exception as exc:
        raise HTTPException(400, f"读取表结构失败: {exc}") from exc


# --------------------------------------------------------------------------- #
# 执行节点
# --------------------------------------------------------------------------- #
@router.get("/workers")
def list_workers(_: User = Depends(current_user), db: Session = Depends(db_session)):
    workers = db.query(Worker).order_by(Worker.id).all()
    result = []
    for worker in workers:
        data = worker.to_dict()
        data["running_count"] = (
            db.query(Run).filter(Run.worker_id == worker.id, Run.status == "running").count()
        )
        data["is_local"] = worker.name == settings.local_worker_name
        result.append(data)
    return result


@router.post("/workers")
def create_worker(
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "请填写节点名称")
    if db.query(Worker).filter(Worker.name == name).first():
        raise HTTPException(400, "节点名称已存在")
    worker = Worker(
        worker_key=random_key(),
        name=name,
        tags=split_tags(payload.get("tags")) or ["python"],
        concurrency=int(payload.get("concurrency") or 1),
        status="offline",
        enabled=bool(payload.get("enabled", True)),
        remark=payload.get("remark") or "",
    )
    db.add(worker)
    db.commit()
    audit(db, request, user.username, "新建执行节点", name)
    return worker.to_dict(with_key=True)


@router.put("/workers/{worker_id}")
def update_worker(
    worker_id: int,
    payload: dict,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    worker = db.get(Worker, worker_id)
    if not worker:
        raise HTTPException(404, "节点不存在")
    if payload.get("name"):
        worker.name = payload["name"]
    if payload.get("tags") is not None:
        worker.tags = split_tags(payload["tags"])
    if payload.get("concurrency") is not None:
        worker.concurrency = max(1, int(payload["concurrency"]))
        # 本机节点的并发数由「系统设置」统一驱动（每轮调度都会回写），
        # 在节点页改也要落回设置，否则下次调度就被覆盖回去了。
        if worker.name == settings.local_worker_name:
            runtime_config.set_setting(db, "local_worker_concurrency", worker.concurrency)
    if payload.get("remark") is not None:
        worker.remark = payload["remark"]
    if payload.get("enabled") is not None:
        worker.enabled = bool(payload["enabled"])
        worker.status = "offline" if not worker.enabled else worker.status
    db.commit()
    audit(db, request, user.username, "修改执行节点", worker.name)
    return worker.to_dict(with_key=True)


@router.post("/workers/{worker_id}/reset-key")
def reset_worker_key(
    worker_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    worker = db.get(Worker, worker_id)
    if not worker:
        raise HTTPException(404, "节点不存在")
    worker.worker_key = random_key()
    db.commit()
    audit(db, request, user.username, "重置节点令牌", worker.name)
    return worker.to_dict(with_key=True)


@router.delete("/workers/{worker_id}")
def delete_worker(
    worker_id: int,
    request: Request,
    user: User = Depends(require_operator),
    db: Session = Depends(db_session),
):
    worker = db.get(Worker, worker_id)
    if not worker:
        raise HTTPException(404, "节点不存在")
    if worker.name == settings.local_worker_name:
        raise HTTPException(400, "本机执行节点不可删除，请在系统设置中停用")
    db.delete(worker)
    db.commit()
    audit(db, request, user.username, "删除执行节点", worker.name)
    return {"ok": True}
