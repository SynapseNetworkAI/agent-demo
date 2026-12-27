"""用实际执行日志和临时 SQLite 验证离线结构。这里直接插测试行，不实现生产仓储。"""

import sqlite3

from tests.workflow.test_execution_journal import JournalFixture


class MeteringSchemaTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.invocation = self.begin()  # 先登记 STARTED，此时没有 turn_id，也可以记录消耗。

    def batch(self, *, grain="CALL", count=None, invocation=None):
        self.db.execute("""
            INSERT INTO workflow_usage_batches(invocation_id, granularity, expected_count)
            VALUES (?, ?, ?)
        """, (invocation or self.invocation, grain, count))

    def detail(self, *, grain="CALL", source="sdk:msg-1", tokens=10, total=15,
               amount=None, version=None, currency=None, at="2026-12-26 16:56:33",
               cache_read=2, cache_write=1):
        self.db.execute("""
            INSERT INTO workflow_model_calls(
                invocation_id, granularity, source_call_id, provider, model, input_tokens,
                cache_read_tokens, cache_write_tokens, output_tokens, total_tokens,
                cost_amount, price_version, currency, created_at
            ) VALUES (?, ?, ?, 'demo', 'flash', ?, ?, ?, 2, ?, ?, ?, ?, ?)
        """, (self.invocation, grain, source, tokens, cache_read, cache_write,
              total, amount, version, currency, at))

    def test_batch_must_belong_to_an_existing_invocation(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.batch(invocation="not-an-attempt")
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()
        self.batch(count=0)  # 有证据证明从未调用模型，和没有计量批次不同。
        with self.assertRaises(sqlite3.IntegrityError):
            self.batch()

    def test_partial_data_is_legal_but_duplicate_call_is_rejected(self):
        self.batch()
        self.detail()
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()
        self.detail(source="sdk:msg-2", version="v1", currency="CNY", amount=0)
        rows = self.db.execute("SELECT cost_amount FROM workflow_model_calls ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], [None, 0])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_source_id_is_unique_only_within_one_invocation(self):
        self.batch()
        self.detail()
        # 不同的 SDK 会话可能重复使用同一个上游编号。
        self.db.execute("""
            INSERT INTO workflow_agent_turns
            (run_id, step_id, epoch, status, prompt_chars, started_at, invocation_id,
             attempt_no, harness_profile, error_code, error_message, completed_at, retryable)
            VALUES (?, 'execute-1', 2, 'FAILED', 3, '2026-12-26 16:56:33', 'second',
                    2, 'ds_v1', 'DISCONNECTED', '测试失败', '2026-12-26 16:56:34', 1)
        """, (self.run_id,))
        self.invocation = "second"
        self.batch()
        self.detail()

    def test_turn_and_call_cannot_both_be_charged(self):
        self.batch(grain="TURN", count=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()  # 与整轮批次的粒度冲突。
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail(grain="TURN", source="other")
        self.detail(grain="TURN", source="@turn")
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail(grain="TURN", source="@turn")

    def test_only_an_unpriced_turn_can_keep_an_unknown_input_split(self):
        self.batch(grain="TURN", count=1)
        turn = dict(grain="TURN", source="@turn", tokens=None, cache_read=None, cache_write=None)
        for invalid in (dict(cache_read=0), dict(total=1),
                        dict(amount=0, version="v1", currency="CNY")):
            with self.subTest(invalid=invalid), self.assertRaises(sqlite3.IntegrityError):
                self.detail(**(turn | invalid))
        self.detail(**turn)

    def test_count_and_price_constraints(self):
        for grain, count in (("CALL", -1), ("TURN", 2), ("OTHER", 1)):
            with self.subTest(grain=grain, count=count), self.assertRaises(sqlite3.IntegrityError):
                self.batch(grain=grain, count=count)
        self.batch()
        for bad in (dict(tokens=-1, total=4), dict(tokens=1.5, total=6.5), dict(total=12),
                    dict(source="@turn"), dict(source=" "), dict(at="bad-date"), dict(tokens=None),
                    dict(amount=2), dict(version="v1", currency="CNY"),
                    dict(amount=-1, version="v1", currency="CNY")):
            with self.subTest(bad=bad), self.assertRaises(sqlite3.IntegrityError):
                self.detail(**bad)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_model_calls").fetchone()[0], 0)
