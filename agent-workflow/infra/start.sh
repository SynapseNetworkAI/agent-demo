#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"

# 默认只开看板 API。Worker 单独启动，每次按正式队列规则领取一步。
case "${1:-api}" in
  api)
    if [[ $# -gt 0 ]]; then shift; fi
    exec "$python" -m uvicorn agent_workflow.api.main:app "$@"
    ;;
  worker)
    shift
    exec "$python" -m agent_workflow.workflow.worker "$@"
    ;;
  *)
    echo "用法: $0 [api [--host 127.0.0.1 --port 8000] | worker [--profile ds_v1] [--check | --check-db | --watch]]" >&2
    exit 2
    ;;
esac
