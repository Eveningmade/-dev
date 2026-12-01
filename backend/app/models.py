"""数据模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import backref, relationship

from .database import Base


def now() -> datetime:
    return datetime.now()


def iso(value: datetime | None) -> str | None:
    return value.strftime("%Y-%m-%d %H:%M:%S") if isinstance(value, datetime) else None


# --------------------------------------------------------------------------- #
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    display_name = Column(String(64), default="")
    password_hash = Column(String(255), nullable=False)
    role = Column(String(16), default="operator")  # admin / operator / viewer
    department = Column(String(64), default="")  # 部门标签：财务 / 电商 / 运营 …
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=now)
    last_login_at = Column(DateTime)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role,
            "department": self.department or "",
            "is_active": self.is_active,
            "created_at": iso(self.created_at),
            "last_login_at": iso(self.last_login_at),
        }


# --------------------------------------------------------------------------- #
class Script(Base):
    """可运行的脚本（由影刀脚本 / Python 脚本 / SQL 转换导入而来）。"""

    __tablename__ = "scripts"

    id = Column(Integer, primary_key=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    type = Column(String(16), default="python")  # python / yingdao / sql
    category = Column(String(64), default="默认分组")
    description = Column(Text, default="")
    tags = Column(JSON, default=list)
    version = Column(Integer, default=1)
    entrypoint = Column(String(255), default="")
    package_dir = Column(String(512), default="")
    params_template = Column(JSON, default=dict)
    required_credentials = Column(JSON, default=list)  # ["淘宝主账号", ...]
    sql_text = Column(Text, default="")  # type=sql 时的语句
    datasource_id = Column(Integer, ForeignKey("datasources.id"))
    worker_tags = Column(JSON, default=list)  # 需要具备哪些标签的节点才能跑
    timeout_seconds = Column(Integer, default=1800)
    concurrency_limit = Column(Integer, default=0)  # 0 = 不限
    enabled = Column(Boolean, default=True)
    builtin = Column(String(16), default="")  # 非空=平台内置脚本（登录/检测），不在脚本列表显示
    source_filename = Column(String(255), default="")
    created_by = Column(String(64), default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self, with_files: bool = False) -> dict:
        data = {
            "id": self.id,
            "code": self.code,
            "name": self.name,
            "type": self.type,
            "category": self.category,
            "description": self.description,
            "tags": self.tags or [],
            "version": self.version,
            "entrypoint": self.entrypoint,
            "params_template": self.params_template or {},
            "required_credentials": self.required_credentials or [],
            "sql_text": self.sql_text or "",
            "datasource_id": self.datasource_id,
            "worker_tags": self.worker_tags or [],
            "timeout_seconds": self.timeout_seconds,
            "concurrency_limit": self.concurrency_limit,
            "enabled": self.enabled,
            "builtin": self.builtin or "",
            "source_filename": self.source_filename,
            "created_by": self.created_by,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }
        if with_files:
            data["package_dir"] = self.package_dir
        return data


class Pipeline(Base):
    """接口取数管道：请求接口 → 提取 JSON 字段 → （可选）Python 处理 → 写库。"""

    __tablename__ = "pipelines"

    id = Column(Integer, primary_key=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    category = Column(String(64), default="默认分组")
    app_tags = Column(JSON, default=list)  # 应用标签：允许访问的部门列表
    description = Column(Text, default="")
    config = Column(JSON, default=dict)  # request / paging / extract / process / db / output
    enabled = Column(Boolean, default=True)
    created_by = Column(String(64), default="")
    last_run_id = Column(Integer)
    last_run_at = Column(DateTime)
    last_status = Column(String(16), default="")
    last_rows = Column(Integer, default=0)
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)
    # 回收站：删除只打标记，7 天后由定时任务彻底清除
    deleted_at = Column(DateTime, index=True)
    deleted_by = Column(String(64), default="")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "code": self.code,
            "name": self.name,
            "category": self.category,
            "app_tags": self.app_tags or [],
            "description": self.description,
            "config": self.config or {},
            "enabled": self.enabled,
            "created_by": self.created_by,
            "last_run_id": self.last_run_id,
            "last_run_at": iso(self.last_run_at),
            "last_status": self.last_status,
            "last_rows": self.last_rows or 0,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "deleted_at": iso(self.deleted_at),
            "deleted_by": self.deleted_by or "",
        }


class ScriptVersion(Base):
    __tablename__ = "script_versions"

    id = Column(Integer, primary_key=True)
    script_id = Column(Integer, ForeignKey("scripts.id", ondelete="CASCADE"), index=True)
    version = Column(Integer, default=1)
    package_dir = Column(String(512), default="")
    note = Column(String(255), default="")
    source_filename = Column(String(255), default="")
    created_by = Column(String(64), default="")
    created_at = Column(DateTime, default=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "script_id": self.script_id,
            "version": self.version,
            "note": self.note,
            "source_filename": self.source_filename,
            "created_by": self.created_by,
            "created_at": iso(self.created_at),
        }


# --------------------------------------------------------------------------- #
class Run(Base):
    """一次脚本执行记录。"""

    __tablename__ = "runs"

    id = Column(Integer, primary_key=True)
    batch_id = Column(String(36), default="", index=True)
    kind = Column(String(16), default="run", index=True)  # run=业务运行 / login=登录 / check=登录态检测
    script_id = Column(Integer, ForeignKey("scripts.id", ondelete="SET NULL"), index=True)
    script_code = Column(String(64), default="")
    script_name = Column(String(128), default="")
    script_type = Column(String(16), default="python")
    script_version = Column(Integer, default=1)

    platform_id = Column(Integer, ForeignKey("platforms.id", ondelete="SET NULL"), index=True)
    platform_name = Column(String(128), default="")
    credential_id = Column(Integer, ForeignKey("credentials.id", ondelete="SET NULL"), index=True)
    credential_name = Column(String(64), default="")

    status = Column(String(16), default="queued", index=True)
    # queued / running / success / failed / timeout / canceled
    trigger_type = Column(String(16), default="manual")  # manual / schedule / api / retry / auto
    triggered_by = Column(String(64), default="")

    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="SET NULL"), index=True)
    pipeline_name = Column(String(128), default="")

    params = Column(JSON, default=dict)  # 用户传入参数（凭证引用已替换前的原始值）
    worker_id = Column(Integer, ForeignKey("workers.id", ondelete="SET NULL"))
    worker_name = Column(String(64), default="")

    priority = Column(Integer, default=0)
    timeout_seconds = Column(Integer, default=0)  # 0 = 用脚本默认
    # 该任务额外要求节点具备的标签（例如人工登录只允许在平台所在机器执行）
    required_tags = Column(JSON, default=list)
    queued_at = Column(DateTime, default=now, index=True)
    claimed_at = Column(DateTime)
    started_at = Column(DateTime)
    finished_at = Column(DateTime)
    duration_ms = Column(Integer, default=0)

    progress = Column(Integer, default=0)
    exit_code = Column(Integer)
    result = Column(JSON)
    # 看板用的轻量摘要（账号、业务日期、入库条数等）：避免看板去读上面那个大 JSON
    result_brief = Column(JSON, default=dict)
    error = Column(Text, default="")
    log_file = Column(String(512), default="")
    log_size = Column(Integer, default=0)
    notified = Column(Boolean, default=False)

    def to_dict(self, with_result: bool = True) -> dict:
        data = {
            "id": self.id,
            "batch_id": self.batch_id,
            "kind": self.kind or "run",
            "platform_id": self.platform_id,
            "platform_name": self.platform_name or "",
            "credential_id": self.credential_id,
            "credential_name": self.credential_name or "",
            "script_id": self.script_id,
            "script_code": self.script_code,
            "script_name": self.script_name,
            "script_type": self.script_type,
            "script_version": self.script_version,
            "status": self.status,
            "trigger_type": self.trigger_type,
            "triggered_by": self.triggered_by,
            "params": self.params or {},
            "pipeline_id": self.pipeline_id,
            "pipeline_name": self.pipeline_name or "",
            "worker_id": self.worker_id,
            "worker_name": self.worker_name,
            "timeout_seconds": self.timeout_seconds or 0,
            "required_tags": self.required_tags or [],
            "queued_at": iso(self.queued_at),
            "claimed_at": iso(self.claimed_at),
            "started_at": iso(self.started_at),
            "finished_at": iso(self.finished_at),
            "duration_ms": self.duration_ms or 0,
            "progress": self.progress or 0,
            "exit_code": self.exit_code,
            "error": self.error or "",
            "log_size": self.log_size or 0,
            "notified": self.notified,
        }
        if with_result:
            data["result"] = self.result
        return data


# --------------------------------------------------------------------------- #
class Schedule(Base):
    __tablename__ = "schedules"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), nullable=False)
    script_id = Column(Integer, ForeignKey("scripts.id", ondelete="CASCADE"), index=True)
    # 接口取数管道的定时：pipeline_id / pipeline_ids 有值时跑管道（script_id 为空），否则跑脚本
    # pipeline_ids 支持同一平台下多选，pipeline_id 保留首个用于兼容
    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="CASCADE"), index=True)
    pipeline_ids = Column(JSON, default=list)
    platform_name = Column(String(128), default="")
    cron = Column(String(64), default="0 9 * * *")  # 分 时 日 月 周
    params = Column(JSON, default=dict)
    enabled = Column(Boolean, default=True)
    # 上次任务还未结束时：skip=跳过本次 / queue=排队并发
    concurrency_policy = Column(String(16), default="skip")
    timeout_seconds = Column(Integer, default=0)  # 0 用脚本默认
    notification_rule_ids = Column(JSON, default=list)
    last_run_id = Column(Integer)
    last_run_at = Column(DateTime)
    next_run_at = Column(DateTime)
    last_status = Column(String(16), default="")
    created_by = Column(String(64), default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "script_id": self.script_id,
            "pipeline_id": self.pipeline_id,
            "pipeline_ids": self.pipeline_ids or [],
            "platform_name": self.platform_name or "",
            "cron": self.cron,
            "params": self.params or {},
            "enabled": self.enabled,
            "concurrency_policy": self.concurrency_policy,
            "timeout_seconds": self.timeout_seconds,
            "notification_rule_ids": self.notification_rule_ids or [],
            "last_run_id": self.last_run_id,
            "last_run_at": iso(self.last_run_at),
            "next_run_at": iso(self.next_run_at),
            "last_status": self.last_status,
            "created_by": self.created_by,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


# --------------------------------------------------------------------------- #
class Platform(Base):
    """登录平台：一个平台一套登录规则，账号按平台归集。"""

    __tablename__ = "platforms"

    id = Column(Integer, primary_key=True)
    code = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(128), nullable=False)
    category = Column(String(64), default="电商平台")
    login_url = Column(String(512), default="")
    home_url = Column(String(512), default="")
    # 登录模式：browser=无头浏览器抓 Cookie
    login_mode = Column(String(16), default="browser")
    # 登录步骤 DSL：[{"action":"goto","url":"..."},{"action":"fill","selector":"#u","value":"{{account.username}}"}, ...]
    login_steps = Column(JSON, default=list)
    # 登录成功判定：{"type":"element","value":"#user","timeout":60000} / {"type":"url","value":"/home"}
    success_check = Column(JSON, default=dict)
    # 登录态检测：{"type":"http","url":"...","status":200,"expect":"","not_expect":"login"}
    check_config = Column(JSON, default=dict)
    cookie_domains = Column(JSON, default=list)  # 只保留这些域名的 Cookie，空=全部
    cookie_names = Column(JSON, default=list)  # 只保留这些 Cookie 名，空=全部
    manual_timeout = Column(Integer, default=180)  # 需人工介入（滑块/验证码）时的等待秒数
    browser_channel = Column(String(16), default="auto")  # auto/chromium/msedge/chrome
    auto_check_interval = Column(Integer, default=0)  # 自动检测登录态间隔（分钟），0=不自动检测
    auto_relogin = Column(Boolean, default=True)  # 检测到失效时自动重新登录
    # 无头登录失败时自动转人工登录（弹出浏览器窗口）
    fallback_manual_login = Column(Boolean, default=True)
    # 人工登录在哪台机器上弹出窗口：local=平台所在机器 / any=任意具备 browser 标签的节点
    manual_node = Column(String(16), default="local")
    # 获取 Cookie 的通道顺序（逐级降级）：auto=无头自动登录 / yingdao=调用影刀流程 / manual=人工有头登录
    login_channels = Column(JSON, default=lambda: ["auto", "yingdao", "manual"])
    # 影刀登录流程的 HTTP 调用配置：
    # {url, method, headers, body, body_type, timeout, success_path, success_value,
    #  cookie_path, cookie_string_path, message_path}
    yingdao_api = Column(JSON, default=dict)
    # 取数任务发现 Cookie 失效时的等待时长（秒），超时后任务判失败并提醒人工
    cookie_wait_seconds = Column(Integer, default=900)
    # Cookie 来源：local=用账号自己登录得到的 Cookie；
    # cookie_store=运行时直接读「Cookie 落库」配置的存储表（同一登录共用 Cookie 的平台，
    # 例如广告平台B的子店铺共用主账号登录态，运维只维护表里那一行）
    cookie_source = Column(String(16), default="local")
    auto_login_cron = Column(String(64), default="")  # 定时自动登录该平台全部账号，cron 表达式
    enabled = Column(Boolean, default=True)
    remark = Column(String(255), default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self) -> dict:
        from .services.yingdao_login_source import public_api

        return {
            "id": self.id,
            "code": self.code,
            "name": self.name,
            "category": self.category,
            "login_url": self.login_url,
            "home_url": self.home_url,
            "login_mode": self.login_mode,
            "login_steps": self.login_steps or [],
            "success_check": self.success_check or {},
            "check_config": self.check_config or {},
            "cookie_domains": self.cookie_domains or [],
            "cookie_names": self.cookie_names or [],
            "manual_timeout": self.manual_timeout,
            "browser_channel": self.browser_channel or "auto",
            "auto_check_interval": self.auto_check_interval or 0,
            "auto_relogin": self.auto_relogin,
            "auto_login_cron": self.auto_login_cron or "",
            "cookie_source": self.cookie_source or "local",
            "fallback_manual_login": self.fallback_manual_login is not False,
            "manual_node": self.manual_node or "local",
            "login_channels": self.login_channels or ["auto", "yingdao", "manual"],
            # 影刀配置：只对外暴露「密钥是否已配置」，明文/密文都不返回
            "yingdao_api": public_api(self.yingdao_api),
            "cookie_wait_seconds": self.cookie_wait_seconds or 900,
            "enabled": self.enabled,
            "remark": self.remark,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


class Credential(Base):
    """平台账号：登录账号密码 + 无头浏览器登录得到的 Cookie（加密存储）。"""

    __tablename__ = "credentials"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), unique=True, nullable=False, index=True)
    platform_id = Column(Integer, ForeignKey("platforms.id", ondelete="SET NULL"), index=True)
    platform = Column(String(64), default="")  # 兼容旧数据：平台名称
    shop_name = Column(String(128), default="")
    username = Column(String(255), default="")
    password_enc = Column(Text, default="")
    extra_enc = Column(Text, default="")  # 附加字段：二次验证、支付密码、子账号等
    remark = Column(String(255), default="")
    enabled = Column(Boolean, default=True)

    # ---- 登录态与 Cookie ----
    login_status = Column(String(16), default="unknown")  # unknown/valid/invalid/logging
    cookie_enc = Column(Text, default="")
    cookie_count = Column(Integer, default=0)
    cookie_updated_at = Column(DateTime)
    cookie_expire_at = Column(DateTime)
    last_login_at = Column(DateTime)
    last_login_ok = Column(Boolean)
    last_login_msg = Column(String(512), default="")
    last_check_at = Column(DateTime)
    last_check_ok = Column(Boolean)
    last_check_msg = Column(String(512), default="")
    login_headless = Column(Boolean, default=True)  # False=有头模式（人工处理滑块/验证码）
    auto_relogin = Column(Boolean, default=True)
    # 无头登录失败时是否自动转人工登录（跟随平台设置）
    fallback_manual_login = Column(Boolean, default=True)
    # 该账号禁用的登录通道（如 ["yingdao"]），用于个别账号跳过某级降级
    disabled_channels = Column(JSON, default=list)
    last_used_at = Column(DateTime)
    # ---- 子账号（仓库切换） ----
    # 电商平台A这类账号可在登录态内切换「商家仓 / 寄售仓 / 严选商家仓」等仓库，
    # 每个仓库是一套独立 Cookie，建模为一个 is_sub=True 的子账号，挂在 parent_id 下。
    parent_id = Column(Integer, ForeignKey("credentials.id", ondelete="CASCADE"), index=True)
    is_sub = Column(Boolean, default=False)
    # 父账号下需要切换的仓库清单：[{name, code, switch:{...}}]
    warehouses = Column(JSON, default=list)
    # 子账号（仓库）列表：is_sub=True 且 parent_id 指向本账号（一对多自引用）
    subs = relationship(
        "Credential",
        cascade="all, delete-orphan",
        backref=backref("parent", remote_side=[id]),
    )
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self, reveal: bool = False, with_cookie: bool = False, with_subs: bool = False) -> dict:
        from .security import decrypt_json, decrypt_text

        data = {
            "id": self.id,
            "name": self.name,
            "platform_id": self.platform_id,
            "platform": self.platform,
            "shop_name": self.shop_name,
            "username": self.username,
            "password_set": bool(self.password_enc),
            "password": decrypt_text(self.password_enc) if reveal else "",
            "extra_keys": sorted((decrypt_json(self.extra_enc) or {}).keys()),
            "extra": decrypt_json(self.extra_enc) if reveal else {},
            "remark": self.remark,
            "enabled": self.enabled,
            "login_status": self.login_status or "unknown",
            "cookie_count": self.cookie_count or 0,
            "cookie_updated_at": iso(self.cookie_updated_at),
            "cookie_expire_at": iso(self.cookie_expire_at),
            "last_login_at": iso(self.last_login_at),
            "last_login_ok": self.last_login_ok,
            "last_login_msg": self.last_login_msg or "",
            "last_check_at": iso(self.last_check_at),
            "last_check_ok": self.last_check_ok,
            "last_check_msg": self.last_check_msg or "",
            "login_headless": self.login_headless is not False,
            "auto_relogin": self.auto_relogin is not False,
            "fallback_manual_login": self.fallback_manual_login is not False,
            "disabled_channels": self.disabled_channels or [],
            "parent_id": self.parent_id,
            "is_sub": self.is_sub is True,
            "warehouses": self.warehouses or [],
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
            "last_used_at": iso(self.last_used_at),
        }
        if with_subs:
            data["subs"] = [
                {
                    "id": s.id,
                    "name": s.name,
                    "shop_name": s.shop_name,
                    "warehouse": (decrypt_json(s.extra_enc) or {}).get("warehouse") or "",
                    "login_status": s.login_status or "unknown",
                    "cookie_count": s.cookie_count or 0,
                    "cookie_updated_at": iso(s.cookie_updated_at),
                    "enabled": s.enabled,
                    "remark": s.remark or "",
                }
                for s in (self.subs or [])
            ]
        if with_cookie:
            data["cookies"] = decrypt_json(self.cookie_enc) if self.cookie_enc else []
        return data


class DataSource(Base):
    """公司数据库连接。"""

    __tablename__ = "datasources"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), unique=True, nullable=False, index=True)
    kind = Column(String(16), default="mysql")  # mysql/postgres/sqlserver/oracle/sqlite
    host = Column(String(255), default="")
    port = Column(Integer, default=0)
    database = Column(String(128), default="")
    username = Column(String(128), default="")
    password_enc = Column(Text, default="")
    options = Column(JSON, default=dict)
    read_only = Column(Boolean, default=True)
    enabled = Column(Boolean, default=True)
    remark = Column(String(255), default="")
    last_test_at = Column(DateTime)
    last_test_ok = Column(Boolean)
    last_test_msg = Column(String(512), default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "username": self.username,
            "password_set": bool(self.password_enc),
            "options": self.options or {},
            "read_only": self.read_only,
            "enabled": self.enabled,
            "remark": self.remark,
            "last_test_at": iso(self.last_test_at),
            "last_test_ok": self.last_test_ok,
            "last_test_msg": self.last_test_msg,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


# --------------------------------------------------------------------------- #
class Notification(Base):
    """通知通道：群机器人 / 飞书多维表格 / 在线表格 / 写数据库 / 邮件 / 通用 Webhook。"""

    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), unique=True, nullable=False)
    channel = Column(
        String(24), default="wecom"
    )  # wecom / dingtalk / feishu / webhook / feishu_bitable / feishu_sheet / database / email
    config_enc = Column(Text, default="")
    enabled = Column(Boolean, default=True)
    remark = Column(String(255), default="")
    last_test_at = Column(DateTime)
    last_test_ok = Column(Boolean)
    last_test_msg = Column(String(512), default="")
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self, reveal: bool = False) -> dict:
        from .security import decrypt_json

        cfg = decrypt_json(self.config_enc)
        safe = dict(cfg)
        if not reveal:
            for key in ("webhook", "secret", "app_secret", "smtp_password", "password", "token", "url"):
                if key in safe and safe[key]:
                    safe[key] = "******"
        return {
            "id": self.id,
            "name": self.name,
            "channel": self.channel,
            "config": safe,
            "enabled": self.enabled,
            "remark": self.remark,
            "last_test_at": iso(self.last_test_at),
            "last_test_ok": self.last_test_ok,
            "last_test_msg": self.last_test_msg,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


class NotifyRule(Base):
    """通知规则：某个脚本(或全部)执行完成后按条件推送。"""

    __tablename__ = "notify_rules"

    id = Column(Integer, primary_key=True)
    name = Column(String(128), default="")
    script_id = Column(Integer, ForeignKey("scripts.id", ondelete="CASCADE"))  # 空 = 全部脚本
    pipeline_id = Column(Integer, ForeignKey("pipelines.id", ondelete="CASCADE"))  # 指定取数管道
    notification_ids = Column(JSON, default=list)
    events = Column(JSON, default=list)  # success / failed / timeout / canceled / any
    include_result = Column(Boolean, default=True)
    title_template = Column(String(255), default="")
    enabled = Column(Boolean, default=True)
    created_at = Column(DateTime, default=now)
    updated_at = Column(DateTime, default=now, onupdate=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "script_id": self.script_id,
            "pipeline_id": self.pipeline_id,
            "notification_ids": self.notification_ids or [],
            "events": self.events or [],
            "include_result": self.include_result,
            "title_template": self.title_template,
            "enabled": self.enabled,
            "created_at": iso(self.created_at),
            "updated_at": iso(self.updated_at),
        }


# --------------------------------------------------------------------------- #
class Worker(Base):
    """执行节点：安装了影刀的机器，通过 Agent 注册后可并行领取任务。"""

    __tablename__ = "workers"

    id = Column(Integer, primary_key=True)
    worker_key = Column(String(64), unique=True, nullable=False, index=True)
    name = Column(String(64), unique=True, nullable=False)
    host = Column(String(128), default="")
    ip = Column(String(64), default="")
    tags = Column(JSON, default=list)
    concurrency = Column(Integer, default=1)
    running = Column(Integer, default=0)
    status = Column(String(16), default="offline")  # online / offline / disabled
    version = Column(String(32), default="")
    enabled = Column(Boolean, default=True)
    remark = Column(String(255), default="")
    last_heartbeat = Column(DateTime)
    registered_at = Column(DateTime, default=now)

    def to_dict(self, with_key: bool = False) -> dict:
        data = {
            "id": self.id,
            "name": self.name,
            "host": self.host,
            "ip": self.ip,
            "tags": self.tags or [],
            "concurrency": self.concurrency,
            "running": self.running or 0,
            "status": self.status,
            "version": self.version,
            "enabled": self.enabled,
            "remark": self.remark,
            "last_heartbeat": iso(self.last_heartbeat),
            "registered_at": iso(self.registered_at),
        }
        if with_key:
            data["worker_key"] = self.worker_key
        return data


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True)
    username = Column(String(64), default="")
    action = Column(String(64), default="")
    target = Column(String(255), default="")
    detail = Column(Text, default="")
    ip = Column(String(64), default="")
    created_at = Column(DateTime, default=now, index=True)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "action": self.action,
            "target": self.target,
            "detail": self.detail,
            "ip": self.ip,
            "created_at": iso(self.created_at),
        }


class SystemSetting(Base):
    """运行期可改的配置（覆盖 settings 默认值）。"""

    __tablename__ = "system_settings"

    key = Column(String(64), primary_key=True)
    value = Column(Text, default="")
    updated_at = Column(DateTime, default=now, onupdate=now)


class PipelineNote(Base):
    """任务备注 / 页面截图：记录接口来源页面与核对信息，避免时间长了忘记出处。"""

    __tablename__ = "pipeline_notes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    pipeline_id = Column(Integer, nullable=False, index=True)
    kind = Column(String(16), nullable=False, default="note")  # note / image
    content = Column(Text, default="")       # 备注正文 或 截图原始文件名
    file_path = Column(Text, default="")     # 截图相对路径（相对 pipeline_notes 目录）
    created_at = Column(DateTime, default=now)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "pipeline_id": self.pipeline_id,
            "kind": self.kind,
            "content": self.content or "",
            "file_path": self.file_path or "",
            "created_at": iso(self.created_at),
        }


__all__ = [
    "PipelineNote",
    "User",
    "Script",
    "Pipeline",
    "ScriptVersion",
    "Run",
    "Schedule",
    "Platform",
    "Credential",
    "DataSource",
    "Notification",
    "NotifyRule",
    "Worker",
    "AuditLog",
    "SystemSetting",
    "now",
    "iso",
]
