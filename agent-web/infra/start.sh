#!/usr/bin/env bash
set -euo pipefail

# 从脚本所在目录定位前端项目，即使从仓库外启动也能找到依赖和 Vite 配置。
cd "$(dirname "${BASH_SOURCE[0]}")/.."

if ! command -v node >/dev/null || ! command -v npm >/dev/null; then
  echo '请先安装 Node.js 22.12+ 和 npm，并确认当前终端可以运行 node 和 npm。' >&2
  exit 1
fi

# 首次运行按锁文件安装依赖，日常启动直接复用，避免每次都重装。
if [[ ! -d node_modules ]]; then
  npm ci
elif [[ ! -x node_modules/.bin/vite ]]; then
  echo "前端依赖不完整，请在 $PWD 运行 npm ci 后重试。" >&2
  exit 1
fi

# 监听地址和 API 代理沿用 vite.config.ts。端口被占用时明确报错，允许用 --port 指定其他端口。
exec npm run dev -- --strictPort "$@"
