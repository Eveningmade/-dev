# -*- coding: utf-8 -*-
"""用 esprima 精确定位前端 ES 模块的语法错误位置。"""
from __future__ import annotations

import sys
from pathlib import Path

import esprima

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "frontend-legacy" / "js"


def main() -> None:
    targets = sys.argv[1:] or [str(p) for p in sorted(WEB.rglob("*.js"))]
    failed = 0
    for item in targets:
        path = Path(item)
        source = path.read_text(encoding="utf-8")
        try:
            esprima.parseModule(source)
            print(f"[OK]   {path.name}")
        except Exception as exc:  # esprima 的异常带 lineNumber / column
            failed += 1
            line = getattr(exc, "lineNumber", 0)
            column = getattr(exc, "column", 0)
            description = getattr(exc, "description", str(exc))
            print(f"[FAIL] {path.name}: 第 {line} 行 第 {column} 列 -> {description}")
            lines = source.splitlines()
            for offset in range(max(0, line - 3), min(len(lines), line + 2)):
                flag = ">>" if offset == line - 1 else "  "
                print(f"    {flag} {offset + 1:4d}| {lines[offset][:160]}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
