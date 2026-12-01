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
    try:
        resp = requests.post(url, json=payload, headers=headers or {}, timeout=TIMEOUT)
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}: {resp.text[:300]}"
        return True, resp.text[:300]
    except Exception as exc:
        return False, str(exc)[:300]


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
    url = cfg.get("webhook", "")
    if cfg.get("mention_all", True):
        markdown += "\n<@all>"
    return _post_json(url, {"msgtype": "markdown", "markdown": {"content": f"**{title}**\n{markdown}"}})


def _send_dingtalk(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    url = cfg.get("webhook", "")
    if cfg.get("secret"):
        url += _dingtalk_sign(cfg["secret"])
    return _post_json(url, {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n{markdown}"}})


def _send_feishu(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": _plain_text(title, markdown)}}
    if cfg.get("secret"):
        timestamp = str(int(time.time()))
        payload["timestamp"] = timestamp
        payload["sign"] = _feishu_sign(cfg["secret"], timestamp)
    return _post_json(cfg.get("webhook", ""), payload)


def _send_webhook(cfg: dict, run: Run) -> tuple[bool, str]:
    body_tpl = cfg.get("body") or "{}"
    rendered = render_template(body_tpl, run)
    try:
        payload = json.loads(rendered)
    except json.JSONDecodeError:
        payload = {"text": rendered}
    headers = {k: render_template(str(v), run) for k, v in (cfg.get("headers") or {}).items()}
    method = (cfg.get("method") or "POST").upper()
    try:
        resp = requests.request(method, cfg.get("url", ""), json=payload, headers=headers, timeout=TIMEOUT)
        if resp.status_code >= 400:
            return False, f"HTTP {resp.status_code}: {resp.text[:300]}"
        return True, resp.text[:300]
    except Exception as exc:
        return False, str(exc)[:300]


def _feishu_token(cfg: dict) -> str:
    ok, body = _post_json(
        "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
        {"app_id": cfg.get("app_id", ""), "app_secret": cfg.get("app_secret", "")},
    )
    if not ok:
        raise RuntimeError(f"获取飞书 token 失败: {body}")
    data = json.loads(body)
    if data.get("code") != 0:
        raise RuntimeError(f"获取飞书 token 失败: {data.get('msg')}")
    return data["tenant_access_token"]


def _send_feishu_bitable(cfg: dict, run: Run) -> tuple[bool, str]:
    token = _feishu_token(cfg)
    fields = {}
    for name, tpl in (cfg.get("fields") or {}).items():
        fields[name] = render_template(str(tpl), run)
    url = (
        f"https://open.feishu.cn/open-apis/bitable/v1/apps/{cfg.get('app_token')}"
        f"/tables/{cfg.get('table_id')}/records/batch_create"
    )
    ok, body = _post_json(url, {"records": [{"fields": fields}]}, {"Authorization": f"Bearer {token}"})
    if not ok:
        return False, body
    data = json.loads(body)
    if data.get("code") != 0:
        return False, str(data.get("msg"))
    return True, "已写入多维表格"


def _send_feishu_sheet(cfg: dict, run: Run) -> tuple[bool, str]:
    token = _feishu_token(cfg)
    columns = cfg.get("columns") or []
    values = [[render_template(str(tpl), run) for tpl in columns]]
    url = (
        f"https://open.feishu.cn/open-apis/sheets/v2/spreadsheets/{cfg.get('spreadsheet_token')}/values_append"
    )
    ok, body = _post_json(
        url,
        {"valueRange": {"range": cfg.get("range", ""), "values": values}},
        {"Authorization": f"Bearer {token}"},
    )
    if not ok:
        return False, body
    data = json.loads(body)
    if data.get("code") != 0:
        return False, str(data.get("msg"))
    return True, "已追加到在线表格"


def _send_database(db: Session, cfg: dict, run: Run) -> tuple[bool, str]:
    ds = db.get(DataSource, int(cfg.get("datasource_id") or 0))
    if not ds:
        return False, "通知中配置的数据源不存在"
    table = cfg.get("table") or ""
    if not table:
        return False, "未配置目标表名"
    mapping = cfg.get("fields") or {}
    if not mapping:
        return False, "未配置字段映射"
    columns = ", ".join(mapping.keys())
    placeholders = ", ".join(f":v{i}" for i in range(len(mapping)))
    values = {f"v{i}": render_template(str(tpl), run) for i, tpl in enumerate(mapping.values())}
    sql = f"INSERT INTO {table} ({columns}) VALUES ({placeholders})"
    try:
        engine = db_executor.get_engine(ds)
        with engine.connect() as conn:
            conn.execute(sql_text(sql), values)
            conn.commit()
        return True, "已写入数据库"
    except Exception as exc:
        return False, str(exc)[:300]


def _send_email(cfg: dict, title: str, markdown: str) -> tuple[bool, str]:
    host = cfg.get("smtp_host", "")
    port = int(cfg.get("smtp_port") or 465)
    user = cfg.get("smtp_user", "")
    password = cfg.get("smtp_password", "")
    receivers = [x.strip() for x in str(cfg.get("to", "")).split(",") if x.strip()]
    if not receivers:
        return False, "未配置收件人"
    msg = MIMEText(markdown.replace("**", "").replace("```", ""), "plain", "utf-8")
    msg["Subject"] = Header(title, "utf-8")
    msg["From"] = user
    msg["To"] = ",".join(receivers)
    try:
        if cfg.get("use_ssl", True):
            server = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT)
        else:
            server = smtplib.SMTP(host, port, timeout=TIMEOUT)
            server.starttls()
        server.login(user, password)
        server.sendmail(user, receivers, msg.as_string())
        server.quit()
        return True, "邮件已发送"
    except Exception as exc:
        return False, str(exc)[:300]


# --------------------------------------------------------------------------- #
def send(db: Session, notification: Notification, run: Run, rule: NotifyRule | None = None) -> tuple[bool, str]:
    cfg = decrypt_json(notification.config_enc)
    title, markdown = build_message(run, rule)
    channel = notification.channel
    try:
        if channel == "wecom":
            return _send_wecom(cfg, title, markdown)
        if channel == "dingtalk":
            return _send_dingtalk(cfg, title, markdown)
        if channel == "feishu":
            return _send_feishu(cfg, title, markdown)
        if channel == "feishu_bitable":
            return _send_feishu_bitable(cfg, run)
        if channel == "feishu_sheet":
            return _send_feishu_sheet(cfg, run)
        if channel == "database":
            return _send_database(db, cfg, run)
        if channel == "webhook":
            return _send_webhook(cfg, run)
        if channel == "email":
            return _send_email(cfg, title, markdown)
        return False, f"未知通知通道: {channel}"
    except Exception as exc:
        return False, str(exc)[:300]


def dispatch_run_notifications(db: Session, run: Run) -> list[dict]:
    """按规则把运行结果推送到所有匹配的通知通道。"""
    rules = db.query(NotifyRule).filter(NotifyRule.enabled.is_(True)).all()
    results: list[dict] = []
    for rule in rules:
        if rule.pipeline_id and rule.pipeline_id != run.pipeline_id:
            continue
        if rule.script_id:
            if rule.script_id != run.script_id:
                continue
            if getattr(rule, "pipeline_id", None) is None and run.pipeline_id:
                # 脚本规则不匹配取数管道任务
                continue
        events = set(rule.events or []) or {"any"}
        allowed: set[str] = set()
        for event in events:
            allowed |= EVENT_MAP.get(event, set())
        if run.status not in allowed:
            continue
        for nid in rule.notification_ids or []:
            notification = db.get(Notification, nid)
            if not notification or not notification.enabled:
                continue
            ok, message = send(db, notification, run, rule)
            results.append(
                {"rule_id": rule.id, "notification_id": nid, "name": notification.name, "ok": ok, "message": message}
            )
    if results:
        db.commit()
    run.notified = True
    return results


def _send_text(db: Session, notification: Notification, title: str, markdown: str) -> tuple[bool, str]:
    """事件类提醒（无任务上下文）只走支持文本的通道。"""
    cfg = decrypt_json(notification.config_enc)
    channel = notification.channel
    try:
        if channel == "wecom":
            return _send_wecom(cfg, title, markdown)
        if channel == "dingtalk":
            return _send_dingtalk(cfg, title, markdown)
        if channel == "feishu":
            return _send_feishu(cfg, title, markdown)
        if channel == "email":
            return _send_email(cfg, title, markdown)
        if channel == "webhook":
            return _post_json(
                cfg.get("url", ""),
                {"title": title, "content": markdown, "text": f"{title}\n{markdown}", "event": "alert"},
                cfg.get("headers"),
            )
        return False, "该通道需要任务上下文，不支持事件类提醒"
    except Exception as exc:
        return False, str(exc)[:300]


def notify_text(
    db: Session,
    *,
    title: str,
    markdown: str,
    script_id: int | None = None,
    pipeline_id: int | None = None,
) -> list[dict]:
    """发送与任务无关的文本提醒（如 Cookie 失效、自动登录已发起）。"""
    rules = db.query(NotifyRule).filter(NotifyRule.enabled.is_(True)).all()
    results: list[dict] = []
    for rule in rules:
        if rule.pipeline_id and rule.pipeline_id != pipeline_id:
            continue
        if rule.script_id and script_id and rule.script_id != script_id:
            continue
        if rule.script_id and not script_id:
            continue
        sent: set[int] = set()
        for nid in rule.notification_ids or []:
            if nid in sent:
                continue
            sent.add(nid)
            notification = db.get(Notification, nid)
            if not notification or not notification.enabled:
                continue
            ok, message = _send_text(db, notification, title, markdown)
            results.append(
                {"rule_id": rule.id, "notification_id": nid, "name": notification.name, "ok": ok,
                 "message": message, "event": "alert"}
            )
    return results


def test_notification(db: Session, notification: Notification) -> tuple[bool, str]:
    cfg = decrypt_json(notification.config_enc)
    demo = Run(
        id=0,
        script_code="demo_script",
        script_name="通知通道连通性测试",
        script_type="python",
        script_version=1,
        status="success",
        trigger_type="manual",
        triggered_by="系统测试",
        worker_name="测试节点",
        started_at=datetime.now(),
        finished_at=datetime.now(),
        duration_ms=1234,
        exit_code=0,
        result={"message": "这是一条测试结果", "count": 1},
    )
    try:
        if notification.channel == "wecom":
            return _send_wecom(cfg, "通知通道测试", "这是一条来自脚本运行平台的测试消息。")
        if notification.channel == "dingtalk":
            return _send_dingtalk(cfg, "通知通道测试", "这是一条来自脚本运行平台的测试消息。")
        if notification.channel == "feishu":
            return _send_feishu(cfg, "通知通道测试", "这是一条来自脚本运行平台的测试消息。")
        if notification.channel == "feishu_bitable":
            return _send_feishu_bitable(cfg, demo)
        if notification.channel == "feishu_sheet":
            return _send_feishu_sheet(cfg, demo)
        if notification.channel == "database":
            return _send_database(db, cfg, demo)
        if notification.channel == "webhook":
            return _send_webhook(cfg, demo)
        if notification.channel == "email":
            return _send_email(cfg, "通知通道测试", "这是一条来自脚本运行平台的测试消息。")
        return False, "未知通道"
    except Exception as exc:
        return False, str(exc)[:300]
