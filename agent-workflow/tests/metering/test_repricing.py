"""价目与历史补价回归。时间固定在东八区，所有数据库写入都使用临时目录。"""
import io
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from agent_workflow.config import load_settings
from agent_harness_sdk.metering import CostCalculator, Granularity, VersionedPriceCatalog
from agent_workflow.metering import RepricingService, SQLiteUsageStore
from agent_workflow.metering.__main__ import main
from agent_workflow.workflow.domain.entities import AttemptErrorCode, AttemptFailure, AttemptStatus
from tests.metering.fixtures import BATCH, CALL, RULE
from tests.workflow.test_execution_journal import JournalFixture
from tests.workflow.test_workflow_lease import submit_task


class OfficialPricesTests(unittest.TestCase):
    def setUp(self):
        # 明确读取项目价目，避免环境变量切到开发者的私人配置。
        settings = load_settings(Path(__file__).resolve().parents[2] / "config/application.toml")
        self.calculator = CostCalculator(catalog=settings.price_catalog)

    def quote(self, moment, model="deepseek-flash"):
        return self.calculator.quote(replace(CALL, created_at=moment,
                                             model=model, provider="deepseek-official"))

    def test_beijing_peak_boundaries_and_holiday(self):
        """按北京时间核对高峰边界和节假日例外，超出有效期或模型未知时不套用价格。"""
        # 周一的两个左闭右开区间。周末、放假日即便在相同钟点也用空闲价。
        for clock, peak in [("08:59:59", False), ("09:00:00", True), ("11:59:59", True),
                            ("12:00:00", False), ("13:59:59", False), ("14:00:00", True),
                            ("17:59:59", True), ("18:00:00", False)]:
            with self.subTest(clock=clock):
                charge = self.quote("2026-12-28 " + clock)
                self.assertEqual(charge.money.cost_amount, 38080 if peak else 19040)
                self.assertEqual(charge.price_version.endswith("-peak"), peak)
        for day in ("2026-12-27", "2027-01-01", "2027-02-08", "2027-10-01"):
            self.assertEqual(self.quote(day + " 10:00:00").money.cost_amount, 19040)
        self.assertIsNone(self.quote("2026-11-30 23:59:59"))
        self.assertIsNone(self.quote("2028-01-01 09:00:00"))
        self.assertIsNone(self.quote("2026-12-27 10:00:00", "unknown-model"))

    def test_pro_and_flash_sum_four_disjoint_categories(self):
        """分别验证 Pro 与 Flash 的四类 Token 计价，缓存部分不得重复计入普通输入。"""
        self.assertEqual(self.quote("2026-12-28 14:00:00", "deepseek-v4-pro").money.cost_amount, 153600)
        # 复算 AG-4 的四类汇总作为独立对照，不能再乘一次 total_tokens。
        record = replace(CALL, provider="deepseek-official", model="deepseek-flash",
                         created_at="2026-12-27 12:23:30", input_tokens=43895, cache_read_tokens=736896,
                         cache_write_tokens=0, output_tokens=10799, total_tokens=791590)
        self.assertEqual(self.calculator.quote(record).money.cost_amount, 101828920)

    def test_invalid_multiplier_and_reserved_version(self):
        """无效的高峰倍率和占用系统保留版本名的价目配置必须被拒绝。"""
        for value in ("0", "NaN", "-1"):
            with self.assertRaises(ValueError):
                VersionedPriceCatalog(rules=(replace(RULE, peak_multiplier=Decimal(value)),))
        with self.assertRaises(ValueError):
            VersionedPriceCatalog(rules=(replace(RULE, peak_multiplier=Decimal(2)),
                                         replace(RULE, version=RULE.version+"-peak", model="other")))


class RepricingTests(JournalFixture):
    def setUp(self):
        super().setUp()
        self.store_usage = SQLiteUsageStore(path=self.path)
        self.service = RepricingService(store=self.store_usage,
                                      calculator=CostCalculator(catalog=VersionedPriceCatalog(rules=(RULE,))))
        self.invocation = self.begin()

    def save(self, *records):
        self.store_usage.save(replace(BATCH, invocation_id=self.invocation,
                                      records=records, expected_count=len(records)))

    def amounts(self):
        return self.db.execute("SELECT cost_amount FROM workflow_model_calls ORDER BY id").fetchall()

    def test_preview_apply_replay_do_not_change_scope_or_task(self):
        """预览不落库，正式补价只更新匹配项，重复执行不重复写入且任务状态保持原样。"""
        self.save(CALL, replace(CALL, source_call_id="b", model="missing"))
        before = self.store.get(self.run_id)
        preview = self.service.run(run_id=self.run_id)
        self.assertEqual((preview.unpriced, preview.matched, preview.updated), (2, 1, 0))
        self.assertEqual(self.amounts(), [(None,), (None,)])
        self.assertEqual(preview.gaps[0].reason, "NO_PRICE")
        with self.assertRaises(KeyError):
            self.service.run(run_id=999, apply=True)
        self.assertEqual(self.service.run(run_id=self.run_id, apply=True).updated, 1)
        self.assertEqual(self.amounts(), [(19040,), (None,)])
        self.assertEqual(self.service.run(apply=True).updated, 0)
        self.assertEqual(self.store.get(self.run_id), before)

    def test_concurrent_reprice_writes_once(self):
        """两个补价进程同时处理同一条未计价记录时，只有一次更新生效。"""
        self.save(CALL)
        with ThreadPoolExecutor(max_workers=2) as pool:
            counts = list(pool.map(lambda _: self.service.run(apply=True).updated, range(2)))
        self.assertEqual(sorted(counts), [0, 1])
        self.assertEqual(self.amounts(), [(19040,)])

    def test_only_requested_failed_task_is_priced_without_restarting_it(self):
        """只补指定失败任务的费用，不重启该任务也不修改其他正在执行的任务。"""
        # 已收到一次响应，下一次被拒绝，调用总数尚不确定。此次补价不能解除阻塞，
        # 也不能给另一个任务中恰好重名的 source_call_id 写入价格。
        self.store_usage.save(replace(BATCH, invocation_id=self.invocation, expected_count=None))
        failure = AttemptFailure(status=AttemptStatus.FAILED, error_code=AttemptErrorCode.SDK_REJECTED,
                                 error_message="后续请求被拒绝")
        self.assertTrue(self.journal.record_failure(self.ticket, self.invocation, failure, clock=lambda: 4000))
        failed = self.store.get(self.run_id)
        other = submit_task(self.store, "other", now=5000)
        self.assertIsNotNone(self.store.claim(other, "execute-1", "B", now=6000, ttl=8000))
        current = self.store.get(other)
        invocation = self.journal.begin(current.run, current.steps[0], "sdk-B", "新任务", lambda: 7000)
        self.store_usage.save(replace(BATCH, invocation_id=invocation))
        self.assertEqual(self.service.run(run_id=self.run_id, apply=True).updated, 1)
        self.assertEqual(self.amounts(), [(19040,), (None,)])
        self.assertEqual(self.store.get(self.run_id), failed)
        self.assertEqual(self.store.get(other), current)
        self.assertEqual(self.service.run(apply=True).updated, 1)

    def test_existing_amount_survives_catalog_change(self):
        """更换价目后再次补价仍保留已经入账的价格版本和金额。"""
        self.save(CALL)
        self.assertEqual(self.service.run(apply=True).updated, 1)
        # 同一时刻如果管理员误换价目，新命令也只能补空值，已保存的报价不会漂移。
        alternative = replace(RULE, version="later", input_per_million=Decimal("100"))
        changed = CostCalculator(catalog=VersionedPriceCatalog(rules=(alternative,)))
        self.assertEqual(replace(self.service, calculator=changed).run(apply=True).updated, 0)
        self.assertEqual(self.db.execute("SELECT price_version, cost_amount FROM workflow_model_calls").fetchall(),
                         [(RULE.version, 19040)])

    def test_failure_rolls_back_all_updates(self):
        """补价过程中任一记录写入失败时，整批金额恢复为操作前的状态。"""
        self.save(CALL, replace(CALL, source_call_id="b"))
        self.db.execute("""CREATE TRIGGER reject_price BEFORE UPDATE ON workflow_model_calls
                           WHEN NEW.source_call_id='b' BEGIN SELECT RAISE(ABORT, 'stop'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.run(apply=True)
        self.assertEqual(self.amounts(), [(None,), (None,)])

    def test_unseparated_turn_is_never_priced_even_when_model_matches(self):
        """整轮用量缺少缓存拆分时，即使有匹配的模型价目也需明确报告缺少分项。"""
        turn = replace(CALL, source_call_id="@turn", input_tokens=None,
                       cache_read_tokens=None, cache_write_tokens=None)
        self.store_usage.save(replace(BATCH, invocation_id=self.invocation,
                                      granularity=Granularity.TURN, records=(turn,)))
        result = self.service.run(apply=True)
        self.assertEqual(result.gaps[0].reason, "MISSING_BREAKDOWN")
        self.assertEqual(self.amounts(), [(None,)])

    def test_cli_requires_scope_and_respects_preview(self):
        """命令行补价必须明确范围，预览只报告匹配情况，正式执行后报告才变为已计价。"""
        self.save(CALL)
        config = self.enterContext(patch("agent_workflow.metering.__main__.load_settings"))
        config.return_value.database = self.path
        config.return_value.price_catalog = self.service.calculator.catalog

        def invoke(*arguments):
            with redirect_stdout(io.StringIO()) as output:
                main(list(arguments))
            return json.loads(output.getvalue())

        rid = str(self.run_id)
        for args in (["reprice"], ["reprice", "--run-id", rid, "--all"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main(args)
        self.assertEqual(invoke("check-prices")["matched"], 1)
        self.assertEqual(invoke("reprice", "--all", "--dry-run")["updated"], 0)
        self.assertEqual(invoke(rid)["summary"]["pricing_status"], "UNPRICED")
        self.assertEqual(invoke("reprice", "--run-id", rid)["updated"], 1)
        self.assertEqual(invoke("reprice", "--all")["updated"], 0)
        self.assertEqual(invoke("report", rid)["summary"]["pricing_status"], "PRICED")
