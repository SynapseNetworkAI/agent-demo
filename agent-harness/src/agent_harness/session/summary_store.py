"""增量摘要的检查点存储，对应 docs/context-compressor.md 的 A、B 两部分。

原始消息由 SessionStore 保存。摘要及其覆盖范围是可以从原文重新生成的派生数据。
"""

import hashlib
import json
import sqlite3
from dataclasses import asdict, dataclass

from ..contracts import History, Message


class SummaryConflict(RuntimeError):
    """摘要依据的历史或记录版本已改变，当前结果不能安全写入。

    调用方应重新核对会话和最新摘要。若工具已经执行，重试摘要保存时要避免
    重复执行原来的工具。原始会话追加冲突仍由会话存储层单独处理。
    """


# 对应 context_summaries 的四个内容字段。联合主键由调用方的 sid 和存储实例的 policy 提供。
@dataclass(frozen=True)
class Checkpoint:
    """一次成功摘要留下的不可变记录，位置、正文和校验信息属于同一版本。"""

    # 原始会话中第一条尚未被摘要覆盖的消息位置，按从零开始的下标计数。
    # 例如系统头在位置 0，摘要覆盖位置 1～6 时，stop 为 7。
    # 这个位置必须落在整轮边界上，不能落在工具请求与结果之间。
    stop: int

    # 对应 summary 列，保存已合并的摘要正文。请求中用于标明背景的提示文字不写入这个字段。
    text: str

    # 原始快照中 stop 之前所有消息的内容指纹，包含保留在请求中的系统头。
    # 即使消息数相同，也应能识别原文被替换的情况。
    digest: str

    # 同一会话、同一策略下的写入版本，用来防止迟到的旧结果覆盖新记录。
    version: int


def fingerprint(messages: History) -> str:
    """为一段有序的原始消息生成稳定的内容指纹。

    保存和恢复时要使用相同的字段、消息顺序与编码约定，确保跨进程可比较。
    指纹用于确认摘要的来源是否仍然一致，不能判断摘要是否准确，也不能代替加密。
    """
    # 1. JSON 默认无法直接序列化 Message。asdict 会保留所有字段，包括值为 None 的字段。
    #    列表推导式按原顺序转换消息，保留工具调用与工具结果的先后关系。
    records = [asdict(message) for message in messages]

    # 2. 固定 JSON 格式，确保保存和恢复时，同一段历史得到完全相同的字符串。
    payload = json.dumps(
        records,
        ensure_ascii=False,       # 直接保留中文和表情
        sort_keys=True,           # 只排序字典的键，消息顺序保持不变
        separators=(",", ":"),   # 去掉分隔符后的多余空格
    )

    # 3. 哈希函数接收字节。统一用 UTF-8 将 Python 字符串 str 转换成 bytes。
    data = payload.encode("utf-8")

    # 4. 计算整段原文的 SHA-256 指纹。无论原文多长，二进制摘要都是 32 字节。
    hasher = hashlib.sha256(data)

    # 5. 每个字节用两个十六进制字符表示，共 64 个字符，便于存入 SQLite 的 TEXT 列。
    return hasher.hexdigest()


def _next_checkpoint(old: Checkpoint | None, prefix: History, text: str) -> Checkpoint:
    """两种存储共用相同的覆盖范围、指纹和版本规则。"""
    start = old.stop if old else 0
    if len(prefix) <= start or not text.strip():
        raise ValueError("摘要为空或覆盖位置没有前进")
    if old and fingerprint(prefix[:start]) != old.digest:
        raise SummaryConflict("已摘要的原文发生变化")
    return Checkpoint(len(prefix), text.strip(), fingerprint(prefix),
                      old.version + 1 if old else 1)


class MemorySummaryStore:
    """仅在本次任务内复用检查点。每个实例对应一个策略，无需打开 SQLite。"""

    def __init__(self, policy: str) -> None:
        self.policy = policy
        self._records: dict[str, Checkpoint] = {}

    def load(self, sid: str) -> Checkpoint | None:
        return self._records.get(sid)

    def save(self, sid: str, old: Checkpoint | None,
             prefix: History, text: str) -> Checkpoint:
        if self.load(sid) != old:
            raise SummaryConflict("摘要已更新，请重新读取")
        new = _next_checkpoint(old, prefix, text)
        self._records[sid] = new
        return new


class SummaryStore:
    """SQLite 检查点按会话 ID 和摘要策略隔离，每组只保留一份生效记录。"""

    db: sqlite3.Connection  # 读写 context_summaries 的连接，由创建它的调用方负责关闭。
    policy: str  # 摘要策略标识，同一 session_id 可以按不同 policy 分别维护检查点。
    check_saved: bool  # 保存前是否核对消息已落库。仅控制存储行为，不写入摘要表。

    def __init__(self, db: sqlite3.Connection, policy: str, *,
                 check_saved: bool = True) -> None:
        """使用已初始化的数据库，连接生命周期由调用方管理。

        context_summaries 由 sql/schema.sql 离线创建。这里仅保存连接和参数。
        policy 标识摘要策略，模型或提示词格式有不兼容变化时可使用新版本。
        check_saved 控制是否核对原始消息已经落库，持久会话默认开启。
        """
        self.db = db
        self.policy = policy
        self.check_saved = check_saved

    def load(self, sid: str) -> Checkpoint | None:
        """读取 sid 在当前策略下的最新摘要，首次使用时返回 None。

        sid 对应 Session.session_id。同一个会话在不同策略下的记录互不影响。
        读取失败应报告异常，避免将数据库错误当成首次压缩。
        """
        row = self.db.execute("""
            SELECT stop, summary, digest, version FROM context_summaries
            WHERE session_id = ? AND policy = ?
        """, (sid, self.policy)).fetchone()
        return Checkpoint(*row) if row else None

    def save(self, sid: str, old: Checkpoint | None,
             prefix: History, text: str) -> Checkpoint:
        """保存成功生成的新摘要，返回提交后的检查点。

        old 是摘要请求发出前读到的版本。首次写入时为 None。
        prefix 是从原始会话开头到本次新边界之前的全部原文，包含系统头。
        它与摘要模型收到的增量材料不同，不能含合成摘要或尚未结束的当前轮。
        text 是经过调用方验证的完整摘要正文。

        保存需要保证覆盖位置前进、原文可核对、版本仍有效。并发覆盖或来源变化
        应报告 SummaryConflict。位置、正文、指纹和版本必须一起提交或一起回滚。
        等待摘要模型时不应持有数据库写锁。
        """
        start = old.stop if old else 0
        new = _next_checkpoint(old, prefix, text)

        # 先拿写锁再校验版本。两个请求同时生成摘要时，迟到者不能覆盖先提交的结果。
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if self.load(sid) != old:
                raise SummaryConflict("另一请求已更新摘要，请重新读取")
            if self.check_saved:
                self._check_saved_messages(sid, prefix, start)
            self.db.execute("""
                INSERT INTO context_summaries (session_id, policy, stop, summary, digest, version)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, policy) DO UPDATE SET
                    stop = excluded.stop, summary = excluded.summary,
                    digest = excluded.digest, version = excluded.version
            """, (sid, self.policy, new.stop, new.text, new.digest, new.version))
        return new

    def _check_saved_messages(self, sid: str, prefix: History, start: int) -> None:
        """会话按轮追加。旧范围已核验指纹，持锁期间只读取本次新增覆盖的原文。"""
        rows = self.db.execute("""
            SELECT position, role, text, call_id, tool_name, raw_message, turn_id
            FROM messages WHERE session_id = ? AND position >= ? AND position < ? ORDER BY position
        """, (sid, start, len(prefix)))
        for position in range(start, len(prefix)):
            row = rows.fetchone()
            if row is None or row[0] != position or Message(*row[1:]) != prefix[position]:
                raise SummaryConflict("摘要对应的原文未保存或与会话快照不一致")
