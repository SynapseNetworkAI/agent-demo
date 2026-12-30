"""隔离联调。真实 FastAPI、Worker、SQLite、官方 dsh 子进程，只在本机回放模型的 SSE 响应。

在 agent-workflow 下执行 ../.venv/bin/python -m unittest tests.workflow.runtime_lab -v。
不读取真实服务凭据，不打开项目数据库，不依赖付费模型。需允许本机回环端口和子进程。
"""

import json
import os
import shutil
import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest.mock import patch

from deepseek_harness import DeepSeekHarness
from fastapi.testclient import TestClient

from agent_workflow.adapters.workspace import WorkspaceManager, git
from agent_workflow.api.main import app, database_path
from agent_harness_sdk.metering import VersionedPriceCatalog
from agent_workflow.config import PermissionMode, load_settings
from agent_workflow.workflow.worker import main
from tests.sqlite_fixture import prepare_database


class LocalMessages(BaseHTTPRequestHandler):
    """按锁定版本的 /v1/messages 协议发送一条最终文本。忽略请求内容，不记录原文。"""

    def log_message(self, *args):
        pass

    def do_GET(self):
        # 只读模型列表由领取前检查使用。本机端点接收测试密钥，不触发真实推理。
        if self.path != "/models" or self.headers.get("Authorization") != "Bearer offline-test":
            self.send_error(403)
            return
        body = json.dumps({"object": "list", "data": [{"id": "deepseek-flash"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def tool_input(self) -> dict[str, str] | None:
        return None

    def do_POST(self):
        if self.path != "/v1/messages":
            self.send_error(404)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        frames = [
            ("message_start", {"message": {
                "id": "msg-1", "type": "message", "role": "assistant", "model": "deepseek-v4-flash",
                "content": [], "stop_reason": None, "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 0},
            }}),
            ("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}}),
            ("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": "OK"}}),
            ("content_block_stop", {"index": 0}),
            ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                               "usage": {"output_tokens": 1}}),
            ("message_stop", {}),
        ]
        if arguments := self.tool_input():
            # 只回放本用例预定义的写文件请求。工具仍由官方运行时在当前检出目录真实执行。
            frames[1:3] = [
                ("content_block_start", {"index": 0, "content_block": {
                    "type": "tool_use", "id": "write_fixture", "name": "write", "input": {},
                }}),
                ("content_block_delta", {"index": 0, "delta": {
                    "type": "input_json_delta", "partial_json": json.dumps(arguments),
                }}),
            ]
            frames[4][1]["delta"]["stop_reason"] = "tool_use"
        for kind, body in frames:
            payload = json.dumps({"type": kind, **body})
            self.wfile.write(f"event: {kind}\ndata: {payload}\n\n".encode())


class RuntimeTests(unittest.TestCase):
    def start_board(self, *, reject_first: bool = False, edit_files: bool = False):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        # 仅记录方法和路径，区分领取前的 GET 与运行时自己的推理请求。
        requests: list[tuple[str, str]] = []

        class RecordingMessages(LocalMessages):
            def tool_input(self):
                if not edit_files:
                    return None
                number = requests.count(("POST", self.path))
                if number == 1:
                    return {"file_path": "calc.py", "content": "def add(a,b): return a+b\n"}
                if number == 3:
                    return {"file_path": "test_calc.py", "content":
                            "import unittest, calc\nclass Calc(unittest.TestCase):\n"
                            "    def test_add(self): self.assertEqual(calc.add(1,2),3)\n"}
                return None

            def do_GET(self):
                requests.append(("GET", self.path))
                super().do_GET()

            def do_POST(self):
                requests.append(("POST", self.path))
                # 先让列表预检通过，再模拟网关拒绝首个推理请求。确认重试后恢复正常。
                if reject_first and requests.count(("POST", self.path)) == 1:
                    self.rfile.read(int(self.headers["Content-Length"]))
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"type": "error", "error": {
                        "type": "invalid_request_error", "message": "private-diagnostics",
                    }}).encode())
                    return
                super().do_POST()

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), RecordingMessages))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        # 子进程只继承本用例的隔离环境。模型地址强制指向本机，即使开发机设置过真实密钥。
        endpoint = f"http://127.0.0.1:{server.server_port}"
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(root), "TMPDIR": str(root), "PATH": os.defpath,
            "DEEPSEEK_API_KEY": "offline-test", "DEEPSEEK_BASE_URL": endpoint,
        }, clear=True))
        settings = load_settings()
        db = root / "test.sqlite3"
        prepare_database(db)
        profile = replace(settings.profile("ds_v1"), model="deepseek-flash", home_root=root / "home",
                          workspace_root=root / "workspace", request_timeout_seconds=15,
                          permission_mode=PermissionMode.READ_ONLY, health_check_enabled=True)
        if edit_files:
            profile = replace(profile, permission_mode=PermissionMode.WORKSPACE_WRITE)
        settings = replace(settings, database=db, data_root=root, price_catalog=VersionedPriceCatalog(),
                           default_profile=profile.name, profiles={profile.name: profile})
        self.enterContext(patch("agent_workflow.api.main.get_settings", return_value=settings))
        self.enterContext(patch("agent_workflow.workflow.worker.get_settings", return_value=settings))
        self.enterContext(patch.dict(app.dependency_overrides, {database_path: lambda: db}))
        http = self.enterContext(TestClient(app))
        submitted = http.post("/api/tasks", json={
            "request_id": "isolated", "title": "检查告警", "criteria": "只读分析",
            "kind": "测试", "priority": "中", "agent": "Code Agent",
            "repository": "https://github.com/SynapseNetworkAI/agent-demo.git", "target_branch": "main",
        })
        self.assertEqual(submitted.status_code, 202)
        run_id = submitted.json()["run_id"]
        return http, run_id, requests, db, profile, endpoint

    def test_first_rejection_manual_retry_and_fresh_claim(self):
        """首步被拒后重复提交同一人工重试只排队一次，再次领取使用新代次并保留两次执行记录。"""
        http, run_id, requests, db, _, _ = self.start_board(reject_first=True)
        url = f"/api/tasks/{run_id}"
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING") as logs:
            main([])
        detail = http.get(url).json()
        self.assertEqual(detail["allowed_actions"], ["RETRY"])
        self.assertIn("INVALID_REQUEST", detail["error"])
        self.assertNotIn("private-diagnostics", str(detail) + str(logs.output))
        command = {"request_id": "retry-1", "expected_version": detail["version"]}
        self.assertEqual(http.post(url + "/retry", json=command).status_code, 202)
        self.assertEqual(http.post(url + "/retry", json=command).status_code, 202)
        self.assertEqual(requests.count(("POST", "/v1/messages")), 1)
        main([])
        self.assertEqual(requests.count(("POST", "/v1/messages")), 2)
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute("""
                SELECT epoch, attempt_no, status FROM workflow_agent_turns ORDER BY attempt_no
            """).fetchall()
        self.assertEqual(rows, [(1, 1, "FAILED"), (2, 2, "COMPLETED")])
        # SDK 已完成，当前练习没有 Git 候选。即便卡片同为 BLOCKED，也绝不能再发一次。
        self.assertEqual(http.get(url).json()["allowed_actions"], [])

    def test_http_submit_run_once_and_resume_after_restart(self):
        """通过接口提交任务并运行后，重启可恢复原会话进入第二轮，空队列不触发额外模型请求。"""
        http, run_id, requests, db, profile, endpoint = self.start_board()
        main([])  # 正常的队列查询和领取，不指定任务号。
        self.assertEqual(requests[0], ("GET", "/models"))
        # 本例不调用工具且模型一次成功。其他任务的 SDK 内部模型请求数可能更多。
        self.assertEqual(requests.count(("POST", "/v1/messages")), 1)
        first_requests = requests.copy()
        detail = http.get(f"/api/tasks/{run_id}").json()
        self.assertEqual(detail["status"], "BLOCKED")
        # 再启动一次，既不产生新卡，也不重复向 SDK 提交已经处理的任务。
        main([])
        self.assertEqual(http.get(f"/api/tasks/{run_id}").json(), detail)
        self.assertEqual(requests, first_requests)  # 空队列不创建会话，也不探测模型。
        with closing(sqlite3.connect(db)) as conn:
            self.assertEqual(conn.execute("SELECT run_id FROM workflow_runs").fetchall(), [(run_id,)])
            sid, external = conn.execute("SELECT session_id, external_session_id FROM workflow_runs").fetchone()
            # 真实 SDK 与本地回放服务走生产装配。没有配置测试价格就只能报告已知 Token。
            self.assertEqual(conn.execute("""
                SELECT t.usage_granularity, t.expected_usage_count, c.total_tokens, c.cost_amount
                FROM workflow_agent_turns t LEFT JOIN workflow_model_calls c USING(invocation_id)
            """).fetchall(), [("CALL", 1, 11, None)])
            self.assertEqual(conn.execute(
                "SELECT status, external_turn, answer_chars FROM workflow_agent_turns"
            ).fetchone(), ("COMPLETED", 1, 2))
        # 另起官方进程恢复，验证本地会话号、工作目录、外部 ID 三者对应正确。
        with DeepSeekHarness(dsh_home=str(profile.home_root / sid), cwd=str(profile.workspace_root / sid),
                             base_url=endpoint, request_timeout_seconds=15) as sdk:
            result = sdk.resume_session(external, {"permission_mode": "read-only"}).run("再次检查")
        self.assertEqual((result.session_id, result.finish_reason, result.final_response),
                         (external, "completed", "OK"))
        self.assertEqual([e["data"]["turn"] for e in result.events if e["type"] == "turn/end"], [2])
        # 13.2 在此处打断点查看本次输入的真实 SDK 事件。上游只连接本地回放服务。
        # SDK 未必显式返回零值缓存字段，按计量所需的最小字段核对，避免输出消息正文。
        response, = [e for e in result.events if e["type"] == "assistant/message"]
        self.assertIs(type(response["time"]), int)
        data = response["data"]
        self.assertEqual(data["turn"], 2)
        self.assertTrue(data["message"]["id"])
        usage = data["usage"]
        self.assertEqual((usage["inputTokens"], usage["outputTokens"], usage["totalTokens"]),
                         (10, 1, 11))

    def test_official_runtime_writes_code_then_tests_in_separate_checkouts(self):
        """开发和测试在独立目录依次提交后进入验收，回看两轮工具消息不会再次调用模型。"""
        zstd = shutil.which("zstd")
        http, run_id, requests, db, profile, _ = self.start_board(edit_files=True)
        origin = db.parent / "example"
        origin.mkdir()
        git(origin, "init", "-b", "main")
        git(origin, "commit", "--allow-empty", "-m", "base")
        with patch.object(WorkspaceManager, "remote", return_value=str(origin)):
            main([])
            first = http.get(f"/api/tasks/{run_id}").json()
            self.assertEqual(first["step_purpose"], "WRITE_TESTS", first)
            main([])
        second = http.get(f"/api/tasks/{run_id}").json()
        self.assertEqual(second["status"], "VERIFYING", second)
        self.assertEqual(requests.count(("POST", "/v1/messages")), 4)
        cache = profile.workspace_root / "repositories/synapsenetworkai/agent-demo.git"
        sha = second["candidate_sha"]
        self.assertEqual(git(cache, "rev-parse", sha + "^"), first["candidate_sha"])
        self.assertEqual(git(cache, "ls-tree", "--name-only", sha).splitlines(), ["calc.py", "test_calc.py"])
        self.assertFalse((origin / "calc.py").exists())
        self.assertFalse(list((profile.workspace_root / "runs").rglob("calc.py")))
        if zstd:
            # 在临时检出目录回收后查询真实 SDK 归档。两轮都从 1 开始，必须用各自的会话 ID。
            before = requests.copy()
            for index, step in enumerate(second["steps"][:2]):
                turn = step["turn_id"]
                with patch.dict(os.environ, {"PATH": str(Path(zstd).parent) + os.pathsep + os.defpath}):
                    response = http.get(f"/api/tasks/{run_id}/turns/{turn}/messages")
                self.assertEqual(response.status_code, 200)
                lines = response.json()
                self.assertEqual([m["role"] for m in lines], ["user", "assistant", "tool", "assistant"])
                self.assertEqual("独立测试 Agent" in lines[0]["text"], index == 1)
                self.assertEqual(lines[1]["call_id"], lines[2]["call_id"])
                self.assertEqual(lines[1]["tool_name"], "write")
                self.assertEqual(lines[-1]["text"], "OK")
                # 工具参数来自本轮的真实归档，查看消息不能重新执行 write 或重发模型请求。
                args = json.loads(lines[1]["text"])
                self.assertEqual(args["file_path"], ("calc.py", "test_calc.py")[index])
                self.assertIn(("def add", "def test_add")[index], args["content"])
                self.assertTrue(lines[2]["text"].strip())
                self.assertNotIn("原始结果已隐藏", lines[2]["text"])
            self.assertEqual(requests, before)
