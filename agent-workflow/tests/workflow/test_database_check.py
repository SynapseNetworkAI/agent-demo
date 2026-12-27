"""只对临时 SQLite 测试 Worker 启动预检。失败不能触发 SDK、领取或自动修表。"""

import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.worker import main
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


class WorkerDatabaseTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "测试队列.sqlite3"
        self.args = ["--profile", "ds_v1", "--database", str(self.path)]
        self.factory = self.enterContext(patch("agent_workflow.workflow.worker.create_executor"))
        self.run_once = self.enterContext(patch("agent_workflow.workflow.worker.DefaultWorkflowRunner.run_once"))

    def assert_rejected(self, *details):
        with self.assertLogs("agent_workflow.workflow.worker", level="ERROR") as logs, \
                self.assertRaises(SystemExit) as exited:
            main(self.args)
        self.assertEqual(exited.exception.code, 1)
        self.assertEqual(len(logs.output), 1)
        for text in ("数据库", str(self.path), *details):
            self.assertIn(text, logs.output[0])
        self.factory.assert_not_called()
        self.run_once.assert_not_called()
        return logs.output[0]

    def test_missing_or_empty_database_is_not_created_or_initialized(self):
        """启动检查发现文件缺失或空库时提示离线初始化，不能自行创建或填充数据库。"""
        self.assert_rejected("不存在", "infra/init_db.py")
        self.assertFalse(self.path.exists())
        self.path.touch()
        self.assert_rejected("workflow_steps", "infra/init_db.py")
        self.assertEqual(self.path.read_bytes(), b"")

    def test_metering_schema_checked_before_claim(self):
        """缺少计量明细表或尝试级采集字段时必须在领取任务前报告结构不完整。"""
        prepare_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP TABLE workflow_model_calls")
            db.execute("ALTER TABLE workflow_agent_turns RENAME COLUMN expected_usage_count TO old_count")
        self.assert_rejected("workflow_model_calls", "workflow_agent_turns.expected_usage_count")

    def test_outdated_schema_names_missing_columns_before_next_step(self):
        """即使数据库完整性检查通过，旧表缺少重试字段也应在扫描队列前报错且不修改文件。"""
        prepare_database(self.path)
        # 模拟本次故障。即使物理完整性正常，队列 SQL 也不能访问旧库里没有的字段。
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE workflow_steps RENAME COLUMN next_retry_at TO old_retry_at")
            db.execute("ALTER TABLE workflow_agent_turns RENAME COLUMN attempt_no TO old_attempt_no")
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
        before = self.path.read_bytes()
        self.assert_rejected("workflow_steps.next_retry_at", "workflow_agent_turns.attempt_no", "infra/init_db.py")
        self.assertEqual(self.path.read_bytes(), before)

    def test_missing_guard_index_is_detected_before_sending_input(self):
        """缺少阻止重复执行的唯一索引时，启动检查须在发送模型输入前拦截。"""
        prepare_database(self.path)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DROP INDEX workflow_one_unresolved_or_final")
        self.assert_rejected("workflow_one_unresolved_or_final")

    def test_non_sqlite_file_does_not_expose_contents(self):
        """误选非 SQLite 文件时仅报告数据库错误类型，不将文件内容写入诊断。"""
        self.path.write_bytes(b"private application data" * 64)
        message = self.assert_rejected("SQLITE_NOTADB")
        self.assertNotIn("private application data", message)

    def test_busy_writer_fails_even_if_schema_can_be_read(self):
        """其他连接持有写锁时，即使表结构可读也应报告数据库忙，保留原写入事务。"""
        prepare_database(self.path)
        # 第一个连接只占用写入权，仍允许第二个连接读取表结构和检查完整性。
        # 缩短测试连接的等待时间，不必等待生产连接默认的 5 秒。
        with closing(sqlite3.connect(self.path)) as writer, closing(sqlite3.connect(self.path, timeout=0)) as other:
            writer.execute("BEGIN IMMEDIATE")
            with patch("agent_workflow.workflow.persistence.database_check.open_database", return_value=other):
                self.assert_rejected("SQLITE_BUSY", "数据库正忙")
            self.assertTrue(writer.in_transaction)

    def test_orphaned_step_prevents_start(self):
        """步骤引用不存在的任务时，外键检查失败并阻止 Worker 启动。"""
        prepare_database(self.path)
        submit_task(SQLiteWorkerStore(self.path), "orphan", now=1)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys = OFF")
            db.execute("DELETE FROM workflow_runs")
        self.assert_rejected("外键")

    def test_check_db_uses_selected_file_without_touching_pending_task_or_model(self):
        """显式检查指定数据库时不初始化模型、不消费待执行步骤，输出被检查的实际路径。"""
        prepare_database(self.path)
        store = SQLiteWorkerStore(self.path, profile="ds_v1")
        run_id = submit_task(store, "pending", now=1)
        before = store.get(run_id)
        with redirect_stdout(StringIO()) as output:
            main([*self.args, "--check-db"])
        self.assertIn("数据库检查通过", output.getvalue())
        self.assertIn(str(self.path), output.getvalue())
        self.assertEqual(store.get(run_id), before)
        self.factory.assert_not_called()
        self.run_once.assert_not_called()

    def test_normal_start_logs_check_before_running_worker(self):
        """正常启动先报告数据库检查通过，再初始化执行器并处理队列。"""
        prepare_database(self.path)
        with self.assertLogs("agent_workflow.workflow.worker", level="INFO") as logs:
            main(self.args)
        self.assertIn("数据库检查通过", logs.output[0])
        self.factory.return_value.initialize.assert_called_once()
        self.run_once.assert_called_once_with("worker-01")
