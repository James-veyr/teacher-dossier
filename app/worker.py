"""「师材」后台任务 worker 入口。

用法::

    python -m app.worker scan --job-id 12
    python -m app.worker scan --job-id 12 --home "D:\\个人业绩与职称材料库"

材料库根目录/配置目录默认从环境变量 ``MATERIAL_HUB_HOME`` / ``MATERIAL_HUB_CONFIG_DIR``
解析（``start_scan_job`` 会自动传递）；也可用 ``--home`` / ``--config-dir`` 显式指定。
标准输出与错误由 ``start_scan_job`` 重定向到 ``<lib>/logs/scan_job_<id>.log``。

退出码：0=completed，130=cancelled，1=failed/启动或参数错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="app.worker",
        description="师材后台任务 worker（历史盘漏斗扫描等）",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    scan_parser = sub.add_parser("scan", help="执行一个已创建的扫描任务（queued → running → 终态）")
    scan_parser.add_argument("--job-id", type=int, required=True, help="scan_jobs.id")
    scan_parser.add_argument(
        "--home", default="", help="材料库根目录（默认读取 MATERIAL_HUB_HOME / config/app.yaml）"
    )
    scan_parser.add_argument(
        "--config-dir", default="", help="配置目录（默认读取 MATERIAL_HUB_CONFIG_DIR）"
    )
    return parser


def run_scan_command(job_id: int) -> int:
    """同步执行一个扫描任务并返回进程退出码。"""
    from app.bootstrap import ensure_library
    from app.config import Library
    from app.services import scanner

    try:
        lib = ensure_library(Library())
    except Exception as exc:  # noqa: BLE001
        print(f"[scan] 加载材料库失败：{type(exc).__name__}: {exc}", flush=True)
        return 1

    print(f"[scan] worker pid={os.getpid()} job_id={job_id} home={lib.root}", flush=True)
    try:
        job = scanner.run_scan_job(lib, int(job_id))
    except Exception as exc:  # noqa: BLE001 - 例如 job 不存在 / 已结束
        print(f"[scan] 任务 #{job_id} 无法执行：{type(exc).__name__}: {exc}", flush=True)
        return 1

    try:
        stats = json.dumps(job.stats or {}, ensure_ascii=False, default=str)
    except Exception:  # noqa: BLE001
        stats = "{}"
    print(
        f"[scan] job_id={job.id} status={job.status} stage={job.stage} "
        f"progress={job.progress:.0%} error={job.error!r} stats={stats}",
        flush=True,
    )
    if job.status == "completed":
        return 0
    if job.status == "cancelled":
        return 130
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command == "scan":
        # 仅在本进程内设置环境变量；Library() 会在下一行按新环境解析。
        if getattr(args, "home", ""):
            os.environ["MATERIAL_HUB_HOME"] = str(Path(args.home).expanduser().resolve())
        if getattr(args, "config_dir", ""):
            os.environ["MATERIAL_HUB_CONFIG_DIR"] = str(Path(args.config_dir).expanduser().resolve())
        # worker 自身不启动后台 runtime（scheduler/inbox），避免多进程重复监听。
        os.environ["MATERIAL_HUB_DISABLE_RUNTIME"] = "1"
        return run_scan_command(int(args.job_id))
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
