from pathlib import Path

from tokenizers import Tokenizer

from agent_core.config import get_settings
from agent_core.context.token_meter.token_meter import ChatTokenMeter


class DeepSeekTokenMeter(ChatTokenMeter):

    def __init__(self, tokenizer_path: Path | None = None) -> None:
        # 初始化分词器
        # 外部没有传入路径时，读取缓存中的配置
        if tokenizer_path is None:
            tokenizer_path = get_settings().model.tokenizer_path

        # 检查配置
        if tokenizer_path is None:
            raise ValueError("请配置 model.deepseek.tokenizer_path")

        # 检查分词器文件是否存在
        if not tokenizer_path.is_file():
            raise FileNotFoundError(
                f"找不到分词器文件 {tokenizer_path}"
            )

        # 直接加载本地 tokenizer.json 文件
        self.tokenizer = Tokenizer.from_file(str(tokenizer_path))

    def text_tokens(self, text: str) -> int:
        """计算一段文本经过分词后的 Token 数量。"""

        if not text:
            return 0
        # 将文本转换为 Token ID 序列
        encoding = self.tokenizer.encode(text, add_special_tokens=False)
        # 每个 Token ID 对应一个 Token
        return len(encoding.ids)


if __name__ == '__main__':
    meter = DeepSeekTokenMeter(None)

    print(meter.text_tokens("磁盘还剩多少"))
    print(meter.text_tokens("北京温度是多少"))
    print(meter.text_tokens("我的电脑磁盘剩余空间是多少？"))
