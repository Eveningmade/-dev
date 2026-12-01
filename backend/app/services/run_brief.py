"""运行看板的轻量摘要。

任务的 result 里常带接口原始响应、预览行，一条几十 KB；看板一次要看十几天的
全部任务，直接读大字段会把页面拖死（现在几 MB，几百个管道后就是几百 MB）。
任务结束时就顺手把看板要用的几个值抽到 runs.result_brief，看板只读这一列。
"""
from __future__ import annotations

from typing import Any

# (result 里的中文键, brief 里的字段名)
_INGEST_KEYS = (
    ("抓取条数", "fetched"),
    ("提取条数", "extracted"),
    ("入库成功", "written"),
    ("在线表成功", "online_written"),
)


def label_of(ref: str) -> str:
    """账号标识 → 展示名：Cookie 存储表引用取子店铺名，其余原样。"""
    ref = str(ref or "").strip()
    if ref.startswith("cookie_store|"):
        return ref.split("|")[-1] or ref
    return ref


def _result_of(result: Any) -> dict:
    """兼容 result / result.result 两种包装。"""
    data = result or {}
    if isinstance(data, dict) and isinstance(data.get("result"), dict):
        data = data["result"]
    return data if isinstance(data, dict) else {}


def _int_or_none(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def build_brief(
    params: dict | None,
    result: Any,
    credential_name: str = "",
    pipeline_name: str = "",
) -> dict:
    """从 params / result 里抽取看板需要的字段，字段都很小。"""
    params = params if isinstance(params, dict) else {}
    config = params.get("_pipeline") or {}
    config = config if isinstance(config, dict) else {}
    request = config.get("request") or {}
    request = request if isinstance(request, dict) else {}

    ref = str(request.get("account") or "").strip()
    if ref:
        label = label_of(ref)
    else:
        account = params.get("_account") or {}
        label = str(account.get("name") or "") if isinstance(account, dict) else ""
        label = label or credential_name or pipeline_name or "默认账号"

    data = _result_of(result)
    brief: dict[str, Any] = {
        "account_ref": ref,
        "account_label": label,
        "business_date": str(config.get("_backfill_date") or "").strip()[:10],
        "business_month": str(config.get("_backfill_month") or "").strip()[:7],
        "has_result": bool(data),
        "dry_run": bool(data.get("试运行")) if data else False,
        "target_table": str(data.get("目标表") or "").strip(),
        "online_table": str(data.get("在线表目标") or "").strip(),
        "error": str(data.get("error") or "")[:200],
        # 完整性校验：接口声明的总数、是否抓全
        "expected": _int_or_none(data.get("接口总数")),
        "complete": data.get("抓取完整") if isinstance(data.get("抓取完整"), bool) else None,
        # 按天抓取的任务：一次运行覆盖多天，看板要把这一条铺到每一天
        "business_dates": [
            str(day)[:10] for day in (data.get("业务日期") or []) if str(day).strip()
        ][:400],
    }
    for key, name in _INGEST_KEYS:
        brief[name] = _int_or_none(data.get(key))
    return brief
