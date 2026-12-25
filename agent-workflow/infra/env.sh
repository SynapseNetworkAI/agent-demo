#!/usr/bin/env bash
# 根据脚本位置定位子项目。默认复用 uv 工作区，也可指定独立的 Python 环境。
project_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
python="${AGENT_WORKFLOW_PYTHON:-$project_dir/../.venv/bin/python}"
if [[ ! -x "$python" ]]; then
  echo '请先在仓库根目录运行 uv sync --locked --all-packages --all-extras --python 3.12' >&2
  exit 1
fi
export PYTHONPATH="$project_dir/src"
export PYTHONDONTWRITEBYTECODE=1
