"""把数据库里残留的旧项目路径迁移到当前项目根。

背景：项目从 `<根>/script-platform/backend` 上移到 `<根>/backend`，
scripts.package_dir / datasources.database / runs.log_file 等字段里存的是绝对路径，
不迁移会导致脚本包、数据源、历史日志全部失效。

用法：
    python scripts/tools/migrate_paths.py            # 只预览
    python scripts/tools/migrate_paths.py --apply    # 实际写入
"""
from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DB_PATH = ROOT / "backend" / "data" / "platform.db"

# 旧前缀 -> 新前缀（两种分隔符都处理）
PATTERNS = [("script-platform\\", ""), ("script-platform/", "")]
TEXT_TYPES = ("TEXT", "CHAR", "CLOB", "VARCHAR")


def migrate(db_path: Path, apply: bool = False) -> int:
    if not db_path.exists():
        raise SystemExit(f"数据库不存在：{db_path}")

    con = sqlite3.connect(db_path)
    cur = con.cursor()
    tables = [
        row[0]
        for row in cur.execute(
            "select name from sqlite_master where type='table' and name not like 'sqlite_%'"
        )
    ]

    changed = 0
    for table in tables:
        columns = [(row[1], (row[2] or "").upper()) for row in cur.execute(f'pragma table_info("{table}")')]
        for column, col_type in columns:
            if not any(token in col_type for token in TEXT_TYPES):
                continue
            for old, new in PATTERNS:
                count = cur.execute(
                    f'select count(*) from "{table}" where instr("{column}", ?) > 0',
                    (old,),
                ).fetchone()[0]
                if not count:
                    continue
                print(f'{"UPDATE" if apply else "DRY-RUN"} {table}.{column}: {count} 处  {old!r} -> {new!r}')
                if apply:
                    cur.execute(
                        f'update "{table}" set "{column}" = replace("{column}", ?, ?) '
                        f'where instr("{column}", ?) > 0',
                        (old, new, old),
                    )
                changed += count

    if apply:
        con.commit()
    con.close()
    print(f"合计 {changed} 处{'已更新' if apply else '待更新（加 --apply 生效）'}")
    return changed


def main() -> None:
    parser = argparse.ArgumentParser(description="迁移数据库中的旧项目绝对路径")
    parser.add_argument("--apply", action="store_true", help="实际写入（默认只预览）")
    parser.add_argument("--db", default=str(DB_PATH), help="数据库路径")
    args = parser.parse_args()
    migrate(Path(args.db), apply=args.apply)


if __name__ == "__main__":
    main()
