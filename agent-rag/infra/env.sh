# 由准备、启动和测试脚本共同加载。先定位脚本，再定位工作区，避免依赖当前工作目录。
cd "$(dirname "${BASH_SOURCE[0]}")/.."
workspace="$(cd .. && pwd)"
python="$workspace/.venv/bin/python"
export PYTHONPATH="src:../agent-harness/src"

# 普通启动和测试不自动装包，也不回退到系统 Python，以免在错误的环境里运行。
check_python() {
  if [[ ! -x "$python" ]]; then
    echo "找不到 $python，请在仓库根目录运行以下命令准备依赖。" >&2
    echo "uv sync --locked --package agent-rag --no-dev --inexact --python 3.12" >&2
    exit 1
  fi
}
