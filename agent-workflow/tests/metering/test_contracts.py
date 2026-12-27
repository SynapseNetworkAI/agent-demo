"""只检查框架自身的契约。业务行为放在单独运行的 *_lab.py 中。"""

import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import create_autospec

from agent_workflow.metering import (
    AttemptUsage, Coverage, Granularity, PriceCatalog, UsageAdapter, UsageStore,
)
from agent_workflow.workflow.domain.entities import AttemptStatus, StepPurpose
from tests.metering.fixtures import BATCH, CALL, PRICE


class MeteringContracts(unittest.TestCase):
    def test_pricing_keeps_original_receipt(self):
        with self.assertRaises(FrozenInstanceError):
            CALL.charge = PRICE
        priced = replace(CALL, charge=PRICE)
        self.assertIsNone(BATCH.records[0].charge)
        self.assertEqual(priced.charge.money.cost_amount, 19_040)

    def test_missing_and_confirmed_empty_are_distinct(self):
        attempt = AttemptUsage(step_id="execute-1", purpose=StepPurpose.DEVELOP,
                               invocation_id="i1", attempt_no=1, status=AttemptStatus.FAILED, batch=None)
        zero = replace(attempt, batch=replace(BATCH, expected_count=0, records=()))
        self.assertIsNone(attempt.batch)
        self.assertEqual(zero.batch.expected_count, 0)
        self.assertEqual(set(Granularity), {"CALL", "TURN"})
        self.assertEqual(set(Coverage), {"COMPLETE", "PARTIAL", "UNKNOWN"})

    def test_interfaces_require_explicit_identity_and_price_time(self):
        # 明确要求调用方提供 invocation_id 和调用时刻，避免从旧会话猜归属、按今天计价。
        with self.assertRaises(TypeError):
            create_autospec(UsageAdapter, instance=True).extract(object())
        with self.assertRaises(TypeError):
            create_autospec(PriceCatalog, instance=True).resolve(provider="demo", model="flash")
        with self.assertRaises(TypeError):
            create_autospec(UsageStore, instance=True).load_task()
