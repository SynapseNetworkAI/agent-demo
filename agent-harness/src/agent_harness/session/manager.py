"""管理一次任务使用的会话，让上层只操作 Session 接口。"""

from collections.abc import Iterator
from contextlib import contextmanager
from itertools import groupby

from ..config import SessionConfig, get_settings
from .in_memory import InMemorySession
from .session import Session


class MissingSession(LookupError):
    """严格恢复模式下，未找到指定的存储记录。"""


class SessionManager:
    """只持有配置，不在不同任务之间共享可变的会话或数据库连接。"""

    def __init__(self, config: SessionConfig | None = None) -> None:
        # 启动入口传入已解析的配置，独立使用时才读取缓存的默认配置。
        self.config = config if config is not None else get_settings().session

    @staticmethod
    def new(session_id: str | None = None) -> Session:
        """创建独立的临时会话，不读取配置，也不打开数据库。"""
        return InMemorySession(session_id)

    def has_saved_turn(self, session_id: str, turn_id: str) -> bool:
        """供 SDK 调用方核对持久化结果。只返回是否存在，不暴露消息原文和连接。"""
        if self.config.storage == "memory":
            return False
        from .sqllite import SQLiteSessionStore

        with SQLiteSessionStore(self.config.database) as store:
            return store.has_turn(session_id, turn_id)

    @contextmanager
    def open(self, session_id: str | None = None, *, require_existing: bool = False) -> Iterator[Session]:
        """按配置恢复或新建会话。仅在 with 正常结束且开启自动保存时写回。"""
        if session_id is not None and not session_id.strip():
            raise ValueError("会话 ID 不能为空")

        config = self.config
        if require_existing and (session_id is None or config.storage != "sqlite" or not config.database.exists()):
            raise MissingSession("需要可恢复的持久会话")
        if config.storage == "memory":
            yield self.new(session_id)
            return
        if config.storage != "sqlite":
            raise ValueError(f"未知会话存储类型 {config.storage}")

        # 关闭保存时仍允许恢复已有会话。没有可读取的记录时避免创建数据库。
        if not config.auto_save and (session_id is None or not config.database.exists()):
            yield self.new(session_id)
            return

        from .sqllite import SQLiteSessionStore

        # 记录模型实际读取的历史长度。这里只取列表长度，不复制已有消息。
        with SQLiteSessionStore(config.database) as store:
            session: Session | None = store.load(session_id) if session_id is not None else None
            if session is None:
                if require_existing:
                    # 恢复失败不能返回空历史，否则下一轮会覆盖调用方对会话连续性的预期。
                    raise MissingSession("未找到要恢复的会话")
                session = self.new(session_id)

            start = session.message_count
            # 引擎异常离开 with 时跳过写入，内层 with 仍会关闭连接。
            yield session
            if not config.auto_save:
                return

            # 只处理本次 with 新增的尾部。正常 Agent Loop 的每条消息都有 turn_id。
            additions = session.snapshot(start)
            if any(m.turn_id is None for m in additions):
                # 手工插入了会话级消息，走完整快照校验以保留它们的相对顺序。
                store.save(session)
                return

            # 一个 with 可以连续执行多个 run。按追加顺序分组，每一轮单独提交。
            for turn_id, group in groupby(additions, key=lambda m: m.turn_id):
                assert turn_id is not None
                messages = tuple(group)
                store.save_turn(session.session_id, turn_id, messages, expected_position=start)
                start += len(messages)
