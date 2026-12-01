# -*- coding: utf-8 -*-
"""接口取数管道：内置运行器源码。

平台把这段源码注入成内置脚本 `_builtin_pipeline`，运行时由参数 `_pipeline`
（管道配置）驱动，完成：

    请求接口（分页） → 原样打印/保存返回 JSON → 按路径提取数组 → 只保留指定字段
    → （可选）执行 Python 代码处理 → 按字段映射写入数据库 → 下一页

脚本只依赖标准库（HTTP 用 urllib），写库时才需要 SQLAlchemy 与对应数据库驱动。
"""
from __future__ import annotations

PIPELINE_SCRIPT_NAME = "接口取数管道（内置）"
PIPELINE_SCRIPT_CODE = "_builtin_pipeline"

PIPELINE_SOURCE = r'''# -*- coding: utf-8 -*-
# -*- coding: utf-8 -*-
"""接口取数管道（示例版空壳）：只演示参数与结果契约，不实现真实取数。"""
import sys

try:
    import sp_sdk
except Exception:  # pragma: no cover
    sp_sdk = None

PARAMS = getattr(sp_sdk, "PARAMS", {}) or {}
CFG = PARAMS.get("_pipeline") or {}
ACCOUNT = CFG.get("_account") or PARAMS.get("_account") or {}
SOURCE = CFG.get("source") or {}
PAGING = CFG.get("paging") or {}


def log(message):
    print("[pipeline] %s" % message, flush=True)


def main():
    log("示例版：取数执行逻辑已移除，仅保留参数与结果契约")
    log("管道：%s" % (CFG.get("name") or "-"))
    log("来源：%s" % (SOURCE.get("type") or "http"))
    log("账号：%s" % (ACCOUNT.get("name") or "-"))
    log("日期区间：%s ~ %s" % (PAGING.get("date_start") or "-", PAGING.get("date_end") or "-"))
    if sp_sdk is not None and hasattr(sp_sdk, "progress"):
        sp_sdk.progress(100)
    if sp_sdk is not None and hasattr(sp_sdk, "result"):
        sp_sdk.result({
            "示例版": True,
            "说明": "取数逻辑未实现，仅返回空结果",
            "提取条数": 0,
            "入库成功": 0,
            "请求次数": 0,
        })
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

PIPELINE_DEFAULT_CONFIG: dict = {
    "name": "",
    # 数据来源：http=调接口取数；yingdao=调影刀流程（输出参数里放 JSON 行数据）
    "source": {
        "type": "http",
        "schedule_uuid": "",
        "robot_uuid": "",
        "output_param": "",
        "params": [],
        "poll_interval": 5,
        "wait_timeout": 600,
    },
    "request": {
        "url": "",
        "method": "GET",
        "headers": {},
        "params": {},
        "body": "",
        "body_type": "none",
        "timeout": 30,
        "retry": 1,
        "retry_delay": 2,
        "verify_ssl": True,
        "account": "",
        # 可选：先请求一个「令牌页」再正则提取令牌，请求参数/请求体里用 {{token}} 引用
        "token": {"url": "", "regex": ""},
    },
    "paging": {
        "mode": "none",
        "param": "page",
        "page_size_param": "",
        "page_size": 0,
        "start": 1,
        "start_offset": 0,
        "max_pages": 1,
        "max_rows": 0,
        "cursor_path": "",
        "cursor_param": "cursor",
        "stop_when_total": "",
        "stop_when_empty": True,
        "delay": 0,
        # mode=date 时用：不填 = 只跑前一天；填了就按区间逐天抓取
        "date_start": "",
        "date_end": "",
    },
    "extract": {"path": "", "keys": [], "flatten": True},
    "process": {"enabled": False, "timing": "all", "code": ""},
    "db": {
        "enabled": False,
        "datasource_id": 0,
        "table": "",
        "mode": "all",
        "mapping": [],
        # 自定义数据列：抓取数据里没有、需要运行期补的列（业务日期/店铺/平台等）
        "columns": [],
        "sql": "",
        "batch_size": 500,
        "truncate_before": False,
        # 入库前按这些列删除已有数据（默认 子店铺名称 + 业务日期），避免库里出现重复行
        "delete_before": False,
        "delete_keys": ["sub_shop_name", "statistical_date"],
        "dry_run": False,
        # 允许入库 0 行：有些任务当天本来就没数据（休息日等），勾选后看板不按异常算
        "allow_empty": False,
    },
    # 在线表（钉钉）写入：与「入库」独立，可同时开启
    "online_table": {
        "enabled": False,
        "account": "",            # 钉钉应用账号：在「平台账号」里创建「钉钉」平台账号，扩展字段填 appKey/appSecret
        "workbook_id": "",        # 在线表格 workbookId（表格 URL 中取）
        "sheet_id": "",           # 工作表 sheetId / 标题
        "write_mode": "overwrite",  # overwrite=覆盖原数据 / append=追加到末尾
        "header": True,           # 首行是否写表头（列名）
        "start_row": 1,           # 数据起始行（header=True 时表头占 start_row 行的上一行）
    },
    "output": {"log_json_chars": 4000, "preview_rows": 50, "save_raw": True, "save_result": True},
}
