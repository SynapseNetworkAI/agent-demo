#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"
cd "$project_dir"
# 固定测试基线。用例自行创建临时库，避免使用开发者的配置和付费密钥。
unset DEEPSEEK_API_KEY OPENAI_API_KEY AGENT_HARNESS_CONFIG AGENT_WORKFLOW_CONFIG
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--all" ) ]]; then
  echo "用法: $0 [--all]" >&2
  exit 2
fi

# 各组独立运行。一组失败也会继续跑其余组，最后保留失败退出码。
status=0
"$python" -m unittest discover -s tests -t . -b || status=1
# 官方 SDK 连接本机回放服务，不访问付费接口。这个用例也包含在 --all 的练习扫描中。
if [[ $# -eq 0 ]]; then
  # 计量练习已实现。保留已有模块名，正常回归和 --all 各执行一遍。
  "$python" -m unittest discover -s tests/metering -t . -p '*_lab.py' -b || status=1
  "$python" -m unittest tests.workflow.runtime_lab tests.workflow.executor_lab tests.workflow.process_lab.ExecuteTests -b || status=1
fi
if [[ "${1:-}" == "--all" ]]; then
  # 包含尚未完成的手写练习，失败时请查看对应的断言或 NotImplementedError。
  "$python" -m unittest discover -s tests -t . -p '*_lab.py' -b || status=1
fi
exit "$status"
