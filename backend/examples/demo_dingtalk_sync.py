# -*- coding: utf-8 -*-
"""示例-钉钉在线表同步（演示「读取钉钉在线表 → 取数 → 回写钉钉 + 群消息通知」的写法）。

依赖「系统设置 → 集成凭据 → 钉钉开放平台」里配好的 CorpId / AppKey / AppSecret / 群机器人。
导入到平台后可以直接运行，参数说明：

    workbook_id  钉钉表格 ID（表格 URL 里的那串）
    sheet_id     工作表 ID 或标题，默认 Sheet1
    read_range   读取区域，默认 A1:D20
    write_cell   回写起始单元格，默认 F2
    notify       是否发群消息通知，默认 1（0 关闭）

脚本演示了三件事：
1. 读钉钉在线表格（`dt.sheet_read`）；
2. 把结果回写回表格（`dt.sheet_write`）；
3. 顺手发一条群消息（`dt.notify_text`），也可以用 `dt.send_work_notice` 发给具体的人。
"""
import json

import sp_sdk


def main():
    base_url = sp_sdk.get("base_url") or "http://127.0.0.1:8000"
    workbook_id = sp_sdk.get("workbook_id") or ""
    sheet_id = sp_sdk.get("sheet_id") or "Sheet1"
    read_range = sp_sdk.get("read_range") or "A1:D20"
    write_cell = sp_sdk.get("write_cell") or "F2"
    notify = str(sp_sdk.get("notify") or "1") not in ("0", "false", "False")

    dt = sp_sdk.dingtalk()
    sp_sdk.log("钉钉集成凭据：corp_id=%s，群机器人=%s"
               % (dt.config.get("corp_id") or "-", "已配置" if dt.robot_url() else "未配置"))

    # 1) 读在线表（workbookId 为空时用命令行的演示数据，方便直接试跑）
    if workbook_id:
        rows = dt.sheet_read(workbook_id, sheet_id, read_range)
        sp_sdk.log("从钉钉在线表读到 %s 行" % len(rows or []))
    else:
        rows = [["订单号", "金额", "状态"], ["MO20261012001", 199.0, "已发货"]]
        sp_sdk.log("未填 workbook_id，使用演示数据")

    # 2) 取数（这里用平台内置的模拟取数接口，真实脚本换成自己的接口即可）
    session = sp_sdk.session(sp_sdk.get("account") or None)
    try:
        payload = session.get(base_url + "/mock/api/orders", params={"page": 1, "size": 5}).json()
        orders = (payload.get("data") or {}).get("orders") or []
    except Exception as exc:  # 演示脚本：取数失败也继续回写，方便看效果
        sp_sdk.log("取数失败（%s），跳过取数" % exc)
        orders = []
    sp_sdk.progress(60)
    sp_sdk.log("取到 %d 条订单" % len(orders))

    # 3) 回写钉钉在线表：把取数结果写到指定单元格（没取到数据时回写读到的行，方便直接试跑看效果）
    summary = "订单同步完成：读 %d 行、取数 %d 条" % (len(rows or []), len(orders))
    body = [[item.get("订单号"), item.get("金额"), item.get("状态")] for item in orders] or (rows or [])
    if workbook_id:
        if body:
            dt.sheet_write(workbook_id, sheet_id, write_cell, body)
            sp_sdk.log("已回写 %d 行到 %s!%s" % (len(body), sheet_id, write_cell))
        else:
            sp_sdk.log("没有可回写的数据")
    else:
        sp_sdk.log("未填 workbook_id，跳过回写")

    # 4) 群消息通知
    if notify:
        try:
            dt.notify_text("【脚本运行平台】" + summary)
            sp_sdk.log("已发送钉钉群通知")
        except Exception as exc:
            sp_sdk.log("群通知发送失败：%s" % exc)

    sp_sdk.progress(100)
    sp_sdk.result(读取行数=len(rows or []), 取数条数=len(orders), 概要=summary,
                  结果=json.dumps(orders[:3], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
