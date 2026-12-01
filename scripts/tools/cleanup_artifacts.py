"""按需清理历史任务产物（backend/data/files/artifacts）。

产物按 run_<任务ID> 分目录存放，包含取数原始响应、结果文件、失败截图。
平台数据库里仍有任务记录，只是附件会被回收，按需保留即可。

用法：
    python scripts/tools/cleanup_artifacts.py --keep-runs 300          # 预览：只保留最近 300 个任务目录
    python scripts/tools/cleanup_artifacts.py --older-than 90 --apply  # 删除 90 天前的产物
    python scripts/tools/cleanup_artifacts.py --keep-runs 300 --apply  # 实际执行

默认只预览（dry-run），不加 --apply 不会删除任何东西。
"""
from __future__ import annotations

import argparse
import re
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = ROOT / "backend" / "data" / "files" / "artifacts"
RUN_DIR_RE = re.compile(r"^run_\d+$")


def dir_size(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        try:
            if item.is_file():
                total += item.stat().st_size
        except OSError:
            continue
    return total


def human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def collect(keep_runs: int, older_than: int) -> list[Path]:
    if not ARTIFACTS.exists():
        raise SystemExit(f"产物目录不存在：{ARTIFACTS}")

    runs = sorted(
        (p for p in ARTIFACTS.iterdir() if p.is_dir() and RUN_DIR_RE.match(p.name)),
        key=lambda p: int(p.name.split("_")[1]),
    )
    targets: list[Path] = []

    if keep_runs > 0:
        targets.extend(runs[: max(0, len(runs) - keep_runs)])

    if older_than > 0:
        deadline = time.time() - older_than * 86400
        for path in runs:
            try:
                if path.stat().st_mtime < deadline and path not in targets:
                    targets.append(path)
            except OSError:
                continue

    return targets


def main() -> None:
    parser = argparse.ArgumentParser(description="清理历史任务产物")
    parser.add_argument("--keep-runs", type=int, default=0, help="保留最近 N 个任务目录，其余清理")
    parser.add_argument("--older-than", type=int, default=0, help="删除 N 天前的产物")
    parser.add_argument("--apply", action="store_true", help="实际删除（默认只预览）")
    args = parser.parse_args()

    if not args.keep_runs and not args.older_than:
        parser.error("请至少指定 --keep-runs 或 --older-than 之一")

    targets = collect(args.keep_runs, args.older_than)
    if not targets:
        print("没有需要清理的产物。")
        return

    sizes = [(path, dir_size(path)) for path in targets]
    total = sum(size for _, size in sizes)
    print(f"待清理 {len(targets)} 个任务目录，共 {human(total)}：")
    for path, size in sizes[:10]:
        print(f"  - {path.name}  {human(size)}")
    if len(sizes) > 10:
        print(f"  ... 其余 {len(sizes) - 10} 个")

    if not args.apply:
        print("\n预览模式，未删除任何文件。确认后加 --apply 执行。")
        return

    removed = 0
    for path, _ in sizes:
        try:
            shutil.rmtree(path)
            removed += 1
        except OSError as exc:
            print(f"  跳过 {path.name}：{exc}")
    print(f"\n已删除 {removed} 个目录，释放约 {human(total)}。")


if __name__ == "__main__":
    main()
