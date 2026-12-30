"""SQLite 用固定东八区的日期文本。Worker、领域对象和 HTTP 接口沿用 Unix 毫秒。"""

from agent_harness_sdk.timestamps import db_time, unix_ms

TIME_COLUMNS = frozenset({
    "created_at", "updated_at", "started_at", "completed_at", "dispatched_at", "lease_until",
    "next_retry_at",
})


def lease_parts(unix_ms: int) -> tuple[str, str]:
    """租约必须精确到毫秒。SQL 按日期和三位尾数依次比较，避免提前接管。"""
    return db_time(unix_ms), f"{unix_ms % 1000:03d}"
