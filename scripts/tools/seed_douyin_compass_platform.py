# -*- coding: utf-8 -*-
"""幂等写入「内容平台C-数据罗盘」平台（影刀开放接口登录通道）。

业务背景：内容平台C数据罗盘要先登录内容平台C商家后台、再跳转罗盘，登录态与内容平台C商家后台不是同一套 Cookie，
必须单独占一条平台记录 —— Cookie 落库时按 `platform.name` 写 `platform_name`，
取数管道用 `cookie_store|内容平台C-数据罗盘|<店铺>` 才能读到。

用法::

    python scripts/tools/seed_douyin_compass_platform.py            # 写入 / 更新
    python scripts/tools/seed_douyin_compass_platform.py --dry-run  # 只打印将要写入的配置

脚本可重复执行：平台已存在时只更新影刀配置（schedule_uuid 等），不改动其它字段；
不打印任何密钥与 Cookie，只输出平台 id/名称/通道/任务 UUID 与可用性结论。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.database import SessionLocal  # noqa: E402
from app.models import Credential, Platform  # noqa: E402
from app.services import login_service, yingdao_login_source  # noqa: E402

# 影刀控制台 → 任务管理 → 右键获取的 scheduleUuid
SCHEDULE_UUID = "00000000-0000-0000-0000-000000000000"
PLATFORM_CODE = "douyin_compass"
PLATFORM_NAME = "内容平台C-数据罗盘"

# 仅新建时生效：已有平台不动这些字段（避免覆盖运维在页面上改过的配置）
NEW_PLATFORM_FIELDS: dict = {
    "category": "电商罗盘",
    # 罗盘没有独立登录页：先到内容平台C商家后台登录页完成登录，再跳转 compass.jinritemai.com
    "login_url": "https://fxg.jinritemai.com/login/common",
    "home_url": "https://compass.jinritemai.com",
    # 不配登录步骤：auto 通道自动不可用，人工兜底时直接打开登录页等人操作
    "login_steps": [],
    "success_check": {"type": "url", "value": "jinritemai.com", "timeout": 120000},
    # 罗盘接口要前端签名，HTTP 探测会误判；只看 Cookie 是否过期最稳
    "check_config": {"type": "cookie"},
    "cookie_domains": ["jinritemai.com", "douyin.com"],
    "cookie_names": [],
    "manual_timeout": 300,
    # 影刀流程登录 → 人工登录：不启用无头自动登录，避免用内容平台C商家后台登录态覆盖罗盘 Cookie
    "login_channels": ["yingdao", "manual"],
    "cookie_source": "local",
    "cookie_wait_seconds": 900,
    "enabled": True,
    "remark": "内容平台C数据罗盘：先登录内容平台C商家后台再跳转罗盘，Cookie 与内容平台C商家后台不同，按本平台名单独落库",
}


def build_yingdao_api() -> dict:
    """以 YINGDAO_API_DEFAULT 为基线构造开放接口配置，对齐电商平台A/广告平台B的可用写法。"""
    api = dict(yingdao_login_source.YINGDAO_API_DEFAULT)
    api.update({
        "mode": yingdao_login_source.MODE_OPENAPI,
        "start_api": "task",
        "schedule_uuid": SCHEDULE_UUID,
        # 应用 robotUuid 留空：按影刀任务里编排的默认应用与运行参数执行
        "robot_uuid": "",
        "account_name": "",
        "output_param": "cookies",
        "output_path": "robotParams.outputs",
        "poll_interval": 10,
        "timeout": 600,
        "retry": 1,
        "idempotent": True,
        "verify_ssl": True,
        "params": [
            {"name": "username", "value": "{{username}}", "type": "str"},
            {"name": "password", "value": "{{password}}", "type": "str"},
            {"name": "shop_name", "value": "{{shop_name}}", "type": "str"},
            {"name": "platform_code", "value": "{{platform_code}}", "type": "str"},
        ],
        # 通用 HTTP 方式的地址/请求体清空，避免被误判成 http 模式
        "url": "",
        "body": {},
        "headers": {},
        # AppKey / Secret 走「系统设置 → 集成凭据 → 影刀开放接口」的全局凭据
        "access_key_id": "",
    })
    api.pop("access_key_secret", None)
    api.pop("access_key_secret_enc", None)
    return yingdao_login_source.merge_api(None, api)


def summarize(platform: Platform) -> dict:
    api = platform.yingdao_api or {}
    mode = yingdao_login_source.yingdao_mode(api)
    timeout = int(api.get("timeout") or 0)
    return {
        "id": platform.id,
        "code": platform.code,
        "name": platform.name,
        "category": platform.category,
        "login_channels": platform.login_channels,
        "cookie_source": platform.cookie_source,
        "yingdao_mode": mode,
        "schedule_uuid": api.get("schedule_uuid") or "",
        "robot_uuid": api.get("robot_uuid") or "",
        "output_param": api.get("output_param") or "",
        # 开放接口模式：等待流程跑完（timeout）+ 180 秒余量
        "run_timeout_seconds": (timeout + 180) if mode == yingdao_login_source.MODE_OPENAPI else timeout,
    }


def main() -> int:
    dry_run = "--dry-run" in sys.argv[1:]
    api = build_yingdao_api()
    db = SessionLocal()
    try:
        platform = (
            db.query(Platform)
            .filter((Platform.code == PLATFORM_CODE) | (Platform.name == PLATFORM_NAME))
            .first()
        )
        if dry_run:
            print("[dry-run] 平台已存在：" if platform else "[dry-run] 将新建平台：")
            print(json.dumps({
                "code": platform.code if platform else PLATFORM_CODE,
                "name": platform.name if platform else PLATFORM_NAME,
                **NEW_PLATFORM_FIELDS,
                "yingdao_api": yingdao_login_source.public_api(api),
            }, ensure_ascii=False, indent=2))
            return 0

        if platform is None:
            platform = Platform(
                code=PLATFORM_CODE,
                name=PLATFORM_NAME,
                yingdao_api=api,
                **NEW_PLATFORM_FIELDS,
            )
            db.add(platform)
            db.commit()
            db.refresh(platform)
            print(f"[新建] 平台 #{platform.id} {platform.name}（{platform.code}）")
        else:
            # 已存在：只同步任务 UUID / 接入方式，其它影刀参数与平台字段保持页面上的值
            current = dict(platform.yingdao_api or {})
            current["mode"] = yingdao_login_source.MODE_OPENAPI
            current["schedule_uuid"] = SCHEDULE_UUID
            current.setdefault("start_api", "task")
            platform.yingdao_api = yingdao_login_source.merge_api(platform.yingdao_api, current)
            db.commit()
            db.refresh(platform)
            print(f"[更新] 平台 #{platform.id} {platform.name}（{platform.code}）"
                  f"影刀任务 UUID = {SCHEDULE_UUID}")

        info = summarize(platform)
        print(json.dumps(info, ensure_ascii=False, indent=2))

        ready, reason = login_service.yingdao_ready_for(db, platform)
        print("影刀通道可用：%s%s" % ("是" if ready else "否", "" if ready else f"（{reason}）"))

        probe = Credential(name="__probe__")
        probe.disabled_channels = []
        print("登录通道顺序：" + " → ".join(
            login_service.CHANNEL_TEXT.get(item, item)
            for item in login_service.channel_chain(db, platform, probe)
        ))

        if info["schedule_uuid"] != SCHEDULE_UUID:
            print("任务 UUID 与预期不一致：" + str(info["schedule_uuid"]))
            return 1
        return 0 if ready else 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
