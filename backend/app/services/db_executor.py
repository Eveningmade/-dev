"""公司数据库连接与查询执行。"""
from __future__ import annotations

import importlib
import re
from typing import Any
from urllib.parse import quote_plus

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from ..models import DataSource
from ..security import decrypt_text

DEFAULT_PORTS = {
    "mysql": 3306,
    "postgres": 5432,
    "sqlserver": 1433,
    "oracle": 1521,
}

DRIVER_HINT = {
    "mysql": "pip install PyMySQL",
    "postgres": "pip install psycopg2-binary",
    "sqlserver": "pip install pymssql",
    "oracle": "pip install oracledb",
}

# 各数据库类型对应的驱动模块与发行包名（平台安装时已内置安装）
DRIVER_MODULES = {
    "mysql": ("pymysql", "PyMySQL"),
    "postgres": ("psycopg2", "psycopg2-binary"),
    "sqlserver": ("pymssql", "pymssql"),
    "oracle": ("oracledb", "oracledb"),
    "sqlite": ("sqlite3", "内置"),
}

_engine_cache: dict[int, tuple[str, Engine]] = {}


def _driver_version(module_name: str, package: str, module) -> str:
    if module_name == "sqlite3":
        return f"Python 内置 · SQLite {getattr(module, 'sqlite_version', '')}".strip()
    try:
        from importlib.metadata import version as dist_version

        return dist_version(package)
    except Exception:
        pass
    for attr in ("__version__", "version"):
        value = getattr(module, attr, None)
        if isinstance(value, str) and value:
            return value
    return ""


def driver_status() -> dict[str, dict]:
    """本机数据库驱动可用情况：{kind: {module, package, installed, version, error}}。

    用于「数据库配置」页提示驱动是否就绪，也可作为部署自检（安装脚本已内置全部驱动）。
    """
    result: dict[str, dict] = {}
    for kind, (module_name, package) in DRIVER_MODULES.items():
        info = {"module": module_name, "package": package, "installed": False, "version": "", "error": ""}
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # pragma: no cover - 取决于部署环境
            info["error"] = str(exc)[:200]
        else:
            info["installed"] = True
            info["version"] = _driver_version(module_name, package, module)
        result[kind] = info
    return result


def drivers_ready() -> bool:
    return all(item["installed"] for item in driver_status().values())


def build_url(ds: DataSource) -> str:
    kind = (ds.kind or "mysql").lower()
    password = quote_plus(decrypt_text(ds.password_enc) or "")
    user = quote_plus(ds.username or "")
    host = ds.host or "127.0.0.1"
    port = ds.port or DEFAULT_PORTS.get(kind, 0)
    database = ds.database or ""
    opts = ds.options or {}

    if kind == "mysql":
        extra = opts.get("query") or "charset=utf8mb4"
        return f"mysql+pymysql://{user}:{password}@{host}:{port}/{database}?{extra}"
    if kind == "postgres":
        return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{database}"
    if kind == "sqlserver":
        # 连接字符集用 utf8：pymssql/FreeTDS 会把 Python 字符串正确转换成服务器排序规则（如 Chinese_PRC）
        # 的字节；读取时驱动不做反向转换，由 _repair_gbk_text 按需把 latin-1 形态的中文还原（见下）。
        # 可在「高级选项」里改，例如 {"charset":"cp936"}。
        charset = str(opts.get("charset") or "utf8").strip()
        suffix = f"?charset={charset}" if charset else ""
        return f"mssql+pymssql://{user}:{password}@{host}:{port}/{database}{suffix}"
    if kind == "oracle":
        service = opts.get("service_name") or database
        return f"oracle+oracledb://{user}:{password}@{host}:{port}/?service_name={service}"
    if kind == "sqlite":
        return f"sqlite:///{database}"
    raise ValueError(f"暂不支持的数据库类型: {kind}")


def get_engine(ds: DataSource) -> Engine:
    url = build_url(ds)
    cached = _engine_cache.get(ds.id)
    if cached and cached[0] == url:
        return cached[1]
    if cached:
        cached[1].dispose()
    try:
        engine = create_engine(
            url,
            pool_pre_ping=True,
            pool_recycle=1800,
            pool_size=2,
            max_overflow=4,
            connect_args={"connect_timeout": int((ds.options or {}).get("connect_timeout", 8))}
            if (ds.kind or "").lower() in ("mysql", "postgres")
            else {},
        )
    except ModuleNotFoundError as exc:
        raise RuntimeError(f"缺少数据库驱动：{exc.name}，请执行 {DRIVER_HINT.get((ds.kind or '').lower(), '')}") from exc
    except Exception as exc:  # pragma: no cover - 驱动配置错误
        raise RuntimeError(str(exc)) from exc
    _engine_cache[ds.id] = (url, engine)
    return engine


def dispose(ds_id: int | None = None) -> None:
    if ds_id is None:
        for _, engine in _engine_cache.values():
            engine.dispose()
        _engine_cache.clear()
        return
    cached = _engine_cache.pop(ds_id, None)
    if cached:
        cached[1].dispose()


def test_connection(ds: DataSource) -> tuple[bool, str]:
    try:
        engine = get_engine(ds)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True, "连接成功"
    except Exception as exc:
        return False, str(exc)[:480]


_WRITE_PREFIX = re.compile(
    r"^\s*(insert|update|delete|drop|truncate|alter|create|replace|merge|grant|revoke)\b", re.IGNORECASE
)


def is_write_sql(sql: str) -> bool:
    return bool(_WRITE_PREFIX.match(sql or ""))


def repair_sqlserver_text(value: Any) -> Any:
    """SQL Server 的中文还原：varchar 列的中文在 pymssql 下会以 latin-1 形态返回。

    * 已经是正常 Unicode（nvarchar）→ `encode('latin-1')` 会失败，原样返回；
    * 纯 ASCII → 编解码结果一致，原样返回；
    * 只有「按 latin-1 还原成 GBK 后确实是中文、而原值里没有中文」时才替换，避免改坏正常拉丁文。
    """
    if not isinstance(value, str) or not value:
        return value
    try:
        data = value.encode("latin-1")
    except UnicodeEncodeError:
        return value
    try:
        fixed = data.decode("gbk")
    except UnicodeDecodeError:
        return value
    if any("\u4e00" <= ch <= "\u9fff" for ch in fixed) and not any(
        "\u4e00" <= ch <= "\u9fff" for ch in value
    ):
        return fixed
    return value


def _normalize_rows(rows, limit: int, repair_text: bool = False) -> tuple[list[str], list[list[Any]]]:
    columns: list[str] = []
    data: list[list[Any]] = []
    for index, row in enumerate(rows):
        if index >= limit:
            break
        if not columns:
            columns = list(row._mapping.keys())
        values = [_jsonable(v) for v in row]
        if repair_text:
            values = [repair_sqlserver_text(v) for v in values]
        data.append(values)
    return columns, data


def _jsonable(value: Any) -> Any:
    from datetime import date, datetime, time
    from decimal import Decimal

    if value is None or isinstance(value, (int, float, str, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return f"<binary {len(value)} bytes>"
    return str(value)


def execute_query(
    ds: DataSource, sql: str, params: dict | None = None, limit: int = 2000
) -> dict:
    if ds.read_only and is_write_sql(sql):
        raise PermissionError("该数据源已设置为只读，禁止执行写操作")
    engine = get_engine(ds)
    with engine.connect() as conn:
        result = conn.execute(text(sql), params or {})
        if result.returns_rows:
            columns, rows = _normalize_rows(result, limit, repair_text=(ds.kind == "sqlserver"))
            return {"columns": columns, "rows": rows, "rowcount": len(rows), "truncated": len(rows) >= limit}
        conn.commit()
        return {"columns": [], "rows": [], "rowcount": result.rowcount, "truncated": False}


def list_tables(ds: DataSource) -> list[dict]:
    engine = get_engine(ds)
    inspector = inspect(engine)
    schema = (ds.options or {}).get("schema") or None
    repair = ds.kind == "sqlserver"
    tables = inspector.get_table_names(schema=schema)
    return [{"name": repair_sqlserver_text(t) if repair else t, "schema": schema} for t in sorted(tables)]


def describe_table(ds: DataSource, table: str) -> list[dict]:
    engine = get_engine(ds)
    inspector = inspect(engine)
    schema = (ds.options or {}).get("schema") or None
    repair = ds.kind == "sqlserver"
    return [
        {
            "name": repair_sqlserver_text(col["name"]) if repair else col["name"],
            "type": str(col["type"]),
            "nullable": col.get("nullable", True),
            "comment": (repair_sqlserver_text(col.get("comment")) if repair else col.get("comment")) or "",
        }
        for col in inspector.get_columns(table, schema=schema)
    ]
