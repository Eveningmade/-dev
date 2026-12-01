"""运行期配置：可在界面上修改、覆盖 config.Settings 默认值的键值。"""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from ..models import SystemSetting

EDITABLE_KEYS = {
    "yingdao_cli",
    "yingdao_run_template",
    "python_exe",
    "default_timeout",
    "local_worker_enabled",
    "local_worker_concurrency",
    "worker_poll_interval",
    "public_host",
    "login_fallback_manual",
    "login_manual_timeout",
}


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    row = db.get(SystemSetting, key)
    if row is None:
        return getattr(settings, key, default)
    return row.value


def get_effective(db: Session, key: str) -> str:
    value = get_setting(db, key, "")
    return "" if value is None else str(value)


def set_setting(db: Session, key: str, value: Any) -> None:
    row = db.get(SystemSetting, key)
    text = "" if value is None else str(value)
    if row is None:
        db.add(SystemSetting(key=key, value=text))
    else:
        row.value = text
    db.commit()


def all_settings(db: Session) -> dict:
    result = {}
    for key in sorted(EDITABLE_KEYS):
        result[key] = get_effective(db, key)
    # 补充只读信息
    result["data_dir"] = str(settings.data_dir)
    result["port"] = settings.port
    return result


def get_bool(db: Session, key: str, default: bool = False) -> bool:
    value = get_setting(db, key, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("1", "true", "yes", "on", "")


def get_int(db: Session, key: str, default: int = 0, minimum: int = 0) -> int:
    try:
        return max(minimum, int(get_effective(db, key) or default))
    except (TypeError, ValueError):
        return default


def local_worker_concurrency(db: Session) -> int:
    try:
        return max(1, int(get_effective(db, "local_worker_concurrency") or settings.local_worker_concurrency))
    except ValueError:
        return settings.local_worker_concurrency


def default_timeout(db: Session) -> int:
    try:
        return max(10, int(get_effective(db, "default_timeout") or settings.default_timeout))
    except ValueError:
        return settings.default_timeout


def poll_interval(db: Session) -> int:
    try:
        return max(1, int(get_effective(db, "worker_poll_interval") or settings.worker_poll_interval))
    except ValueError:
        return settings.worker_poll_interval
