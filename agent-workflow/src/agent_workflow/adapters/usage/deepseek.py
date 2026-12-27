"""DeepSeek Harness 计量入口。事件只在适配器内解析，不保存正文、工具参数或密钥。"""

from collections.abc import Mapping
from dataclasses import dataclass

from ...db_time import db_time
from ...metering import Granularity, ModelUsage, UsageBatch, UsageConflict


@dataclass(frozen=True, slots=True, kw_only=True)
class TimedEvent:
    """采集时保留调用时刻。不能用稍后重放整份历史的时间覆盖原时间。"""

    at_ms: int                     # SDK 事件顶层 time，Unix 毫秒。不是步骤的 started_at。
    payload: Mapping[str, object]  # SDK 的单个事件。只读取白名单字段。


@dataclass(frozen=True, slots=True, kw_only=True)
class DeepSeekTurn:
    """限定一次业务输入的事件范围。多模型或子会话需要逐条确认归属后再合并。"""

    session_id: str                # 真实 SDK 会话编号，不能拿 Workflow 的 session_id 代替。
    provider: str                  # 该组事件的计费路由。
    model: str                     # 已核实该组事件由同一模型产生。
    events: tuple[TimedEvent, ...]  # 调用方先按本次输入切分，禁止传入整个多轮会话。
    complete: bool                 # 是否核实该尝试事件范围完整。仅收到结束信号未必足够。


class DeepSeekUsageAdapter:
    """只解析根会话的一次业务输入，事件列表与通知回调不能叠加计量。"""

    def from_events(self, events: list[dict], *, session_id: str, model: str,
                    invocation_id: str, complete: bool) -> UsageBatch:
        """SDK 的时间来自事件顶层。缺失消息或时间时保留其他可信行，不能猜测调用时间。"""
        timed = []
        ended = False
        for event in events:
            # 结束事件只证明这一轮有终点。完整性还取决于调用方是否观察到中断、子会话或缺失的时间。
            if event.get("type") == "turn/end":
                ended = True
            if event.get("type") != "assistant/message":
                continue
            at = event.get("time")
            if type(at) is not int:
                complete = False
                continue
            timed.append(TimedEvent(at_ms=at, payload=event))
        source = DeepSeekTurn(session_id=session_id, provider="deepseek-official", model=model,
                              events=tuple(timed), complete=complete and ended)
        return self.extract(source, invocation_id=invocation_id)

    @staticmethod
    def _model_usage(source: DeepSeekTurn, timed: TimedEvent, key: str,
                     usage: Mapping[str, object]) -> ModelUsage:
        """普通输入已扣除缓存。仅缓存字段允许省略为零，显式 null 代表异常数据。"""
        def count(name: str, default: int | None = None) -> int:
            """仅在字段缺失时使用约定的默认值，返回可参与汇总的非负整数。"""
            # 显式传入 null 时 get 不回退到默认值。严格判断 int 也能拒绝 Python 中可当作 1 的 True。
            value = usage.get(name, default)
            if type(value) is not int or value < 0:
                raise ValueError(f"DeepSeek 用量字段 {name} 必须是非负整数")
            return value

        uncached = count("inputTokens")
        read = count("cacheReadTokens", 0)
        write = count("cacheWriteTokens", 0)
        output = count("outputTokens")
        if type(timed.at_ms) is not int:
            raise ValueError("事件时间必须是整数毫秒")
        item = ModelUsage(
            source_call_id=key, provider=source.provider, model=source.model,
            created_at=db_time(timed.at_ms), input_tokens=uncached, cache_read_tokens=read,
            cache_write_tokens=write, output_tokens=output,
            total_tokens=count("totalTokens", uncached + read + write + output),
        )
        # 供应商给出了 totalTokens 时以原值参与校验，分项不符就报错，避免自行加总掩盖异常。
        item.validate()
        return item

    def extract(self, source: DeepSeekTurn, *, invocation_id: str) -> UsageBatch:
        """逐次提取 assistant/message，返回 CALL 批次。此处不定价、不写数据库。

        对照 docs/deepseek-usage.md 和 tests/metering/usage_lab.py 的真实字段样本。
        一次输入对应一个 invocation_id，内部可以产生多个最终消息和更多工具调用。

        ① 遍历 source.events，事件字典在 timed.payload。只处理 assistant/message。
          data.message.id 标识一次响应，data.usage 与 message 同级。不要统计工具、
          流式增量或 turn/end。一个响应即使包含多个工具请求，也只记一条。
        ② 按 session_id:消息号登记。缺 usage 仍保留编号，后到的完整记录可以补齐。
          原始消息里的 source.provider、source.model 若存在，先核对本次计费归属。
          用 db_time(timed.at_ms) 生成 created_at，保留到秒，不能拿补录时刻代替。
        ③ inputTokens 已是未缓存输入。允许省略零值的缓存字段可补 0，缺少总量时
          由完整分项恢复。构造未计价的 ModelUsage 并调用 validate，矛盾时拒绝。
        ④ 相同编号、相同计量事实只保留一条，冲突抛 UsageConflict。按首次出现
          顺序返回有效记录。仅在范围已核实、编号齐全且至少有一个编号时给出
          expected_count，取去重后的编号总数。中断、缺编号或空流用 None。
        """
        if not source.session_id.strip():
            raise ValueError("缺少 SDK 会话编号")
        # 字典保留首次出现顺序。None 只在内存中表示见过消息但尚未拿到用量。
        seen: dict[str, ModelUsage | None] = {}
        complete = source.complete
        for timed in source.events:
            if timed.payload.get("type") != "assistant/message":
                continue
            data = timed.payload.get("data")
            message = data.get("message") if isinstance(data, Mapping) else None
            ident = message.get("id") if isinstance(message, Mapping) else None
            if not isinstance(ident, str) or not ident.strip():
                complete = False
                continue
            origin = message.get("source", {})
            if not isinstance(origin, Mapping) or (origin.get("provider", source.provider) != source.provider
                                                   or origin.get("model", source.model) != source.model):
                raise UsageConflict("响应的供应商或模型与本次输入不一致")
            # 一轮可能调用模型多次，同一响应也可能重复送达。用会话与消息编号去重，
            # 即使暂缺 usage 也先占位，后续收到完整回执时可补齐同一笔。
            key = f"{source.session_id}:{ident}"
            previous = seen.setdefault(key, None)
            usage = data.get("usage")
            if usage is None:
                continue
            if not isinstance(usage, Mapping):
                raise ValueError("DeepSeek usage 格式不正确")
            item = self._model_usage(source, timed, key, usage)
            if previous is not None and previous != item:
                raise UsageConflict("同一模型响应出现互相矛盾的用量")
            seen[key] = item
        # 已知有几笔和已经拿到几笔是两个数。缺用量的占位计入应有笔数，不产生零费用明细。
        # 范围无法核实时保留已有明细，将应有笔数设为未知。
        return UsageBatch(
            invocation_id=invocation_id, granularity=Granularity.CALL,
            expected_count=len(seen) if complete and seen else None,
            records=tuple(item for item in seen.values() if item is not None),
        )
