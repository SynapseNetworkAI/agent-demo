"""13.1～13.2。手写用量校验与两种 SDK 的适配器。事件均为最小离线样本。"""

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

    def test_invalid_usage(self):
        for bad in (dict(source_call_id=" "), dict(model=""), dict(provider=""),
                    dict(input_tokens=-1, total_tokens=4), dict(cache_write_tokens=True),
                    dict(output_tokens=2.0), dict(total_tokens=13), dict(duration_ms=-1),
                    dict(cache_read_tokens=None), dict(charge=replace(PRICE, price_version=""))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replace(CALL, **bad).validate()

    def test_unknown_input_cannot_be_mispriced(self):
        for bad in (dict(total_tokens=1), dict(source_call_id="m1"), dict(charge=PRICE)):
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

    def test_unknown_scope_keeps_received_records(self):
        self.assertEqual(self.extract(message(), complete=False), replace(BATCH, expected_count=None))
        self.assertIsNone(self.extract().expected_count)
        self.assertIsNone(self.extract(message("")).expected_count)

    def test_missing_zero_cache_fields_and_total(self):
        event = message(usage={"inputTokens": 10, "outputTokens": 2})
        expected = replace(CALL, cache_read_tokens=0, cache_write_tokens=0, total_tokens=12)
        self.assertEqual(self.extract(event).records, (expected,))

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
