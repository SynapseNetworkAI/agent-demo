"""任务费用只读投影。使用真实执行日志和临时 SQLite，不依赖开发库或外部 SDK。"""

from dataclasses import replace

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_harness_sdk.metering import Granularity, Money
from agent_workflow.metering import SQLiteUsageStore
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from tests.metering.fixtures import BATCH, CALL, PRICE
from tests.workflow.test_execution_journal import JournalFixture


class TaskCostTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.addCleanup(setattr, app, "dependency_overrides", app.dependency_overrides)
        app.dependency_overrides = {database_path: lambda: self.path, local_actor: lambda: "tester"}
        self.client = self.enterContext(TestClient(app))
        self.url = f"/api/tasks/{self.run_id}/cost"
        self.usage = SQLiteUsageStore(path=self.path)

    def report(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        return response.json()

    def test_missing_task_and_other_owner_look_the_same(self):
        """访问他人的任务成本与查询不存在的任务都返回相同的未找到响应，避免泄露任务归属。"""
        self.begin()
        app.dependency_overrides[local_actor] = lambda: "another-user"
        for url in (self.url, "/api/tasks/999/cost"):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 404)
            self.assertEqual(response.json(), {"detail": "没有找到该任务"})

    def test_no_attempt_missing_evidence_and_confirmed_zero_are_distinct(self):
        """区分尚未执行、已执行但缺回执和已确认零调用三种情况，不能把无数据当作免费。"""
        initial = self.report()
        self.assertEqual(initial["steps"], [])
        self.assertEqual(initial["summary"]["coverage"], "UNKNOWN")
        self.assertEqual(initial["summary"]["usage_status"], "UNKNOWN")
        self.assertEqual(initial["summary"]["pricing_status"], "UNKNOWN")
        invocation = self.begin()
        missing = self.report()["summary"]
        self.assertEqual((missing["attempt_count"], missing["coverage"]), (1, "UNKNOWN"))
        self.usage.save(replace(BATCH, invocation_id=invocation, expected_count=0, records=()))
        zero = self.report()["summary"]
        self.assertEqual((zero["usage_status"], zero["pricing_status"]), ("COMPLETE", "UNKNOWN"))
        self.assertEqual((zero["coverage"], zero["complete_attempts"], zero["known_costs"]),
                         ("COMPLETE", 1, []))

    def test_currency_precision_replay_and_read_only_response(self):
        """多币种费用按原精度返回，重复上报不增加费用，查看成本不修改任务状态。"""
        invocation = self.begin()
        # 金额超过 JavaScript 的安全整数范围。JSON 需保留纳单位的最后一位。
        usd = Money(currency="USD", cost_amount=9_007_199_254_740_993)
        first = replace(CALL, charge=PRICE)
        second = replace(CALL, source_call_id="sdk-A:m2", charge=replace(PRICE, money=usd))
        batch = replace(BATCH, invocation_id=invocation, records=(first, second), expected_count=2)
        self.assertEqual(self.usage.save(batch), 2)
        self.assertEqual(self.usage.save(batch), 0)
        before = self.store.get(self.run_id)
        result = self.report()
        self.assertEqual(self.report(), result)
        self.assertEqual(self.store.get(self.run_id), before)
        summary = dict(coverage="COMPLETE", attempt_count=1, complete_attempts=1,
                       usage_status="COMPLETE", collected_attempts=1,
                       pricing_status="PRICED", priced_records=2, missing_breakdown_records=0,
                       record_count=2, call_records=2, unpriced_records=0, known_tokens=30,
                       known_costs=[{"currency": "CNY", "cost_amount": "19040"},
                                    {"currency": "USD", "cost_amount": str(usd.cost_amount)}])
        # 只公开汇总，不能带出会话编号、原始响应或含内部标识的模型明细。
        self.assertEqual(result, dict(run_id=self.run_id, summary=summary, steps=[
            dict(step_id="execute-1", purpose="DEVELOP", summary=summary)]))

    def test_manual_retry_keeps_both_charges_on_one_step(self):
        """失败后人工重试同一步骤，两次尝试产生的费用均计入步骤和任务总额。"""
        # 失败前产生的用量也要计入。后一次是真实重试，使用相同的响应编号仍应独立累计。
        invocation = self.begin()
        paid = replace(BATCH, invocation_id=invocation, records=(replace(CALL, charge=PRICE),))
        self.usage.save(paid)
        failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.SDK_REJECTED,
                                 error_message="模型拒绝后续请求")
        self.assertTrue(self.journal.record_failure(self.ticket, invocation, failure, clock=lambda: 4000))
        response = self.client.post(f"/api/tasks/{self.run_id}/retry",
                                    json={"request_id": "retry-1", "expected_version": 3})
        self.assertEqual(response.status_code, 202, response.text)
        self.assertIsNotNone(self.store.claim(self.run_id, "execute-1", "B", now=9000, ttl=8000))
        current = self.store.get(self.run_id)
        second = self.journal.begin(current.run, current.steps[0], "sdk-B", "重试", lambda: 10000)
        self.usage.save(replace(paid, invocation_id=second))
        result = self.report()
        step, = result["steps"]
        self.assertEqual(step["summary"], result["summary"])
        self.assertEqual(step["summary"]["attempt_count"], 2)
        self.assertEqual(step["summary"]["known_costs"], [{"currency": "CNY", "cost_amount": "38080"}])

    def test_unpriced_turn_is_not_a_single_call(self):
        """整轮回执缺少输入拆分时可标记采集完成，但仍未计价且不计作一次模型请求。"""
        turn = replace(CALL, source_call_id="@turn", input_tokens=None,
                       cache_read_tokens=None, cache_write_tokens=None)
        self.usage.save(replace(BATCH, invocation_id=self.begin(),
                                granularity=Granularity.TURN, records=(turn,)))
        summary = self.report()["summary"]
        self.assertEqual((summary["usage_status"], summary["collected_attempts"]), ("COMPLETE", 1))
        self.assertEqual((summary["pricing_status"], summary["priced_records"]), ("UNPRICED", 0))
        self.assertEqual(summary["missing_breakdown_records"], 1)
        self.assertEqual((summary["coverage"], summary["known_tokens"], summary["known_costs"]),
                         ("PARTIAL", 15, []))
        self.assertEqual((summary["record_count"], summary["call_records"], summary["unpriced_records"]),
                         (1, 0, 1))

    def test_price_and_collection_can_change_independently(self):
        """已收到的明细可以全部计价但仍有漏采，补齐明细后也可能仍有未计价记录。"""
        # 只收到一部分回执时，已知记录仍可以全部计价。补齐用量后可能反而还有一条未计价。
        batch = replace(BATCH, invocation_id=self.begin(), expected_count=2,
                        records=(replace(CALL, charge=PRICE),))
        self.usage.save(batch)
        partial = self.report()["summary"]
        self.assertEqual((partial["usage_status"], partial["pricing_status"]), ("PARTIAL", "PRICED"))
        self.usage.save(replace(batch, records=(replace(CALL, source_call_id="second"),)))
        full = self.report()["summary"]
        self.assertEqual((full["usage_status"], full["pricing_status"]), ("COMPLETE", "PARTIAL"))
        self.assertEqual((full["collected_attempts"], full["priced_records"], full["record_count"]), (1, 1, 2))
        self.assertEqual(full["missing_breakdown_records"], 0)
