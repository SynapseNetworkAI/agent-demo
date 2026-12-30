"""用量由执行尝试直接持有。计量代码无权变更业务状态、领取代次或重试预算。"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass, replace
from itertools import groupby
from pathlib import Path

from agent_harness_sdk.metering import Charge, Granularity, ModelUsage, Money, UsageBatch, UsageConflict

from ..database import open_database
from ..workflow.domain.entities import AttemptStatus, StepPurpose
from .models import AttemptUsage


def _usage(row: sqlite3.Row) -> ModelUsage:
    """SQLite 的 created_at 已是东八区文本。金额三列全空表示未定价，零是已知金额。"""
    charge = None
    if row["price_version"] is not None:
        charge = Charge(price_version=row["price_version"],
                        money=Money(currency=row["currency"], cost_amount=row["cost_amount"]))
    return ModelUsage(
        source_call_id=row["source_call_id"], provider=row["provider"], model=row["model"],
        created_at=row["created_at"], duration_ms=row["duration_ms"], charge=charge,
        input_tokens=row["input_tokens"], cache_read_tokens=row["cache_read_tokens"],
        cache_write_tokens=row["cache_write_tokens"], output_tokens=row["output_tokens"],
        total_tokens=row["total_tokens"],
    )


def _price(item: ModelUsage) -> tuple[str | None, int | None, str | None]:
    if item.charge is None:
        return None, None, None
    return item.charge.price_version, item.charge.money.cost_amount, item.charge.money.currency


@dataclass(frozen=True, slots=True, kw_only=True)
class SQLiteUsageStore:
    """只打开已有数据库。每次单独建立连接，多个 Worker 可安全并发重放。"""

    path: Path
    # 看板传入服务端身份，命令行和 Worker 保持本机全库读取。仅用于报告查询。
    read_as: str | None = None

    def save(self, batch: UsageBatch) -> int:
        """合并粒度、应有条数和明细。仅允许未知变已知，冲突时整个事务回滚。"""
        batch.validate()
        with closing(open_database(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            # 先取得写锁，再读取已提交的范围和明细。第二个写者能看到第一个的结果。
            db.execute("BEGIN IMMEDIATE")
            expected = self._merge_scope(db, batch)
            existing = {row["source_call_id"]: _usage(row) for row in db.execute(
                "SELECT * FROM workflow_model_calls WHERE invocation_id=?", (batch.invocation_id,)
            )}
            added = 0
            for item in batch.records:
                previous = existing.get(item.source_call_id)
                if previous is None:
                    db.execute("""
                        INSERT INTO workflow_model_calls (
                            invocation_id, granularity, source_call_id, provider, model, created_at,
                            input_tokens, cache_read_tokens, cache_write_tokens, output_tokens,
                            total_tokens, duration_ms, price_version, cost_amount, currency
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (batch.invocation_id, batch.granularity, item.source_call_id,
                          item.provider, item.model, item.created_at, item.input_tokens,
                          item.cache_read_tokens, item.cache_write_tokens, item.output_tokens,
                          item.total_tokens, item.duration_ms, *_price(item)))
                    added += 1
                elif replace(previous, charge=None) != replace(item, charge=None):
                    raise UsageConflict("同一响应编号的用量、模型或时间不一致")
                elif item.charge is not None and item.charge != previous.charge:
                    if previous.charge is not None:
                        raise UsageConflict("已计价的记录不能更换价格快照")
                    self._fill_price(db, batch.invocation_id, item)
            if expected is not None and len(existing) + added > expected:
                raise UsageConflict("累计用量记录数超过已确认的应有条数")
        return added

    @staticmethod
    def _fill_price(db: sqlite3.Connection, invocation_id: str, item: ModelUsage) -> None:
        """SDK 重放和离线补价复用同一条条件更新。既不新增调用，也不重写已有价格。"""
        changed = db.execute("""
            UPDATE workflow_model_calls SET price_version=?, cost_amount=?, currency=?
            WHERE invocation_id=? AND source_call_id=? AND price_version IS NULL
              AND cost_amount IS NULL AND currency IS NULL
        """, (*_price(item), invocation_id, item.source_call_id))
        if changed.rowcount != 1:
            raise UsageConflict("补价时调用记录已变化")

    def unpriced(self, run_id: int | None) -> tuple[tuple[str, ModelUsage], ...]:
        """按执行尝试读取未计价行。失败和中断也可能已经产生费用，不能按状态过滤。"""
        with closing(open_database(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            if run_id is not None and not db.execute(
                    "SELECT 1 FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone():
                raise KeyError(run_id)
            rows = db.execute("""
                SELECT c.* FROM workflow_model_calls c
                JOIN workflow_agent_turns t ON t.invocation_id=c.invocation_id
                WHERE c.price_version IS NULL AND (? IS NULL OR t.run_id=?)
                ORDER BY c.id
            """, (run_id, run_id))
            return tuple((row["invocation_id"], _usage(row)) for row in rows)

    def apply_prices(self, items: tuple[tuple[str, ModelUsage], ...]) -> int:
        """整批原子提交。查价发生在写锁之外，锁内核对事实，防止把旧价格贴到新用量上。"""
        if not items:
            return 0
        with closing(open_database(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            updated = 0
            for invocation, item in items:
                item.validate()
                if item.charge is None:
                    raise ValueError("补价记录必须携带价格快照")
                row = db.execute("""SELECT * FROM workflow_model_calls
                                    WHERE invocation_id=? AND source_call_id=?""",
                                 (invocation, item.source_call_id)).fetchone()
                if row is None:
                    raise UsageConflict("补价前原调用已删除")
                current = _usage(row)
                if replace(current, charge=None) != replace(item, charge=None):
                    raise UsageConflict("补价前用量已变化，请重新检查")
                if current.charge is not None:
                    # 另一进程已先提交，保留首个已确认的版本，即使两个进程使用不同价目。
                    continue
                self._fill_price(db, invocation, item)
                updated += 1
            return updated

    @staticmethod
    def _merge_scope(db: sqlite3.Connection, batch: UsageBatch) -> int | None:
        """只写执行日志上的两个计量字段。未知范围不能覆盖已确认的 0 或正数。"""
        row = db.execute("""
            SELECT usage_granularity, expected_usage_count FROM workflow_agent_turns WHERE invocation_id=?
        """, (batch.invocation_id,)).fetchone()
        if row is None:
            raise UsageConflict("计量前必须登记执行尝试")
        grain, count = row
        if grain is not None and grain != batch.granularity:
            raise UsageConflict("同一尝试不能混用逐次明细和整轮汇总")
        if count is not None and batch.expected_count not in (None, count):
            raise UsageConflict("同一尝试的应有条数不一致")
        expected = batch.expected_count if count is None else count
        if grain is None or count != expected:
            db.execute("""
                UPDATE workflow_agent_turns SET usage_granularity=?, expected_usage_count=?
                WHERE invocation_id=?
            """, (batch.granularity, expected, batch.invocation_id))
        return expected

    def load_task(self, run_id: int) -> tuple[AttemptUsage, ...]:
        """同一快照读取任务与尝试。LEFT JOIN 保留没有明细的失败、未知与零消耗尝试。"""
        with closing(open_database(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            # 在同一读事务中确认归属再读用量。无权查看与任务不存在返回相同结果。
            owner = db.execute("SELECT submitted_by FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if owner is None or (self.read_as is not None and owner["submitted_by"] != self.read_as):
                raise KeyError(run_id)
            rows = db.execute("""
                SELECT t.invocation_id AS attempt_id, t.step_id, s.purpose, t.attempt_no,
                       t.status, t.usage_granularity, t.expected_usage_count, c.*
                FROM workflow_agent_turns t
                JOIN workflow_steps s ON s.run_id=t.run_id AND s.step_id=t.step_id
                LEFT JOIN workflow_model_calls c ON c.invocation_id=t.invocation_id
                WHERE t.run_id=? ORDER BY t.started_at, t.step_id, t.attempt_no, c.id
            """, (run_id,))
            attempts = []
            for key, group in groupby(rows, key=lambda row: row["attempt_id"]):
                # 每组至少一行。无明细时左连接生成一行 c.id 为 NULL 的占位结果。
                records = list(group)
                row = records[0]
                batch = None
                if row["usage_granularity"] is not None:
                    batch = UsageBatch(
                        invocation_id=key, granularity=Granularity(row["usage_granularity"]),
                        expected_count=row["expected_usage_count"],
                        records=tuple(_usage(r) for r in records if r["id"] is not None),
                    )
                attempts.append(AttemptUsage(
                    invocation_id=key, step_id=row["step_id"], attempt_no=row["attempt_no"],
                    purpose=StepPurpose(row["purpose"]) if row["purpose"] else None,
                    status=AttemptStatus(row["status"]), batch=batch,
                ))
            return tuple(attempts)
