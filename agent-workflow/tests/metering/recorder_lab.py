"""13.4。区分重放、接管和新尝试，确保计量只改变执行日志中的两个计量字段。"""

import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from unittest.mock import create_autospec

from agent_harness_sdk.metering import CostCalculator, Granularity, UsageConflict, UsageRecorder, UsageWriter
from agent_workflow.metering import SQLiteUsageStore
from agent_workflow.workflow.domain.entities import AttemptStatus
from tests.metering.fixtures import BATCH, CALL, PRICE
from tests.workflow.test_execution_journal import JournalFixture


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.store = create_autospec(UsageWriter, instance=True)
        self.calculator = create_autospec(CostCalculator, instance=True)
        self.recorder = UsageRecorder(store=self.store, calculator=self.calculator)

    def test_one_write_including_unpriced_records(self):
        """同批包含已定价和未定价回执时一次性保存，保留原始输入对象。"""
        other = replace(CALL, source_call_id="sdk-A:m2", model="other")
        batch = replace(BATCH, expected_count=2, records=(CALL, other))
        self.calculator.quote.side_effect = (PRICE, None)
        self.store.save.return_value = 2
        self.assertEqual(self.recorder.record(batch), 2)
        self.store.save.assert_called_once_with(replace(batch, records=(replace(CALL, charge=PRICE), other)))
        self.assertIsNone(batch.records[0].charge)

    def test_bad_batch_or_failed_quote_must_not_partially_save(self):
        """批次不合法或中途查价失败时整批不落库，防止只记入部分费用。"""
        with self.assertRaises(ValueError):
            self.recorder.record(replace(BATCH, granularity=Granularity.TURN))
        with self.assertRaises(ValueError):
            self.recorder.record(replace(BATCH, expected_count=2, records=(CALL, CALL)))
        self.calculator.quote.side_effect = OSError("价格表不可用")
        with self.assertRaisesRegex(OSError, "价格表不可用"):
            self.recorder.record(BATCH)
        self.store.save.assert_not_called()


class SQLiteStoreTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.usage = SQLiteUsageStore(path=self.path)
        self.batch = replace(BATCH, invocation_id=self.begin())

    def test_scope_is_on_the_attempt_and_zero_cannot_be_overwritten(self):
        """采集范围记录在执行尝试上，已确认零次调用后不能再改写为存在调用。"""
        self.usage.save(replace(self.batch, expected_count=0, records=()))
        self.assertEqual(self.db.execute("""
            SELECT usage_granularity, expected_usage_count FROM workflow_agent_turns WHERE invocation_id=?
        """, (self.batch.invocation_id,)).fetchone(), ("CALL", 0))
        with self.assertRaises(UsageConflict):
            self.usage.save(self.batch)
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(self.batch, expected_count=None))
        self.assertEqual(self.usage.load_task(self.run_id)[0].batch.expected_count, 0)

    def test_unknown_attempt_never_creates_a_journal_entry(self):
        """用量属于不存在的执行尝试时拒绝写入，不能补造尝试或留下孤立明细。"""
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(self.batch, invocation_id="missing"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_model_calls").fetchone()[0], 0)

    def test_missing_usage_does_not_drop_failed_attempt(self):
        """失败尝试即使没有任何用量也需出现在查询结果中，任务不存在则明确报错。"""
        self.seed_failure()
        attempt, = self.usage.load_task(self.run_id)
        self.assertEqual(attempt.status, AttemptStatus.FAILED)
        self.assertIsNone(attempt.batch)
        with self.assertRaises(KeyError):
            self.usage.load_task(self.run_id + 100)

    def test_replay_keeps_old_journal_and_lease(self):
        """重复回放同一回执只新增一条明细，保持原有执行日志、步骤状态和租约。"""
        before = self.store.get(self.run_id)
        self.assertEqual(self.usage.save(self.batch), 1)
        self.assertEqual(self.usage.save(self.batch), 0)
        self.assertEqual(self.store.get(self.run_id), before)
        attempt, = self.usage.load_task(self.run_id)
        self.assertEqual((attempt.batch, attempt.attempt_no, attempt.status),
                         (self.batch, 1, AttemptStatus.STARTED))

    def test_two_connections_replay_one_call(self):
        """两个数据库连接并发写入同一笔模型调用时，只有一个连接实际新增记录。"""
        ready = Barrier(2)

        def write():
            ready.wait(timeout=5)
            return SQLiteUsageStore(path=self.path).save(self.batch)

        with ThreadPoolExecutor(2) as pool:
            results = [pool.submit(write) for _ in range(2)]
            self.assertEqual(sorted(f.result(timeout=10) for f in results), [0, 1])

    def test_conflict_rolls_back_new_records_and_range_change(self):
        """同批中出现相互冲突的回执时，回滚已写入的新明细和采集范围变化。"""
        # 先插入一条新消息，再遇到相同编号但内容不同的旧消息。事务应撤销前面的插入。
        initial = replace(self.batch, expected_count=None)
        self.usage.save(initial)
        new = replace(CALL, source_call_id="sdk-A:m2")
        conflict = replace(CALL, total_tokens=16, output_tokens=3)
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(initial, expected_count=2, records=(new, conflict)))
        self.assertEqual(self.usage.load_task(self.run_id)[0].batch, initial)

    def test_final_count_can_be_filled_in_but_not_erased_or_exceeded(self):
        """可以事后补齐应收笔数，确认后不能清空该值或写入超出范围的明细。"""
        initial = replace(self.batch, expected_count=None)
        self.usage.save(initial)
        self.assertEqual(self.usage.save(replace(self.batch, records=())), 0)
        self.usage.save(initial)
        self.assertEqual(self.usage.load_task(self.run_id)[0].batch, self.batch)
        extra = replace(CALL, source_call_id="sdk-A:m2")
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(initial, records=(extra,)))
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(self.batch, granularity=Granularity.TURN,
                                    records=(replace(CALL, source_call_id="@turn"),)))

    def test_price_can_be_filled_once(self):
        """未计价记录可补价一次，尝试写入不同报价时拒绝覆盖已确认金额。"""
        self.usage.save(self.batch)
        priced = replace(self.batch, records=(replace(CALL, charge=PRICE),))
        self.assertEqual(self.usage.save(priced), 0)
        other = replace(PRICE, price_version="demo-2")
        with self.assertRaises(UsageConflict):
            self.usage.save(replace(priced, records=(replace(CALL, charge=other),)))
        self.assertEqual(self.usage.load_task(self.run_id)[0].batch, priced)
