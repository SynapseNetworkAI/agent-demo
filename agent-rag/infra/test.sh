#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"
check_python
if [[ $# -eq 0 ]]; then
  exec "$python" -B -m unittest discover -s tests -p 'test_*.py' -v
fi
# 传入模块或方法名时仅执行指定练习，尚未完成的方法会明确报错。
exec "$python" -B -m unittest -v "$@"
