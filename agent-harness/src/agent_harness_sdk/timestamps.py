"""用量记录沿用固定东八区秒级时间，统一按模型事件发生时间查价。"""

from datetime import datetime, timedelta, timezone

# 固定偏移避免 API 和 Worker 在不同时区运行时产生偏差。
DB_ZONE = timezone(timedelta(hours=8))


def db_time(unix_ms: int) -> str:
    """忽略秒以下的部分。例如 1234 毫秒写成 1970-01-01 08:00:01。"""
    return datetime.fromtimestamp(unix_ms // 1000, DB_ZONE).strftime("%Y-%m-%d %H:%M:%S")


def unix_ms(text: str) -> int:
    """把没有时区后缀的数据库时间按东八区解释，恢复为整秒对应的 Unix 毫秒。"""
    local = datetime.fromisoformat(text).replace(tzinfo=DB_ZONE)
    return int(local.timestamp()) * 1000
