"""增量摘要的离线练习骨架，对应 docs/context-compressor.md 第 6 节。

按 E 部分手写测试替身和检查函数。练习时使用临时 SQLite 文件和模拟客户端，
避免读写实际会话或向模型服务发送数据。这里没有自动运行入口。
"""

from pathlib import Path

from agent_harness.contracts import History, Message


class DemoMeter:
    """遵守 TokenMeter 协议的练习计量器，用固定成本复现教程中的边界条件。"""

    def count(self, messages: History) -> int:
        """给每条消息固定的练习成本，方便手算窗口大小和检查预算相等的情况。"""
        raise NotImplementedError("练习 E：计量模拟消息")

    def count_payload(self, payload: object) -> int:
        """估算包含压缩指令和输入材料的模拟请求，用于测试辅助请求的输入限制。"""
        raise NotImplementedError("练习 E：计量模拟请求")

    def text_tokens(self, text: str) -> int:
        """为单段文本提供可重复的测试数值，不需要下载词表。"""
        raise NotImplementedError("练习 E：计量模拟文本")


class RecordingCompressor:
    """记录每次摘要请求的实际材料，便于检查是否重复传入了已压缩的原文。"""

    # 外层列表按调用顺序排列，每个元素是当次收到的消息元组。
    calls: list[History]

    def __init__(self) -> None:
        """每个测试实例拥有独立的调用记录，避免多个用例互相影响。"""
        raise NotImplementedError("练习 E：初始化调用记录")

    def summarize(self, older: History, *, max_tokens: int) -> Message:
        """模拟生成可识别版本的摘要，方便区分复用旧摘要和真正的新调用。"""
        raise NotImplementedError("练习 E：记录摘要输入并模拟返回值")


def tool_pair(tid: str) -> History:
    """为指定轮次准备一对助手工具请求和工具结果。

    二者需要共享 turn_id 和 call_id。助手请求还应带上可供适配器回传的原始消息。
    本练习使用固定结果，不查询真实设备。
    """
    raise NotImplementedError("练习 E：准备配对的工具消息")


def check_lab(path: Path) -> None:
    """使用临时数据库验证检查点、增量合并和失败恢复。

    重点观察首次压缩、重复构建、重开连接和工具回传时的摘要调用次数。
    对照教程中的位置 7 和 13 检查新增材料，确认当前轮没有被提前写入摘要。
    还要覆盖不同会话和策略的隔离、超时、并发冲突以及当前轮自身超限。
    """
    raise NotImplementedError("练习 E：验证摘要管理器和 SQLite 存储")


def check_adapter() -> None:
    """用模拟模型检查统一摘要器的请求字段和预算，全程无需 API 密钥。

    检查 generate_text 收到的历史材料和输出预算，确保超出输入预算时不发请求。
    """
    raise NotImplementedError("练习 E：验证统一摘要器")
