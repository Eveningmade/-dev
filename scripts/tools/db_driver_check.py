# -*- coding: utf-8 -*-
"""数据库驱动自检：确认 MySQL / SQL Server / PostgreSQL / Oracle / SQLite 驱动已内置可用。

用法：
    python tools/db_driver_check.py                       # 检查本机（平台 / 执行节点所在机器）
    python tools/db_driver_check.py --host 172.16.29.10   # 顺带探测目标库常用端口是否可达

判定：
    驱动直连 import 成功；平台连接构造（db_executor.build_url + get_engine）不报「驱动缺失」，
    本机没有对应数据库服务时只应报网络层错误（连接被拒绝），属预期。
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.models import DataSource  # noqa: E402
from app.services import db_executor  # noqa: E402

passed = 0
failed = 0


def check(name: str, ok: bool, extra: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [OK]   {name}" + (f"（{extra}）" if extra else ""))
    else:
        failed += 1
        print(f"  [FAIL] {name}" + (f" -> {extra}" if extra else ""))


DEMO_DB = ROOT / "backend" / "data" / "demo_warehouse.db"

CASES = [
    ("mysql", "MySQL / MariaDB", {"kind": "mysql", "host": "127.0.0.1", "port": 1, "database": "demo",
                                  "username": "demo", "password_enc": "", "options": {}, "read_only": True}),
    ("sqlserver", "SQL Server", {"kind": "sqlserver", "host": "127.0.0.1", "port": 1, "database": "demo",
                                 "username": "sa", "password_enc": "", "options": {}, "read_only": True}),
    ("postgres", "PostgreSQL", {"kind": "postgres", "host": "127.0.0.1", "port": 1, "database": "demo",
                                "username": "demo", "password_enc": "", "options": {}, "read_only": True}),
    ("oracle", "Oracle", {"kind": "oracle", "host": "127.0.0.1", "port": 1, "database": "ORCL",
                          "username": "demo", "password_enc": "", "options": {"service_name": "ORCL"},
                          "read_only": True}),
    ("sqlite", "SQLite 文件", {"kind": "sqlite", "host": "", "port": 0, "database": str(DEMO_DB).replace("\\", "/"),
                               "username": "", "password_enc": "", "options": {}, "read_only": True}),
]

BAD_WORDS = ("no module named", "can't load plugin", "module not found",
             "importerror", "unknown dbapi", "plugin not found")


def probe_ports(host: str) -> None:
    print(f"\n三、目标库端口探测（{host}）")
    for port, note in ((1433, "SQL Server"), (3306, "MySQL"), (5432, "PostgreSQL"), (1521, "Oracle"), (22, "SSH")):
        sock = socket.socket()
        sock.settimeout(3)
        try:
            sock.connect((host, port))
            print(f"  [可达] {port:>5}  {note}")
        except Exception as exc:
            print(f"  [不可达] {port:>5}  {note}  {exc}")
        finally:
            sock.close()


def main() -> None:
    print("一、驱动直连（import）")
    status = db_executor.driver_status()
    for kind, (module_name, package) in db_executor.DRIVER_MODULES.items():
        info = status.get(kind, {})
        check(f"{package}（{module_name}）", bool(info.get("installed")),
              info.get("version") or info.get("error", ""))

    print("\n二、平台连接路径（build_url + get_engine + connect）")
    for kind, label, fields in CASES:
        ds = DataSource(name=f"自检-{kind}", **fields)
        try:
            url = db_executor.build_url(ds)
            engine = db_executor.get_engine(ds)
            with engine.connect() as conn:
                from sqlalchemy import text

                conn.execute(text("SELECT 1"))
            check(f"{label} 连接成功", True, url.split("://")[0])
        except Exception as exc:
            message = str(exc)
            bad_driver = any(word in message.lower() for word in BAD_WORDS)
            check(f"{label} 驱动可用（本机无服务时为预期报错）", not bad_driver,
                  message.splitlines()[0][:140])
        finally:
            db_executor.dispose(ds.id)

    if "--host" in sys.argv:
        probe_ports(sys.argv[sys.argv.index("--host") + 1])

    print(f"\n结果：通过 {passed} 项，失败 {failed} 项")
    if failed:
        print("提示：缺驱动请在平台所在机器执行 pip install -r backend/requirements.txt")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
