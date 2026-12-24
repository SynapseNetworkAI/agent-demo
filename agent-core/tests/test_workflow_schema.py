"""用临时库验证表关系。这里只构造最少的样本行，不代写工作流的状态迁移和事务。"""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from agent_core.contracts import Message
from agent_core.session.sqllite import SQLiteSessionStore
from agent_core.session.sqllite.database import open_database

if __package__:
    from .sqlite_fixture import prepare_database
else:
    from sqlite_fixture import prepare_database


class WorkflowSchemaTests(unittest.TestCase):
    SHA = "a" * 40

    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        prepare_database(self.path)
        self.db = self.enterContext(closing(open_database(self.path)))
        self.db.execute("INSERT INTO sessions VALUES ('s1'), ('s2')")
        self.db.execute(self.INSERT_RUN, ("s1", "req-1"))
        self.db.commit()

    INSERT_RUN = """
        INSERT INTO workflow_runs
            (session_id, submitted_by, request_id, title, criteria, kind, priority, agent,
             repository, target_branch, created_at, updated_at)
        VALUES (?, 'cliff', ?, '磁盘告警', '边界测试', '缺陷修复', '高', 'Code Agent',
                'agent-demo', 'main', 1, 1)
    """
    INSERT_STEP = """
        INSERT INTO workflow_steps
            (run_id, step_id, kind, turn_id, created_at, updated_at)
        VALUES (1, ?, ?, ?, 1, 1)
    """
    INSERT_REPORT = """
        INSERT INTO workflow_reports
            (report_id, run_id, candidate_sha, verdict, checks_json, evidence_ref, created_at)
        VALUES (?, 1, ?, ?, ?, 'evidence-1', 3)
    """
    INSERT_APPROVAL = """
        INSERT INTO workflow_approvals
            (run_id, candidate_sha, report_id, request_id, reviewer, decision, created_at)
        VALUES (1, ?, ?, ?, 'reviewer', ?, 4)
    """
    INSERT_OPERATION = """
        INSERT INTO workflow_operations
            (operation_id, run_id, candidate_sha, status, created_at, updated_at)
        VALUES (?, 1, ?, 'PENDING', 5, 5)
    """

    def add_candidate(self):
        self.db.execute(self.INSERT_STEP, ("execute-1", "EXECUTE", "t1"))
        self.db.execute("""
            INSERT INTO workflow_candidates
                (run_id, candidate_sha, step_id, source_branch, diff_ref, created_at)
            VALUES (1, ?, 'execute-1', 'agent/ag-1', 'diff-1', 2)
        """, (self.SHA,))

    def test_one_session_per_task_and_duplicate_submissions(self):
        # 三种冲突依次为占用已有会话、重发同一请求、会话不存在。
        for values in (("s1", "req-2"), ("s2", "req-1"), ("missing", "req-3")):
            with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(self.INSERT_RUN, values)
        self.db.execute(self.INSERT_RUN, ("s2", "req-2"))
        rows = self.db.execute("SELECT status, version FROM workflow_runs").fetchall()
        self.assertEqual(rows, [("PENDING", 1), ("PENDING", 1)])

    def test_two_turns_share_session_and_survive_offline_initialization(self):
        with SQLiteSessionStore(self.path) as store:
            for turn in ("t1", "t2"):
                store.save_turn("s1", turn, (
                    Message("user", "首轮或修复", turn_id=turn),
                    Message("assistant", "本轮结束", turn_id=turn),
                ))
        self.db.executemany(self.INSERT_STEP, [
            ("execute-1", "EXECUTE", "t1"), ("execute-2", "EXECUTE", "t2"),
        ])
        self.db.commit()
        prepare_database(self.path)
        rows = self.db.execute("""
            SELECT s.step_id, m.turn_id, count(*) FROM workflow_runs AS r
            JOIN workflow_steps AS s ON r.run_id = s.run_id
            JOIN messages AS m ON r.session_id = m.session_id AND s.turn_id = m.turn_id
            GROUP BY s.step_id, m.turn_id ORDER BY s.step_id
        """).fetchall()
        self.assertEqual(rows, [("execute-1", "t1", 2), ("execute-2", "t2", 2)])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_step_cannot_reuse_turn_or_hold_an_incomplete_lease(self):
        self.db.execute(self.INSERT_STEP, ("execute-1", "EXECUTE", "t1"))
        for values in (("execute-2", "EXECUTE", "t1"), ("verify-1", "VERIFY", "t2")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(self.INSERT_STEP, values)
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE workflow_steps SET status='RUNNING'")

    def test_run_cannot_reference_a_missing_candidate(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute("UPDATE workflow_runs SET candidate_sha=?", (self.SHA,))
        self.add_candidate()
        self.db.execute("UPDATE workflow_runs SET candidate_sha=?, status='VERIFYING'", (self.SHA,))

    def test_failed_empty_or_unrelated_report_cannot_authorize_delivery(self):
        self.add_candidate()
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(self.INSERT_REPORT, ("empty", self.SHA, "PASS", "[]"))
        self.db.execute(self.INSERT_REPORT, ("failed", self.SHA, "FAIL", '[]'))
        self.db.execute(self.INSERT_REPORT, ("ok", self.SHA, "PASS", '[{"label":"20","passed":true}]'))
        for sha, report in ((self.SHA, "failed"), ("b" * 40, "ok")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(self.INSERT_APPROVAL, (sha, report, "r1", "APPROVE"))

    def test_rejection_is_final_and_cannot_create_a_draft(self):
        self.add_candidate()
        self.db.execute(self.INSERT_REPORT, ("ok", self.SHA, "PASS", '[{"label":"20","passed":true}]'))
        self.db.execute(self.INSERT_APPROVAL, (self.SHA, "ok", "r1", "REJECT"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(self.INSERT_APPROVAL, (self.SHA, "ok", "r2", "APPROVE"))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(self.INSERT_OPERATION, ("op-1", self.SHA))

    def test_approved_candidate_has_one_operation_and_must_match_remote_sha(self):
        self.add_candidate()
        self.db.execute(self.INSERT_REPORT, ("ok", self.SHA, "PASS", '[{"label":"20","passed":true}]'))
        self.db.execute(self.INSERT_APPROVAL, (self.SHA, "ok", "r1", "APPROVE"))
        self.db.execute(self.INSERT_OPERATION, ("op-1", self.SHA))
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(self.INSERT_OPERATION, ("op-2", self.SHA))
        confirm = """UPDATE workflow_operations SET status='CONFIRMED',
                     pr_number=7, pr_url='https://example.org/7', remote_sha=?"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.db.execute(confirm, ("b" * 40,))
        self.db.execute(confirm, (self.SHA,))

    def test_events_have_unique_sequence_and_request_key(self):
        insert = """INSERT INTO workflow_outbox
                    (event_id, run_id, seq, event_type, run_version, request_id, detail, created_at)
                    VALUES (?, 1, ?, 'SUBMITTED', 1, ?, '已受理', 1)"""
        self.db.execute(insert, ("e1", 1, "req-1"))
        for values in (("e2", 1, "req-2"), ("e3", 2, "req-1")):
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(insert, values)
