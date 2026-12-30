"""13.4 用真实执行日志和 SQLite 验证计量端到端流程。"""

from agent_harness_sdk.metering.deepseek import DeepSeekTurn, DeepSeekUsageAdapter
from agent_harness_sdk.metering import CostCalculator, Money, UsageRecorder, VersionedPriceCatalog
from agent_workflow.metering import Coverage, SQLiteUsageStore, TaskCostReporter
from tests.metering.fixtures import RULE
from tests.metering.usage_lab import message
from tests.workflow.test_execution_journal import JournalFixture


class MeteringPipelineTests(JournalFixture):
    def test_replaying_one_input_with_two_responses_does_not_double_cost(self):
        """同一业务输入有两次模型响应，重复回放后仍只计两笔，任务与步骤的 Token 和费用汇总一致。"""
        # begin 建立一个真实的尝试号。用本地构造的两个 SDK 响应代替付费调用。
        invocation = self.begin()
        turn = DeepSeekTurn(session_id="sdk-A", provider="demo", model="flash",
                            events=(message("m1"), message("m2")), complete=True)
        batch = DeepSeekUsageAdapter().extract(turn, invocation_id=invocation)
        store = SQLiteUsageStore(path=self.path)
        calculator = CostCalculator(catalog=VersionedPriceCatalog(rules=(RULE,)))
        recorder = UsageRecorder(calculator=calculator, store=store)

        # 正常保存一次，业务确认后再次收到同一批数据。重复写入不能新增明细。
        self.assertEqual(recorder.record(batch), 2)
        self.complete(invocation)
        self.assertEqual(recorder.record(batch), 0)

        # 在新的仓储实例上读回费用，证明来自持久化记录。2 × 15 Token，2 × 19 040 纳元。
        reporter = TaskCostReporter(store=SQLiteUsageStore(path=self.path))
        report = reporter.for_task(self.run_id)
        self.assertEqual(report.summary.coverage, Coverage.COMPLETE)
        self.assertEqual((report.summary.attempt_count, report.summary.record_count), (1, 2))
        self.assertEqual(report.summary.known_tokens, 30)
        self.assertEqual(report.summary.known_costs, (Money(currency="CNY", cost_amount=38_080),))
        self.assertEqual(report.steps[0].summary, report.summary)
