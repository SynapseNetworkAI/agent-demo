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
        self.assertIsNone(CALL.validate())
        self.assertIsNone(TURN.validate())
        self.assertIsNone(replace(CALL, charge=PRICE).validate())

    def test_known_zero_differs_from_missing_input(self):
        # 整轮回执如果明确提供三项输入，即使全部为 0 也能正常计价。
        free = replace(PRICE, money=replace(PRICE.money, cost_amount=0))
        usage = replace(TURN, input_tokens=0, cache_read_tokens=0, cache_write_tokens=0,
                        output_tokens=0, total_tokens=0, duration_ms=0, charge=free)
        self.assertIsNone(usage.validate())
        self.assertIsNone(replace(TURN, total_tokens=TURN.output_tokens).validate())

    def test_bad_charge(self):
        for changes in (dict(currency="cny"), dict(currency="CN1"), dict(currency="CN"),
                        dict(currency="ＣＮＹ"), dict(cost_amount=-1), dict(cost_amount=True)):
            charge = replace(PRICE, money=replace(PRICE.money, **changes))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                replace(CALL, charge=charge).validate()
        for charge in (replace(PRICE, price_version="  "), replace(PRICE, money=None)):
            with self.subTest(charge=charge), self.assertRaises(ValueError):
                replace(CALL, charge=charge).validate()

    def test_invalid_usage(self):
        for bad in (dict(source_call_id=" "), dict(model=""), dict(provider="\t"),
                    dict(model=None), dict(created_at=True), dict(duration_ms=False),
                    dict(input_tokens=-1, total_tokens=4), dict(cache_write_tokens=True),
                    dict(output_tokens=2.0), dict(total_tokens=13), dict(duration_ms=-1),
                    dict(cache_read_tokens=None), dict(charge=replace(PRICE, price_version=""))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(CALL, **bad).validate()

    def test_unknown_input_cannot_be_mispriced(self):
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
        noise = tuple(TimedEvent(at_ms=3_000, payload={"type": kind, "data": {"usage": USAGE}})
                      for kind in ("assistant/delta", "tool/call", "tool/result", "turn/end"))
        self.assertEqual(self.extract(message(), *noise, message()), BATCH)

    def test_missing_usage_keeps_denominator(self):
        self.assertEqual(self.extract(message(), message("m2", None)), replace(BATCH, expected_count=2))

    def test_later_usage_fills_in_a_gap_in_first_seen_order(self):
        # m1 缺失的用量后来补齐，m2 再次出现时没有用量，不能清空已确认的记录。
        batch = self.extract(message("m1", None), message("m2"), message(), message("m2", None))
        expected = (CALL, replace(CALL, source_call_id="sdk-A:m2"))
        self.assertEqual(batch, replace(BATCH, expected_count=2, records=expected))

    def test_missing_identity_keeps_other_records_but_scope_is_unknown(self):
        self.assertEqual(self.extract(message(), message("")), replace(BATCH, expected_count=None))

    def test_contradictory_usage_must_not_be_silently_repaired(self):
        with self.assertRaises(ValueError):
            self.extract(message(usage=USAGE | {"totalTokens": 99}))

    def test_unknown_scope_keeps_received_records(self):
        self.assertEqual(self.extract(message(), complete=False), replace(BATCH, expected_count=None))
        self.assertIsNone(self.extract().expected_count)
        self.assertIsNone(self.extract(message("")).expected_count)

    def test_missing_zero_cache_fields_and_total(self):
        event = message(usage={"inputTokens": 10, "outputTokens": 2})
        expected = replace(CALL, cache_read_tokens=0, cache_write_tokens=0, total_tokens=12)
        self.assertEqual(self.extract(event).records, (expected,))

    def test_local_sdk_replay_omits_zero_cache_counts(self):
        # 官方 SDK 连接本地回放服务时返回的 usage 只含这三个字段。
        event = message(usage={"inputTokens": 10, "outputTokens": 1, "totalTokens": 11})
        expected = replace(CALL, output_tokens=1, cache_read_tokens=0, cache_write_tokens=0,
                           total_tokens=11)
        self.assertEqual(self.extract(event).records, (expected,))

    def test_model_identity_and_input_counts_must_be_reliable(self):
        mismatched = message()
        mismatched.payload["data"]["message"]["source"] = {"model": "other"}
        with self.assertRaises(UsageConflict):
            self.extract(mismatched)
        for bad in ({"inputTokens": True}, {"outputTokens": 1.5}, {"cacheReadTokens": None}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.extract(message(usage=USAGE | bad))

    def test_conflicting_duplicates(self):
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
        batch = self.extract(TokenUsage(input_tokens=13, output_tokens=2, total_tokens=15))
        self.assertEqual(batch, replace(BATCH, granularity=Granularity.TURN,
                                        records=(replace(TURN, duration_ms=260),)))

    def test_missing_usage_is_not_zero(self):
        self.assertEqual(self.extract(None), replace(BATCH, granularity=Granularity.TURN, records=()))

    def test_contradictory_totals(self):
        with self.assertRaises(ValueError):
            self.extract(TokenUsage(input_tokens=13, output_tokens=2, total_tokens=14))
