"""只读单任务费用报告。示例 python -m agent_workflow.metering 2。"""

import argparse
import json
from dataclasses import asdict

from ..config import load_settings
from .report import TaskCostReporter
from .sqlite_store import SQLiteUsageStore


def main() -> None:
    parser = argparse.ArgumentParser(description="按任务查询模型用量与已知费用，cost_amount 单位为十亿分之一主币")
    parser.add_argument("run_id", type=int, help="工作流任务编号")
    args = parser.parse_args()
    reporter = TaskCostReporter(store=SQLiteUsageStore(path=load_settings().database))
    try:
        report = reporter.for_task(args.run_id)
    except KeyError:
        parser.error(f"找不到任务 {args.run_id}")
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
