#!/usr/bin/env bash
# 只在准备本地 BGE 练习时显式运行。普通测试和应用启动都不触发安装或下载。
set -euo pipefail
source "$(dirname "$0")/env.sh"

# 依赖版本由 agent-rag/pyproject.toml 和根目录 uv.lock 统一管理。
# 固定工作区环境，即使外部终端激活了其他环境也只同步根目录的 .venv。
# --inexact 保留同一环境里其他子项目使用的包。
UV_PROJECT_ENVIRONMENT="$workspace/.venv" uv sync \
  --locked --package agent-rag --no-dev --inexact --python 3.12
check_python

# 用应用的路径解析规则读取配置。只取推理需要的文件，不下载其它权重格式。
"$python" -B - <<'PY'
from pathlib import Path

import torch
import transformers
from huggingface_hub import snapshot_download

from agent_rag.embeddings import MODEL_ID, REVISION
from agent_rag.lab import load_settings

print(f"PyTorch {torch.__version__} | Transformers {transformers.__version__}")
target = load_settings(Path.cwd()).embedding.model_dir
files = ["config.json", "tokenizer.json", "tokenizer_config.json",
         "special_tokens_map.json", "vocab.txt", "model.safetensors"]


def missing_files():
    return [name for name in files
            if not (target / name).is_file() or (target / name).stat().st_size == 0]


if missing_files():
    snapshot_download(repo_id=MODEL_ID, revision=REVISION, local_dir=target,
                      allow_patterns=files)
    if missing := missing_files():
        raise SystemExit(f"模型文件不完整，请检查 {target}，缺少 {missing}")
print(f"BGE 模型目录 | {target}")
PY
echo "PyCharm 解释器 | $python"
