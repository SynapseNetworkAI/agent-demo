"""通过真实 HTTP 路由测试 SQLite 登记与查询。模型、工具与状态迁移不参与这些请求。"""

import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.api.schemas import TaskDetail, TaskPage, TaskReceipt
from agent_workflow.workflow.domain.state import WorkflowState

from tests.sqlite_fixture import prepare_database


class TaskBoardTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "board.sqlite3"
        prepare_database(self.path)
        previous = app.dependency_overrides
        self.addCleanup(setattr, app, "dependency_overrides", previous)
        app.dependency_overrides = {database_path: lambda: self.path}
        self.http = self.enterContext(TestClient(app))
        self.db = self.enterContext(closing(sqlite3.connect(self.path)))
        self.form = dict(title="优化上下文窗口裁剪策略", criteria="检查工具消息配对",
                         request_id="submit-1", agent="Core Agent", priority="中",
                         kind="优化", repository="https://github.com/SynapseNetworkAI/agent-demo.git", target_branch="main")

    def submit(self, **changes) -> TaskReceipt:
        result = self.http.post("/api/tasks", json=self.form | changes)
        self.assertEqual(result.status_code, 202, result.text)
        return TaskReceipt.model_validate(result.json())

    def test_real_submission_snapshot_and_events(self):
        """提交后可查询同一会话的待执行任务、首个步骤和提交事件，按游标增量读取不重复返回。"""
        self.assertEqual(self.http.get("/api/tasks").json()["items"], [])
        created = self.submit()
        self.assertEqual(created.status, WorkflowState.PENDING)
        path = f"/api/tasks/{created.run_id}"
        snapshot = TaskDetail.model_validate(self.http.get(path).json())
        self.assertEqual(snapshot.session_id, created.session_id)
        self.assertEqual(snapshot.criteria, self.form["criteria"])
        self.assertEqual(snapshot.steps[0].step_id, "execute-1")
        self.assertIsNone(snapshot.steps[0].turn_id)
        self.assertEqual(snapshot.allowed_actions, [])
        self.assertIsNone(snapshot.candidate_sha)
        # 新建工单只产生逻辑会话编号，任务库只持有 workflow_ 开头的业务表。
        self.assertTrue(created.session_id)
        tables = self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")
        self.assertTrue(all(name.startswith("workflow_") for name, in tables))
        events = self.http.get(path + "/events").json()
        self.assertEqual([(e["seq"], e["event_type"]) for e in events], [(1, "SUBMITTED")])
        self.assertEqual(self.http.get(path + "/events?after_seq=1").json(), [])

    def test_concurrent_retries_have_one_task_step_and_event(self):
        """相同请求并发提交只创建一份任务、步骤和事件，同一请求号携带不同内容时报告冲突。"""
        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = [job.result() for job in [workers.submit(self.submit) for _ in range(2)]]
        self.assertEqual(first, second)
        self.assertEqual(self.http.post("/api/tasks", json=self.form | {"title": "不同内容"}).status_code, 409)
        for table in ("workflow_runs", "workflow_steps", "workflow_outbox"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 1)

    def test_failure_registering_event_rolls_back_task_and_step(self):
        """初始提交事件写入失败时同步回滚任务和步骤，避免看板出现缺少动态的任务。"""
        # 临时库中人为拒绝最后一条写入，检验真实事务边界。
        self.db.execute("""CREATE TRIGGER reject_event BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, 'event rejected'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.http.post("/api/tasks", json=self.form)
        for table in ("workflow_runs", "workflow_steps"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)

    def test_list_filters_and_pagination(self):
        """看板按新到旧分页，支持关键词与状态联合筛选，列表不公开会话编号。"""
        old = self.submit()
        new = self.submit(title="测试接口", request_id="submit-2")
        first = TaskPage.model_validate(self.http.get("/api/tasks?limit=1").json())
        self.assertEqual(first.items[0].run_id, new.run_id)
        self.assertEqual(first.next_offset, 1)
        second = self.http.get("/api/tasks?offset=1&limit=1").json()
        self.assertIsNone(second["next_offset"])
        self.assertEqual(second["items"][0]["run_id"], old.run_id)
        self.assertEqual(len(self.http.get("/api/tasks?q=裁剪&status=PENDING").json()["items"]), 1)
        self.assertEqual(self.http.get("/api/tasks?status=READY").json()["items"], [])
        self.assertNotIn("session_id", second["items"][0])

    def test_wrong_repository_and_unknown_or_invisible_tasks(self):
        """拒绝未登记仓库，隐藏不属于当前用户的任务，避免通过详情接口猜测任务是否存在。"""
        self.assertEqual(self.http.post("/api/tasks", json=self.form | {"repository": "https://github.com/another/repo.git"}).status_code, 403)
        created = self.submit()
        app.dependency_overrides[local_actor] = lambda: "different"
        self.assertEqual(self.http.get("/api/tasks").json()["items"], [])
        for suffix in (str(created.run_id), f"{created.run_id}/events", "999"):
            self.assertEqual(self.http.get("/api/tasks/" + suffix).status_code, 404)

    def test_database_missing_never_triggers_runtime_creation(self):
        """工作流库缺失时接口返回服务不可用，日志可定位异常，响应不泄露路径且不自动建库。"""
        other = self.path.with_name("missing.sqlite3")
        app.dependency_overrides[database_path] = lambda: other
        with self.assertLogs("agent_workflow.api.main", level="ERROR") as logs:
            response = self.http.get("/api/tasks?q=private-search")
        self.assertEqual(response.status_code, 503)
        message, = logs.output
        self.assertIn("in open_database", message)
        self.assertIn("FileNotFoundError", message)
        self.assertNotIn("private-search", message)
        self.assertNotIn("Traceback", response.text)
        self.assertNotIn(str(other), response.text)
        self.assertFalse(other.exists())
