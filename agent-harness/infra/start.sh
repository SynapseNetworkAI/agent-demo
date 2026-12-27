#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"

# 自研引擎是一次性对话命令。没有问题时展示用法，防止误触发付费请求。
if [[ $# -eq 0 ]]; then
  set -- --help
fi
exec "$python" -m agent_harness.engine "$@"
