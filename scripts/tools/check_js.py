# -*- coding: utf-8 -*-
"""前端 ES 模块语法检查（Node 的 ESM 解析器 + 反引号/括号配平统计）。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "frontend-legacy" / "js"


def count_outside(text: str, char: str) -> int:
    """统计不在字符串/注释中的字符个数（简化版，用于定位未闭合的模板字符串）。"""
    total = 0
    index = 0
    length = len(text)
    quote = ""
    while index < length:
        ch = text[index]
        if quote:
            if ch == "\\":
                index += 2
                continue
            if ch == quote:
                quote = ""
            index += 1
            continue
        if ch in "\"'`":
            quote = ch
            index += 1
            continue
        if ch == "/" and index + 1 < length and text[index + 1] in "/*":
            if text[index + 1] == "/":
                index = text.find("\n", index)
                if index == -1:
                    break
                continue
            end = text.find("*/", index + 2)
            index = length if end == -1 else end + 2
            continue
        if ch == char:
            total += 1
        index += 1
    return total, quote


def check_file(path: Path) -> list[str]:
    """用 Node 的 ESM 解析器做真实语法检查；仅浏览器 API 缺失等运行期错误不算问题。"""
    problems: list[str] = []
    node = subprocess.run(
        ["node", "--input-type=module", "-e",
         f"import({json.dumps(path.as_uri())}).then(()=>console.log('OK')).catch(e=>console.log('ERR', e.message))"],
        capture_output=True, text=True, encoding="utf-8",
    )
    output = (node.stdout or "") + (node.stderr or "")
    first = output.strip().splitlines()[0] if output.strip() else ""
    if not first.startswith("ERR"):
        return problems
    message = first[4:].strip()
    runtime_only = (
        "is not defined" in message          # window / document 等浏览器 API
        or "Cannot find module" in message
        or "ERR_MODULE_NOT_FOUND" in message
        or "before initialization" in message  # 直接 import 单页时的循环引用，浏览器入口不受影响
    )
    if not runtime_only:
        problems.append(f"{path.name}: {message}")
    return problems


def main() -> None:
    bad: list[str] = []
    files = sorted(WEB.rglob("*.js"))
    for path in files:
        text = path.read_text(encoding="utf-8")
        backticks = text.count("`") - text.count("\\`")
        if backticks % 2:
            bad.append(f"{path.relative_to(ROOT)}: 模板字符串未闭合（反引号 {backticks} 个）")
        bad.extend(check_file(path))
    if bad:
        print("发现问题：")
        for item in bad:
            print("  " + item)
        sys.exit(1)
    print(f"检查完成：{len(files)} 个文件全部通过")


if __name__ == "__main__":
    main()
