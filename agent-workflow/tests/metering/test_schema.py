"""用实际执行日志和临时 SQLite 验证离线结构。这里直接插测试行，不实现生产仓储。"""

import sqlite3
from dataclasses import replace

from tests.metering.fixtures import CALL
from tests.workflow.test_execution_journal import JournalFixture


class MeteringSchemaTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.invocation = self.begin()  # 先登记 STARTED，此时没有 turn_id，也可以记录消耗。

    def batch(self, *, grain="CALL", count=None):
        self.db.execute("""
            UPDATE workflow_agent_turns SET usage_granularity=?, expected_usage_count=?
            WHERE invocation_id=?
        """, (grain, count, self.invocation))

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

    def test_detail_has_direct_composite_foreign_key_to_attempt(self):
        """用量明细通过一组复合外键直接关联执行尝试，保证归属和统计粒度一致。"""
        links = self.db.execute("PRAGMA foreign_key_list(workflow_model_calls)").fetchall()
        self.assertEqual({(row[2], row[3], row[4]) for row in links}, {
            ("workflow_agent_turns", "invocation_id", "invocation_id"),
            ("workflow_agent_turns", "granularity", "usage_granularity"),
        })
        self.assertEqual(len({row[0] for row in links}), 1)

    def test_batch_must_belong_to_an_existing_invocation(self):
        """尝试不存在或回执与登记范围不匹配时，数据库拒绝写入孤立的用量明细。"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()  # 尚未声明粒度。
        with self.assertRaises(sqlite3.IntegrityError):
            self.batch(grain=None, count=1)
        self.batch(count=0)
        self.invocation = "not-an-attempt"
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()

    def test_readable_event_time_round_trips_without_another_conversion(self):
        """调用时间以可读文本存储，读取时保留原值，不再重复换算时区。"""
        usage = replace(CALL, created_at="2026-12-26 16:43:19")
        usage.validate()
        self.batch(count=1)
        self.detail(at=usage.created_at)
        row = self.db.execute("SELECT typeof(created_at), created_at FROM workflow_model_calls").fetchone()
        self.assertEqual(tuple(row), ("text", usage.created_at))

    def test_partial_data_is_legal_but_duplicate_call_is_rejected(self):
        """未计价记录与已确认零费用的记录可以共存，同一尝试内重复的模型响应必须被拒绝。"""
        self.batch()
        self.detail()
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()
        self.detail(source="sdk:msg-2", version="v1", currency="CNY", amount=0)
        rows = self.db.execute("SELECT cost_amount FROM workflow_model_calls ORDER BY id").fetchall()
        self.assertEqual([r[0] for r in rows], [None, 0])
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_source_id_is_unique_only_within_one_invocation(self):
        """同一来源消息编号可以出现在不同尝试中，唯一性仅限制单次执行尝试。"""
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
        """同一尝试不能同时登记整轮汇总和逐次调用，避免重复收费。"""
        self.batch(grain="TURN", count=1)
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail()  # 与整轮批次的粒度冲突。
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail(grain="TURN", source="other")
        self.detail(grain="TURN", source="@turn")
        with self.assertRaises(sqlite3.IntegrityError):
            self.detail(grain="TURN", source="@turn")

    def test_only_an_unpriced_turn_can_keep_an_unknown_input_split(self):
        """只有尚未计价的整轮回执可以缺少输入拆分，禁止给未知分项的明细附加价格。"""
        self.batch(grain="TURN", count=1)
        turn = dict(grain="TURN", source="@turn", tokens=None, cache_read=None, cache_write=None)
        for invalid in (dict(cache_read=0), dict(total=1),
                        dict(amount=0, version="v1", currency="CNY")):
            with self.subTest(invalid=invalid), self.assertRaises(sqlite3.IntegrityError):
                self.detail(**(turn | invalid))
        self.detail(**turn)

    def test_count_and_price_constraints(self):
        """不合法的采集数量、Token 计数与费用字段都应被数据库拒绝，不能留下无效明细。"""
        for grain, count in (("CALL", -1), ("TURN", 2), ("OTHER", 1)):
            with self.subTest(grain=grain, count=count), self.assertRaises(sqlite3.IntegrityError):
                self.batch(grain=grain, count=count)
        self.batch()
        for bad in (dict(tokens=-1, total=4), dict(tokens=1.5, total=6.5), dict(total=12),
                    dict(source="@turn"), dict(source=" "), dict(at="bad-date"), dict(tokens=None),
                    dict(at=1_798_274_599_000), dict(at="2026-12-26T16:43:19"),
                    dict(amount=2), dict(version="v1", currency="CNY"),
                    dict(amount=-1, version="v1", currency="CNY")):
            with self.subTest(bad=bad), self.assertRaises(sqlite3.IntegrityError):
                self.detail(**bad)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_model_calls").fetchone()[0], 0)
