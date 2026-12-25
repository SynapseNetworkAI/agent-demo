"""滑动窗口策略，同时为摘要练习提供按完整问答切分的 split 方法。"""

from itertools import groupby

from agent_harness.context.token_meter import TokenMeter
from agent_harness.contracts import History, Message
from agent_harness.session import Session
from agent_harness.session.store import validate_turn


def boundaries(history: History) -> tuple[int, int]:
    """在调用模型前校验会话，返回原始快照中两个从 0 开始的下标。

    first 是第一条非系统消息的位置，current_start 是本轮用户提问的位置。
    用它们把历史分成三段，切片右端的消息留给下一段。

    - history[:first] 是可选的系统指令，例如「用中文回答，容量用 GB 表示」。
      它们对多轮对话都有效，裁剪旧问答时要保留原文和 system 角色。
    - history[first:current_start] 是已完成的问答，可按整轮裁剪或摘要。
    - history[current_start:] 是当前提问及本轮已有的工具请求和结果，须一起保留。

    例如 (系统指令, 旧问题, 旧回答, 新问题) 返回 (1, 3)。没有系统指令时
    first 为 0。两条边界可以重合，表示当前提问之前没有已完成的问答。
    """
    # 只跳过开头连续的 system 消息。它们可以没有 turn_id，不参与问答分组。
    first = 0
    while first < len(history) and history[first].role == "system":
        first += 1
    if first == len(history):
        raise ValueError("缺少当前用户提问")

    # groupby 只合并相邻的同一轮消息。用 seen 识别隔了一轮又出现的旧 ID，
    # 避免把同一轮的工具请求和结果分到两个不同的区间。
    seen: set[str] = set()
    # 从 first 开始累计消息数，确保 start 始终是原始 history 中的下标。
    start = first
    for tid, items in groupby(history[first:], key=lambda message: message.turn_id):
        turn = tuple(items)
        if not tid or tid in seen:
            raise ValueError("轮次缺少 ID 或同一轮的消息不连续")
        seen.add(tid)
        if start + len(turn) == len(history):
            # 最后一组是当前轮。它可能以工具结果结尾，所以不能用最后一条消息
            # 的下标代替 start。临时补一个最终回答来复用 validate_turn 的配对检查，
            # 元组拼接只产生校验用的副本，不会把占位回答写入会话或发送给模型。
            validate_turn(tid, turn + (Message("assistant", "", turn_id=tid),))
            return first, start
        # 更早的轮次必须已有真实的最终回答，才能安全地作为完整历史处理。
        validate_turn(tid, turn)
        start += len(turn)
    raise ValueError("缺少当前用户提问")


class SlidingWindow:
    """优先保留最近的完整问答，裁剪只影响本次发给模型的消息。"""

    def __init__(self, meter: TokenMeter, *, threshold_tokens: int | None = None,
                 retain_tokens: int | None = None, tool_tokens: int = 0) -> None:
        # 单独练习 split() 只需要计量器。作为完整策略时，初始化阶段还会传入预算。
        self.meter = meter
        self.threshold_tokens = threshold_tokens
        self.retain_tokens = retain_tokens
        self.tool_tokens = tool_tokens

    def build(self, session: Session, *, memories: tuple[str, ...] = ()) -> History:
        """达到阈值后按保留目标裁剪，系统前缀和当前整轮始终保留。"""
        if self.threshold_tokens is None or self.retain_tokens is None:
            raise ValueError("使用 build 前请在初始化时设置 threshold_tokens 和 retain_tokens")
        history = session.snapshot()
        # 工具定义固定，工具请求和结果属于消息。两部分相加后与输入阈值比较。
        total = self.meter.count(history) + self.tool_tokens
        if total < self.threshold_tokens:
            return history

        first, start = boundaries(history)
        system, current = history[:first], history[start:]
        required = self.meter.count(system + current) + self.tool_tokens
        if required > self.threshold_tokens:
            raise ValueError("工具定义、系统消息和当前轮已超过输入阈值，无法通过裁剪历史解决")

        # 固定的保留目标可能放不下，本轮能留给旧问答的空间取决于当前轮大小。
        keep = min(self.retain_tokens, self.threshold_tokens - required)
        _, recent = self.split(history[first:start], retain_tokens=keep)
        result = system + recent + current
        # 分段计量可能与整体分词有偏差，必要时再移出最早的一整轮。
        while recent and self.meter.count(result) + self.tool_tokens > self.threshold_tokens:
            oldest = recent[0].turn_id
            recent = tuple(m for m in recent if m.turn_id != oldest)
            result = system + recent + current
        return result

    def split(self, history: History, *, retain_tokens: int) -> tuple[History, History]:
        """按完整的 turn_id 将历史分为早期消息和预算内的近期消息。

        参数
            history   按时间从早到晚排列的消息，每轮有独立的 turn_id。
                      摘要策略复用此方法时，只传入尚未摘要的已完成问答。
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
        turn_starts: list[int] = []
        turn_ends: list[int] = []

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
        # 起点已经按从新到旧排列。每次重算完整候选窗口，避免逐轮相加产生误差。
        for i, turn_start in enumerate(turn_starts):
            turn_tokens = self.meter.count(history[turn_start:])
            if turn_tokens > retain_tokens:
                # 当前轮加入后超过预算，整轮移出
                older = history[:turn_ends[i] + 1]
                # 保留当前轮之后的所有消息
                recent = history[turn_ends[i] + 1:]
                return older, recent
        return older, recent


if __name__ == "__main__":
    from agent_harness.context.token_meter import create_token_meter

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
