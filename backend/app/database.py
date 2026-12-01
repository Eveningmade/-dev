"""数据库引擎与会话。"""
from __future__ import annotations

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

_is_sqlite = settings.database_url.startswith("sqlite")

engine = create_engine(
    settings.database_url,
    echo=False,
    future=True,
    pool_pre_ping=True,
    connect_args={"check_same_thread": False, "timeout": 30} if _is_sqlite else {},
)

if _is_sqlite:

    @event.listens_for(engine, "connect")
    def _sqlite_pragma(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def init_db() -> None:
    from . import models  # noqa: F401  确保模型完成注册

    Base.metadata.create_all(engine)
    migrate()


def migrate() -> list[str]:
    """轻量自动迁移：给已存在的表补齐新增字段（无需 Alembic）。"""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    added: list[str] = []
    for table in Base.metadata.sorted_tables:
        if not inspector.has_table(table.name):
            continue
        existing = {col["name"] for col in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing or column.primary_key:
                continue
            col_type = column.type.compile(dialect=engine.dialect)
            ddl = f'ALTER TABLE {table.name} ADD COLUMN "{column.name}" {col_type}'
            default = _column_default_sql(column)
            if default is not None:
                ddl += f" DEFAULT {default}"
            try:
                with engine.begin() as conn:
                    conn.execute(text(ddl))
                added.append(f"{table.name}.{column.name}")
            except Exception as exc:  # pragma: no cover
                print(f"[migrate] 跳过 {table.name}.{column.name}: {exc}")
    if added:
        print(f"[migrate] 已补充字段: {', '.join(added)}")

    indexes = (
        "CREATE INDEX IF NOT EXISTS idx_runs_status_queued ON runs(status, queued_at)",
        "CREATE INDEX IF NOT EXISTS idx_runs_pipeline_id_id ON runs(pipeline_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_runs_queued_at ON runs(queued_at)",
    )
    for ddl in indexes:
        try:
            with engine.begin() as conn:
                conn.execute(text(ddl))
        except Exception as exc:  # pragma: no cover - 老库/特殊方言可能不支持
            print(f"[migrate] 跳过索引: {exc}")
    return added


def _column_default_sql(column) -> str | None:
    default = column.default
    if default is None or default.is_callable:
        return None
    value = default.arg
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def get_session():
    """FastAPI 依赖：请求级数据库会话。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def session_scope():
    """脚本/后台线程用：`with session_scope() as db:`"""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        db = SessionLocal()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    return _cm()
