#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ -z "${PYTHON:-}" && -x ../.venv/bin/python ]]; then
  PYTHON=../.venv/bin/python
fi
PYTHONPATH=src "${PYTHON:-python3}" -B -m unittest discover -s tests -v
