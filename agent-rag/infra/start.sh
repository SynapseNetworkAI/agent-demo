#!/usr/bin/env bash
set -euo pipefail
source "$(dirname "$0")/env.sh"
check_python
exec "$python" -B -m agent_rag "$@"
