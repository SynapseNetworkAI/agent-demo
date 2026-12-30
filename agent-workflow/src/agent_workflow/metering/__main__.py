"""本机费用管理。保留 python -m agent_workflow.metering 4 只读查询方式。"""

import argparse
import json
import sys
from dataclasses import asdict

from agent_harness_sdk.metering import CostCalculator

from ..config import load_settings
from .report import TaskCostReporter
from .repricing import RepricingService
from .sqlite_store import SQLiteUsageStore


def main(argv: list[str] | None = None) -> None:
    """查询和预览不写库。真正补价必须明确指定单个任务或 --all，防止误扫全库。"""
    parser = argparse.ArgumentParser(description="本地模型费用。金额均为十亿分之一主币")
    commands = parser.add_subparsers(dest="action", required=True)
    report = commands.add_parser("report", help="查看任务费用，也可直接输入任务号")
    report.add_argument("run_id", type=int)
    check = commands.add_parser("check-prices", help="预览未计价记录及缺失原因，默认检查全库")
    check.add_argument("--run-id", type=int)
    reprice = commands.add_parser("reprice", help="补齐历史用量的价格快照，保留原有价格")
    scope = reprice.add_mutually_exclusive_group(required=True)
    scope.add_argument("--run-id", type=int)
    scope.add_argument("--all", action="store_true")
    reprice.add_argument("--dry-run", action="store_true", help="只预览，不写库")

    values = sys.argv[1:] if argv is None else argv
    if values and values[0].isdecimal():
        values = ["report", *values]
    args = parser.parse_args(values)
    if args.run_id is not None and args.run_id <= 0:
        parser.error("任务编号必须大于 0")
    settings = load_settings()
    store = SQLiteUsageStore(path=settings.database)
    try:
        if args.action == "report":
            result = TaskCostReporter(store=store).for_task(args.run_id)
        else:
            service = RepricingService(store=store, calculator=CostCalculator(catalog=settings.price_catalog))
            result = service.run(run_id=args.run_id, apply=args.action == "reprice" and not args.dry_run)
    except KeyError:
        parser.error(f"找不到任务 {args.run_id}")
    print(json.dumps(asdict(result), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
