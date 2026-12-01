"""配置中心：默认值 < config/<env>.yaml < 环境变量(SP_*) / .env。

约定：
- 敏感值一律用 `SecretStr`，日志/接口回显只会出现 ********；
- YAML 支持 `${ENV_VAR}` 占位符，运行时从环境变量注入，避免明文入库；
- 未被映射的业务段落（ai_providers / platform_credentials）原样保留在
  `settings.raw_config`，供后续接入而不污染核心配置。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from . import security

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BACKEND_DIR.parent
CONFIG_DIR = BACKEND_DIR / "config"

_ENV_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

# YAML 路径 -> Settings 字段
_YAML_KEYS: dict[tuple[str, ...], str] = {
    ("app", "name"): "app_name",
    ("app", "version"): "app_version",
    ("server", "host"): "host",
    ("server", "port"): "port",
    ("server", "public_host"): "public_host",
    ("security", "secret_key"): "secret_key",
    ("security", "token_expire_minutes"): "token_expire_minutes",
    ("security", "admin_username"): "admin_username",
    ("security", "admin_password"): "admin_password",
    ("database", "url"): "db_url",
    ("data", "dir"): "data_dir",
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SP_",
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "RPA 脚本运行平台"
    app_version: str = "1.0.0"

    # ---- 服务监听（0.0.0.0 = 局域网可访问）----
    host: str = "0.0.0.0"
    port: int = 8000
    # 供前端拼装"局域网访问地址"的提示用（留空则自动探测本机 IPv4）
    public_host: str = ""

    # ---- 安全（敏感值用 SecretStr，打印只显示 ********）----
    secret_key: SecretStr = SecretStr("sp-please-change-this-secret-key-32bytes")
    token_expire_minutes: int = 720
    admin_username: str = "admin"
    admin_password: SecretStr = SecretStr("change-me")

    # ---- 数据目录 ----
    data_dir: Path = BACKEND_DIR / "data"
    db_url: str = ""  # 留空 = SQLite(data/platform.db)

    # ---- 执行 ----
    default_timeout: int = 1800  # 单次执行默认超时（秒）
    max_log_bytes: int = 20 * 1024 * 1024  # 单个任务日志上限

    # 内置本机执行节点（平台所在机器直接跑脚本）
    local_worker_enabled: bool = True
    local_worker_name: str = "本机执行节点"
    local_worker_concurrency: int = 3

    # ---- 影刀（YingDao / ShadowBot）命令行适配 ----
    yingdao_cli: str = ""
    yingdao_run_template: str = (
        '"{cli}" console task run --app-id {app_id} --inputs-file "{params}" --wait-timeout {timeout}'
    )
    python_exe: str = ""
    worker_poll_interval: int = 3
    login_fallback_manual: bool = True
    login_manual_timeout: int = 300

    # ---- 配置来源（诊断用）----
    config_file: str = ""
    raw_config: dict[str, Any] = {}

    # ---- 敏感值取用 ----
    @property
    def secret_key_plain(self) -> str:
        return self.secret_key.get_secret_value()

    @property
    def admin_password_plain(self) -> str:
        return self.admin_password.get_secret_value()

    @property
    def database_url(self) -> str:
        if self.db_url:
            return self.db_url
        return f"sqlite:///{(self.data_dir / 'platform.db').as_posix()}"

    @property
    def packages_dir(self) -> Path:
        return self.data_dir / "packages"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def files_dir(self) -> Path:
        return self.data_dir / "files"

    @property
    def pipeline_notes_dir(self) -> Path:
        """任务截图目录：收进运行数据目录，便于整体备份与清理。"""
        return self.data_dir / "任务截图"

    @property
    def web_dir(self) -> Path:
        """旧版前端（原生 JS），后端在此挂载 /static。"""
        return PROJECT_ROOT / "frontend-legacy"

    @property
    def test_output_dir(self) -> Path:
        """测试产物统一目录：Excel/截图/临时 json 等，可整目录删除。"""
        return PROJECT_ROOT / "test-output"

    def ensure_dirs(self) -> None:
        for path in (
            self.data_dir,
            self.packages_dir,
            self.logs_dir,
            self.files_dir,
            self.pipeline_notes_dir,
            self.test_output_dir,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def safe_dump(self) -> dict[str, Any]:
        """可安全写日志/返回接口的配置快照（敏感值已脱敏）。"""
        data = {
            "app_name": self.app_name,
            "app_version": self.app_version,
            "host": self.host,
            "port": self.port,
            "public_host": self.public_host,
            "secret_key": security.mask_secret(self.secret_key),
            "token_expire_minutes": self.token_expire_minutes,
            "admin_username": self.admin_username,
            "admin_password": security.mask_secret(self.admin_password),
            "data_dir": str(self.data_dir),
            "database_url": security.mask_url(self.database_url),
            "config_file": self.config_file,
            "ai_providers": security.mask_dict(self.raw_config.get("ai_providers") or {}),
            "platform_credentials": security.mask_dict(self.raw_config.get("platform_credentials") or {}),
        }
        return data


def _expand(value: Any) -> Any:
    """展开 ${ENV_VAR}；变量缺失时返回 None 表示"未配置，跳过"。"""
    if not isinstance(value, str):
        return value
    missing = False

    def repl(match: re.Match[str]) -> str:
        nonlocal missing
        found = os.environ.get(match.group(1))
        if found is None:
            missing = True
            return ""
        return found

    expanded = _ENV_PLACEHOLDER.sub(repl, value)
    return None if missing else expanded


def _flatten(data: dict, prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    flat: dict[tuple[str, ...], Any] = {}
    for key, value in (data or {}).items():
        path = prefix + (str(key),)
        if isinstance(value, dict):
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


def resolve_config_file() -> Path | None:
    """按 SP_CONFIG_FILE > SP_ENV > 约定文件名 的顺序定位配置文件。"""
    explicit = os.environ.get("SP_CONFIG_FILE")
    if explicit:
        path = Path(explicit)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path if path.exists() else None

    env = (os.environ.get("SP_ENV") or os.environ.get("SP_ENVIRONMENT") or "dev").strip()
    for name in (f"config.{env}.yaml", "config.dev.yaml", "config.yaml"):
        candidate = CONFIG_DIR / name
        if candidate.exists():
            return candidate
    return None


def load_yaml_config(path: Path | None) -> dict[str, Any]:
    """读取 YAML，并把可映射项注入环境变量（已存在的 SP_* 优先，不覆盖）。"""
    if not path or not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    if not isinstance(data, dict):
        return {}

    flat = _flatten(data)
    for yaml_path, field in _YAML_KEYS.items():
        if yaml_path not in flat:
            continue
        value = _expand(flat[yaml_path])
        if value is None or value == "":
            continue
        os.environ.setdefault(f"SP_{field.upper()}", str(value))
    return data


_CONFIG_PATH = resolve_config_file()
_RAW_CONFIG = load_yaml_config(_CONFIG_PATH)

settings = Settings(raw_config=_RAW_CONFIG, config_file=str(_CONFIG_PATH or ""))
settings.ensure_dirs()
