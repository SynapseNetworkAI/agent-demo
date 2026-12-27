"""13.1～13.2。验证用量校验与两种 SDK 的适配器。事件均为最小离线样本。"""

import unittest
from dataclasses import replace

from agent_harness import FinishReason, RunResult, TokenUsage
from agent_workflow.adapters.usage.deepseek import DeepSeekTurn, DeepSeekUsageAdapter, TimedEvent
from agent_workflow.adapters.usage.local import LocalTurn, LocalUsageAdapter
from agent_workflow.metering import Granularity, UsageConflict
from tests.metering.fixtures import BATCH, CALL, PRICE

TURN = replace(CALL, source_call_id="@turn", input_tokens=None, cache_read_tokens=None,
               cache_write_tokens=None)


class UsageTests(unittest.TestCase):
    def test_valid_usage(self):
        """逐次回执、整轮回执以及已计价的合法用量都能通过领域校验。"""
        self.assertIsNone(CALL.validate())
        self.assertIsNone(TURN.validate())
        self.assertIsNone(replace(CALL, charge=PRICE).validate())

    def test_known_zero_differs_from_missing_input(self):
        """输入分项明确为零时允许零金额，分项未知的整轮记录也可保留，但含义不同。"""
        # 整轮回执如果明确提供三项输入，即使全部为 0 也能正常计价。
        free = replace(PRICE, money=replace(PRICE.money, cost_amount=0))
        usage = replace(TURN, input_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                        output_tokens=0, total_tokens=0, duration_ms=0, charge=free)
        self.assertIsNone(usage.validate())
        self.assertIsNone(replace(TURN, total_tokens=TURN.output_tokens).validate())

    def test_bad_charge(self):
        """币种格式、金额类型或价格版本无效时拒绝费用记录，避免污染任务成本。"""
        for changes in (dict(currency="cny"), dict(currency="CN1"), dict(currency="CN"),
                        dict(currency="ＣＮＹ"), dict(cost_amount=-1), dict(cost_amount=True)):
            charge = replace(PRICE, money=replace(PRICE.money, **changes))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(CALL, charge=charge).validate()
        for charge in (replace(PRICE, price_version="  "), replace(PRICE, money=None)):
            with self.subTest(charge=charge), self.assertRaises(ValueError):
                replace(CALL, charge=charge).validate()

    def test_invalid_usage(self):
        """模型归属缺失、计数或耗时非法、总量矛盾及价格版本为空时拒绝用量。"""
        for bad in (dict(source_call_id=" "), dict(model=""), dict(provider="\t"),
                    dict(model=None), dict(created_at=True), dict(duration_ms=False),
                    dict(input_tokens=-1, total_tokens=4), dict(cache_write_tokens=True),
                    dict(output_tokens=2.0), dict(total_tokens=13), dict(duration_ms=-1),
                    dict(cache_read_tokens=None), dict(charge=replace(PRICE, price_version=""))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(CALL, **bad).validate()

    def test_unknown_input_cannot_be_mispriced(self):
        """整轮数据缺少输入拆分时，禁止把它伪装为单次调用、只填部分分项或直接附上费用。"""
        for bad in (dict(total_tokens=1), dict(source_call_id="m1"), dict(charge=PRICE),
                    dict(input_tokens=0), dict(output_tokens=True), dict(total_tokens=15.0)):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(TURN, **bad).validate()


USAGE = {"inputTokens": 10, "cacheReadTokens": 2, "cacheWriteTokens": 1,
         "outputTokens": 2, "totalTokens": 15}


def message(key="m1", usage=USAGE):
    data = {"message": {"id": key}}
    if usage is not None:
        data["usage"] = usage
    return TimedEvent(at_ms=3_000, payload={"type": "assistant/message", "data": data})


class DeepSeekTests(unittest.TestCase):
    def test_archived_model_message(self):
        """回放真实修复轮的一条响应时，保留发生时间和各项 Token，不能据此认定已收齐整轮用量。"""
        # AG-2 修复轮的第 1 次模型响应。替换消息编号，只保留计量字段。
        # data.usage 和 data.message 同级，time 在事件顶层，正文和工具入参都不参与计算。
        event = TimedEvent(at_ms=1_798_275_396_129, payload={
            "type": "assistant/message", "seq": 16, "time": 1_798_275_396_129,
            "data": {
                "turn": 1, "step": 1,
                "message": {"id": "m1", "role": "assistant", "source": {
                    "kind": "model", "provider": "deepseek-official", "model": "deepseek-flash",
                }},
                "usage": {"inputTokens": 1356, "outputTokens": 84, "cacheReadTokens": 8704,
                          "cacheWriteTokens": 0, "totalTokens": 10144},
            },
        })
        # 本例只演示一个消息的转换。完整修复轮还有 16 个响应，此处绝不能宣称已收齐。
        source = DeepSeekTurn(session_id="sdk-A", provider="deepseek-official", model="deepseek-flash",
                              events=(event,), complete=False)
        batch = DeepSeekUsageAdapter().extract(source, invocation_id="i1")
        usage = replace(CALL, provider="deepseek-official", model="deepseek-flash",
                        created_at="2026-12-26 16:56:36", input_tokens=1356, output_tokens=84,
                        cache_read_tokens=8704, cache_write_tokens=0, total_tokens=10144)
        self.assertEqual(batch, replace(BATCH, records=(usage,), expected_count=None))

    def extract(self, *events, complete=True):
        source = DeepSeekTurn(session_id="sdk-A", provider="demo", model="flash",
                              events=events, complete=complete)
        return DeepSeekUsageAdapter().extract(source, invocation_id="i1")

    def test_only_distinct_model_messages_count(self):
        """同一模型消息重复出现时只计一次，其他类型的事件不增加调用笔数。"""
        noise = tuple(TimedEvent(at_ms=3_000, payload={"type": kind, "data": {"usage": USAGE}})
                      for kind in ("assistant/delta", "tool/call", "tool/result", "turn/end"))
        self.assertEqual(self.extract(message(), *noise, message()), BATCH)

    def test_missing_usage_keeps_denominator(self):
        """有消息编号却缺少用量时仍计入应收笔数，让报告能反映漏采。"""
        self.assertEqual(self.extract(message(), message("m2", None)), replace(BATCH, expected_count=2))

    def test_later_usage_fills_in_a_gap_in_first_seen_order(self):
        """迟到的用量能够填补原消息的缺口，明细仍按消息首次出现的顺序排列。"""
        # m1 缺失的用量后来补齐，m2 再次出现时没有用量，不能清空已确认的记录。
        batch = self.extract(message("m1", None), message("m2"), message(), message("m2", None))
        expected = (CALL, replace(CALL, source_call_id="sdk-A:m2"))
        self.assertEqual(batch, replace(BATCH, expected_count=2, records=expected))

    def test_missing_identity_keeps_other_records_but_scope_is_unknown(self):
        """部分响应缺少消息编号时保留其他可信明细，整轮应收笔数标为未知。"""
        self.assertEqual(self.extract(message(), message("")), replace(BATCH, expected_count=None))

    def test_contradictory_usage_must_not_be_silently_repaired(self):
        """供应商给出的总量与分项不一致时拒绝该记录，不擅自修正用量。"""
        with self.assertRaises(ValueError):
            self.extract(message(usage=USAGE | {"totalTokens": 99}))

    def test_unknown_scope_keeps_received_records(self):
        """事件范围不完整或没有有效响应时不推测应收笔数，已经确认的记录仍保留。"""
        self.assertEqual(self.extract(message(), complete=False), replace(BATCH, expected_count=None))
        self.assertIsNone(self.extract().expected_count)
        self.assertIsNone(self.extract(message("")).expected_count)

    def test_missing_zero_cache_fields_and_total(self):
        """SDK 省略零值缓存字段和总量时，缓存按零处理，总量由有效分项求和。"""
        event = message(usage={"inputTokens": 10, "outputTokens": 2})
        expected = replace(CALL, cache_read_tokens=0, cache_write_tokens=0, total_tokens=12)
        self.assertEqual(self.extract(event).records, (expected,))

    def test_local_sdk_replay_omits_zero_cache_counts(self):
        """本地回放仅返回输入、输出和总量时，接受原总量并把缺省的两类缓存计数补零。"""
        # 官方 SDK 连接本地回放服务时返回的 usage 只含这三个字段。
        event = message(usage={"inputTokens": 10, "outputTokens": 1, "totalTokens": 11})
        expected = replace(CALL, output_tokens=1, cache_read_tokens=0, cache_write_tokens=0,
                           total_tokens=11)
        self.assertEqual(self.extract(event).records, (expected,))

    def test_model_identity_and_input_counts_must_be_reliable(self):
        """响应模型不匹配或计数出现布尔值、小数和显式空值时拒绝登记。"""
        mismatched = message()
        mismatched.payload["data"]["message"]["source"] = {"model": "other"}
        with self.assertRaises(UsageConflict):
            self.extract(mismatched)
        for bad in ({"inputTokens": True}, {"outputTokens": 1.5}, {"cacheReadTokens": None}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.extract(message(usage=USAGE | bad))

    def test_conflicting_duplicates(self):
        """同一消息编号返回两份不同的用量时报告冲突，避免覆盖原记录或重复计费。"""
        with self.assertRaises(UsageConflict):
            self.extract(message(), message(usage=USAGE | {"totalTokens": 16, "outputTokens": 3}))


class LocalTests(unittest.TestCase):
    def extract(self, usage):
        result = RunResult(session_id="s", turn_id="t", final_response="完成",
                           finish_reason=FinishReason.COMPLETED, model_calls=4,
                           usage=usage, duration_ms=260)
        source = LocalTurn(provider="demo", model="flash", at_ms=3_000, result=result)
        return LocalUsageAdapter().extract(source, invocation_id="i1")

    def test_one_receipt_even_if_four_decisions(self):
        """自研 SDK 一轮内进行了四次模型决策，也只能按实际收到的一份整轮回执计量。"""
        batch = self.extract(TokenUsage(input_tokens=13, output_tokens=2, total_tokens=15))
        self.assertEqual(batch, replace(BATCH, granularity=Granularity.TURN,
                                        records=(replace(TURN, duration_ms=260),)))

    def test_missing_usage_is_not_zero(self):
        """整轮回执缺少用量时保留应收一份、实收零份的缺口，不能登记免费调用。"""
        self.assertEqual(self.extract(None), replace(BATCH, granularity=Granularity.TURN, records=()))

    def test_contradictory_totals(self):
        """整轮输入加输出与总量不符时拒绝记录，避免用矛盾的数字统计成本。"""
        with self.assertRaises(ValueError):
            self.extract(TokenUsage(input_tokens=13, output_tokens=2, total_tokens=14))
