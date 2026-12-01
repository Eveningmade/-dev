"""运行结果通知：企业微信/钉钉/飞书群机器人、飞书多维表格、在线表格、写公司数据库、邮件、通用 Webhook。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import smtplib
import time
from datetime import datetime
from email.header import Header
from email.mime.text import MIMEText
from typing import Any
from urllib.parse import quote_plus

import requests
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from ..models import DataSource, Notification, NotifyRule, Run
from ..security import decrypt_json
from . import db_executor, runtime_config

TIMEOUT = 15

STATUS_TEXT = {
    "queued": "排队中",
    "running": "执行中",
    "success": "成功",
    "failed": "失败",
    "timeout": "超时",
    "canceled": "已取消",
}

EVENT_MAP = {
    "success": {"success"},
    "failed": {"failed"},
    "timeout": {"timeout"},
    "canceled": {"canceled"},
    "any": {"success", "failed", "timeout", "canceled"},
}

# 前端据此渲染各通道的动态表单
CHANNEL_SCHEMA: list[dict] = [
    {
        "value": "wecom",
        "label": "企业微信群机器人",
        "icon": "wecom",
        "desc": "群设置 → 群机器人 → 添加 → 复制 Webhook 地址",
        "fields": [
            {"key": "webhook", "label": "Webhook 地址", "type": "password", "required": True,
             "placeholder": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx"},
        ],
    },
    {
        "value": "dingtalk",
        "label": "钉钉群机器人",
        "icon": "dingtalk",
        "desc": "支持加签安全设置；留空 secret 表示使用自定义关键词模式",
        "fields": [
            {"key": "webhook", "label": "Webhook 地址", "type": "password", "required": True,
             "placeholder": "https://oapi.dingtalk.com/robot/send?access_token=xxx"},
            {"key": "secret", "label": "加签密钥 secret", "type": "password", "required": False},
        ],
    },
    {
        "value": "feishu",
        "label": "飞书群机器人",
        "icon": "feishu",
        "desc": "支持签名校验；也可直接使用无签名的 Webhook",
        "fields": [
            {"key": "webhook", "label": "Webhook 地址", "type": "password", "required": True,
             "placeholder": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx"},
            {"key": "secret", "label": "签名校验 secret", "type": "password", "required": False},
        ],
    },
    {
        "value": "feishu_bitable",
        "label": "飞书多维表格",
        "icon": "table",
        "desc": "自动创建应用 open.feishu.cn → 开发者后台，需开通 bitable 权限；建议把应用加为多维表格协作者",
        "fields": [
            {"key": "app_id", "label": "应用 App ID", "type": "text", "required": True, "placeholder": "cli_xxx"},
            {"key": "app_secret", "label": "应用 App Secret", "type": "password", "required": True},
            {"key": "app_token", "label": "多维表格 app_token", "type": "text", "required": True,
             "placeholder": "bascnxxxx，来自表格 URL /base/xxxx"},
            {"key": "table_id", "label": "数据表 table_id", "type": "text", "required": True, "placeholder": "tblxxxx"},
            {"key": "fields", "label": "字段映射", "type": "kv", "required": False,
             "help": "左：表格列名；右：取值模板，如 {script_name}、{status_text}、{result.订单数}",
             "default": {"任务": "{script_name}", "状态": "{status_text}", "耗时": "{duration}",
                         "开始时间": "{started_at}", "详情": "{result_json}"}},
        ],
    },
    {
        "value": "feishu_sheet",
        "label": "飞书在线表格",
        "icon": "table",
        "desc": "按行追加写入固定在线表格；range 形如 sheetId!A:E（sheetId 在表格 URL 的 ?sheet= 后面）",
        "fields": [
            {"key": "app_id", "label": "应用 App ID", "type": "text", "required": True},
            {"key": "app_secret", "label": "应用 App Secret", "type": "password", "required": True},
            {"key": "spreadsheet_token", "label": "表格 token", "type": "text", "required": True,
             "placeholder": "shtcnxxxx，来自表格 URL /sheets/xxxx"},
            {"key": "range", "label": "写入范围", "type": "text", "required": True, "placeholder": "5c2a1b!A:E"},
            {"key": "columns", "label": "列取值模板", "type": "list", "required": False,
             "help": "按列顺序填写取值模板",
             "default": ["{finished_at}", "{script_name}", "{status_text}", "{duration}", "{result_json}"]},
        ],
    },
    {
        "value": "database",
        "label": "写入公司数据库",
        "icon": "database",
        "desc": "把运行结果写入固定结果表，需先配置数据源",
        "fields": [
            {"key": "datasource_id", "label": "数据源", "type": "datasource", "required": True},
            {"key": "table", "label": "目标表名", "type": "text", "required": True, "placeholder": "rpa_run_result"},
            {"key": "fields", "label": "字段映射", "type": "kv", "required": False,
             "help": "左：数据库字段；右：取值模板",
             "default": {"run_id": "{run_id}", "script_name": "{script_name}", "status": "{status}",
                         "started_at": "{started_at}", "finished_at": "{finished_at}",
                         "duration_ms": "{duration_ms}", "result": "{result_json}"}},
        ],
    },
    {
        "value": "webhook",
        "label": "通用 Webhook",
        "icon": "webhook",
        "desc": "以 POST JSON 方式推送到自有接口（如内部 IM / 工单系统）",
        "fields": [
            {"key": "url", "label": "接口地址", "type": "text", "required": True},
            {"key": "method", "label": "请求方法", "type": "select", "required": False,
             "options": ["POST", "PUT"], "default": "POST"},
            {"key": "headers", "label": "自定义请求头", "type": "kv", "required": False,
             "help": "例如 Authorization: Bearer xxx"},
            {"key": "body", "label": "请求体模板(JSON)", "type": "code", "required": False,
             "default": "{\n  \"任务\": \"{script_name}\",\n  \"状态\": \"{status_text}\",\n  \"结束时间\": \"{finished_at}\",\n  \"结果\": {result_json}\n}"},
        ],
    },
    {
        "value": "email",
        "label": "邮件通知",
        "icon": "email",
        "desc": "SMTP 邮件，适合发给负责人",
        "fields": [
            {"key": "smtp_host", "label": "SMTP 服务器", "type": "text", "required": True, "placeholder": "smtp.exmail.qq.com"},
            {"key": "smtp_port", "label": "端口", "type": "number", "required": True, "default": 465},
            {"key": "smtp_user", "label": "账号", "type": "text", "required": True},
            {"key": "smtp_password", "label": "密码/授权码", "type": "password", "required": True},
            {"key": "use_ssl", "label": "使用 SSL", "type": "bool", "required": False, "default": True},
            {"key": "to", "label": "收件人", "type": "text", "required": True, "help": "多个用英文逗号分隔"},
        ],
    },
]


# --------------------------------------------------------------------------- #
# 模板渲染
# --------------------------------------------------------------------------- #
def _dotted(data: Any, path: str) -> Any:
    cur = data
    for part in path.split("."):
        if isinstance(cur, dict):
            cur = cur.get(part)
        elif isinstance(cur, list) and part.isdigit():
            cur = cur[int(part)] if int(part) < len(cur) else None
        else:
            return None
    return cur


def render_template(tpl: str, run: Run) -> str:
    """把模板里的占位符替换为运行数据。未知占位符保留原样。"""
    if not isinstance(tpl, str):
        return tpl
    started = run.started_at or run.queued_at
    finished = run.finished_at or datetime.now()
    duration_ms = run.duration_ms or (
        int((finished - started).total_seconds() * 1000) if started and finished else 0
    )
    from ..config import settings

    base_url = settings.public_host or ""
    if base_url and not base_url.startswith("http"):
        base_url = f"http://{base_url}"
    ctx = {
        "run_id": run.id,
        "script_id": run.script_id,
        "script_name": run.script_name,
        "script_code": run.script_code,
        "script_type": run.script_type,
        "version": run.script_version,
        "status": run.status,
        "status_text": STATUS_TEXT.get(run.status, run.status),
        "trigger_type": run.trigger_type,
        "triggered_by": run.triggered_by,
        "worker": run.worker_name,
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S") if started else "",
        "finished_at": finished.strftime("%Y-%m-%d %H:%M:%S") if finished else "",
        "duration": f"{duration_ms / 1000:.1f}s",
        "duration_ms": duration_ms,
        "exit_code": run.exit_code if run.exit_code is not None else "",
        "error": run.error or "",
        "result_json": json.dumps(run.result, ensure_ascii=False) if run.result is not None else "{}",
        "run_url": f"{base_url}/#/runs/{run.id}" if base_url else "",
    }
    out = tpl
    for key, value in ctx.items():
        out = out.replace("{" + key + "}", "" if value is None else str(value))
    # 支持 {result.xxx}
    import re

    def _sub(match: re.Match) -> str:
        value = _dotted(run.result or {}, match.group(1))
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    return re.sub(r"\{result\.([A-Za-z0-9_.]+)\}", _sub, out)


def build_message(run: Run, rule: NotifyRule | None = None) -> tuple[str, str]:
    title_tpl = (rule.title_template if rule and rule.title_template else "【{status_text}】{script_name}")
    title = render_template(title_tpl, run)
    duration = render_template("{duration}", run)
    lines = [
        f"**任务**：{run.script_name}（{run.script_code} v{run.script_version}）",
        f"**状态**：{STATUS_TEXT.get(run.status, run.status)}",
        f"**耗时**：{duration}",
        f"**触发**：{run.trigger_type} / {run.triggered_by or '-'}",
        f"**节点**：{run.worker_name or '-'}",
        f"**时间**：{render_template('{started_at}', run)} ~ {render_template('{finished_at}', run)}",
    ]
    if run.error:
        lines.append(f"**错误**：{(run.error or '')[:500]}")
    if run.result is not None and (rule is None or rule.include_result):
        body = json.dumps(run.result, ensure_ascii=False, indent=2)
        if len(body) > 1500:
            body = body[:1500] + "\n... (已截断)"
        lines.append(f"**结果**：\n```\n{body}\n```")
    lines.append(f"**编号**：#{run.id}")
    return title, "\n".join(lines)


def _plain_text(title: str, markdown: str) -> str:
    import re

    text = re.sub(r"\*\*(.+?)\*\*", r"\1", markdown)
    return f"{title}\n{text.replace('```', '')}"


# --------------------------------------------------------------------------- #
# 各通道实现
# --------------------------------------------------------------------------- #
def _post_json(url: str, payload: dict, headers: dict | None = None) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _dingtalk_sign(secret: str) -> str:
    timestamp = str(round(time.time() * 1000))
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(secret.encode(), string_to_sign.encode(), hashlib.sha256).digest()
    return f"&timestamp={timestamp}&sign={quote_plus(base64.b64encode(digest).decode())}"


def _feishu_sign(secret: str, timestamp: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _send_wecom(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_dingtalk(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_feishu(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_webhook(cfg: dict, run: Run) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _feishu_token(cfg: dict) -> str:
    # 示例版：核心实现已移除
    return ""


def _send_feishu_bitable(cfg: dict, run: Run) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_feishu_sheet(cfg: dict, run: Run) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_database(db: Session, cfg: dict, run: Run) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def _send_email(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


# --------------------------------------------------------------------------- #
def send(db: Session, notification: Notification, run: Run, rule: NotifyRule | None = None) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def dispatch_run_notifications(db: Session, run: Run) -> list[dict]:
    # 示例版：核心实现已移除
    return []


def _send_text(db: Session, notification: Notification, title: str, markdown: str) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def notify_text(
    db: Session,
    *,
    title: str,
    markdown: str,
    script_id: int | None = None,
    pipeline_id: int | None = None,
) -> list[dict]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")


def test_notification(db: Session, notification: Notification) -> tuple[bool, str]:
    # 示例版：核心实现已移除
    return (False, "示例版未实现：通知发送")
