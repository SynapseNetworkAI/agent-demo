"""供 agent-workflow-web 的浏览器测试启动真实 FastAPI，仅替换数据库路径。"""

import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import uvicorn

from agent_workflow.api.main import app, database_path
from .sqlite_fixture import prepare_database


if __name__ == "__main__":
    # 测试准备阶段用同一份 schema 离线建表。退出测试后自动清理整个临时目录。
    key = UUID(os.environ.get("BOARD_TEST_ID", str(uuid4())))
    with TemporaryDirectory(prefix=f"agent-board-{key}-") as root:
        path = Path(root) / "board.sqlite3"
        prepare_database(path)
        app.dependency_overrides[database_path] = lambda: path
        uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]))
