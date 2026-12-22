from typing import Protocol

from agent_core.context.token_meter import TokenMeter
from agent_core.contracts import Message


class SlidingWindow:
    """为可压缩的历史选取近期原文，固定指令由上下文管理器单独保留。"""

    def __init__(self, meter: TokenMeter):
        # 保存 Token 计量器
        self.meter = meter

    def split(self, history: tuple[Message, ...], *,
              retain_tokens: int) -> tuple[tuple[Message, ...], tuple[Message, ...]]:
        """按完整的 turn_id 将历史分为早期消息和预算内的近期消息。

        参数
            history   按时间从早到晚排列的已完成问答，每轮有独立的 turn_id。
                      系统指令和正在执行的当前轮由 ContextManager 单独保留。
            retain_tokens   留给这些历史问答的 Token 预算，通过关键字传入。

        返回 (older, recent)
            older    本次移出窗口的早期消息，仍保留在原始会话中。
            recent   预算内尽量多的连续近期问答，必须包含最新一轮才能非空。

        验收条件
            1. 两组都保持原顺序，older + recent 等于原始 history。
            2. 同一 turn_id 的消息不能拆分，工具请求和对应结果必须一起保留或移出。
            3. 对整组 recent 计量，恰好等于预算时也允许保留。
            4. 全部放得下时 older 为空。最新整轮都放不下时 recent 为空，
               即使更早的某一轮比较短，也不能跳过最新一轮单独保留它。
            5. 输入为空时返回两个空元组。切分过程不修改原始会话。
        """
        older: tuple[Message, ...] = ()
        recent: tuple[Message, ...] = history
        turn_id = None
        turn_starts: list[int] = [];turn_ends: list[int] = []

        turn_index: int = 0
        for start in reversed(range(len(history))):
            message = history[start]
            if turn_id is None:
                turn_ends.append(start)
                turn_starts.append(start)
                turn_id=message.turn_id
                turn_index += 1
                continue
            if message.turn_id == turn_id:
                turn_starts[turn_index-1] = start
            else:
                turn_id=message.turn_id
                turn_ends.append(start)
                turn_starts.append(start)
                turn_index += 1
        # 倒序计算token
        for i, turn_start in enumerate(turn_starts):
            # 获取当前轮的结束索引
            turn_end = turn_ends[i]
            # 获取当前轮的所有消息
            turn_messages = history[turn_start:turn_end + 1]
            # 计算当前轮的 Token 数量
            # 计算从当前轮到最新轮的完整候选窗口
            turn_tokens = self.meter.count(history[turn_start:])
            if turn_tokens > retain_tokens:
                # 当前轮加入后超过预算，整轮移出
                older = history[:turn_ends[i] + 1]
                # 保留当前轮之后的所有消息
                recent = history[turn_ends[i] + 1:]
                return older, recent
        return older, recent

if __name__ == "__main__":
    from agent_core.context.token_meter import create_token_meter

    meter = create_token_meter()
    window = SlidingWindow(meter)

    # 三轮模拟历史。第二轮包含一次工具调用，使用原始助手消息供真实分词器计量。
    t1 = (
        Message("user", "我叫小林", turn_id="t1"),
        Message("assistant", "记住了。", turn_id="t1"),
    )
    raw = ('{"role":"assistant","tool_calls":[{"id":"c1","type":"function",'
           '"function":{"name":"disk","arguments":"{}"}}]}')
    t2 = (
        Message("user", "查磁盘", turn_id="t2"),
        Message("assistant", "{}", "c1", "disk", raw, turn_id="t2"),
        Message("tool", "10 GB", "c1", "disk", turn_id="t2"),
        Message("assistant", "磁盘还剩 10 GB。", turn_id="t2"),
    )
    t3 = (
        Message("user", "谢谢", turn_id="t3"),
        Message("assistant", "不客气。", turn_id="t3"),
    )
    history = t1 + t2 + t3

    # 用真实计量结果确定临界值，换分词器后也能测试“刚好够”和“少 1 个 Token”。
    last_two = meter.count(t2 + t3)
    # 每组依次填写场景、输入、预算、预期移出、预期保留。
    cases = (
        ("全部保留", history, meter.count(history), (), history),
        ("刚好保留后两轮", history, last_two, t1, t2 + t3),
        ("少 1 个 Token，整轮移出工具消息", history, last_two - 1, t1 + t2, t3),
        ("最新轮放不下，不能跳过它", t1 + t2, meter.count(t2) - 1, t1 + t2, ()),
        ("零预算", history, 0, history, ()),
        ("空历史", (), 100, (), ()),
    )

    print(f"测试数据共 {len(history)} 条消息，使用 {type(meter).__name__}")
    for name, _, budget, _, expected in cases:
        print(f"{name} | 预算 {budget} | 预期保留 {len(expected)} 条")

    for name, messages, budget, expected_old, expected_recent in cases:
        try:
            older, recent = window.split(messages, retain_tokens=budget)
        except NotImplementedError as exc:
            print(f"\n{exc}，目前只展示预期结果，尚未完成测试。")
            break
        assert older == expected_old, f"{name}：移出的消息与预期不符"
        assert recent == expected_recent, f"{name}：保留的消息与预期不符"
        assert older + recent == messages, f"{name}：消息丢失、重复或顺序变化"
        assert meter.count(recent) <= budget, f"{name}：保留消息超出预算"
        print(f"通过 {name}，实际保留 {[m.turn_id for m in recent]}")
    else:
        print(f"全部 {len(cases)} 个场景通过")
