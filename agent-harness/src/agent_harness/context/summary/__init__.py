"""增量摘要策略与模型无关的统一摘要器。"""

from .compressor import ContextCompressor
from .strategy import SummaryStrategy

__all__ = ["ContextCompressor", "SummaryStrategy"]
