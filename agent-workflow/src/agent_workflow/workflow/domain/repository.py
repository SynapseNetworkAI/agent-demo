"""看板和 Worker 共用 Git 输入边界。网络地址不能是任意命令、文件或带令牌的 URL。"""
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Repository:
    address: str
    slug: str  # gh 接口使用的 owner/name，不含协议和 .git。

    @classmethod
    def parse(cls, address: str) -> "Repository":
        match = re.fullmatch(
            r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
            r"([A-Za-z0-9][A-Za-z0-9-]{0,38})/([A-Za-z0-9_.-]{1,104})", address)
        if not match:
            raise ValueError("请使用完整 GitHub HTTPS 或 SSH 地址，不要附加凭据")
        owner, name = match.groups()
        name = name.removesuffix(".git")
        if not name or name.endswith(".") or ".." in name or len(name) > 100:
            raise ValueError("仓库名无效")
        return cls(address, f"{owner}/{name}".lower())


def branch(value: str) -> str:
    """仅接受分支短名。拒绝 Git 选项、路径穿越、通配符和多重 refspec。"""
    if (not re.fullmatch(r"[\w][\w./-]{0,199}", value) or ".." in value
            or value.startswith("refs/") or value == "HEAD"
            or any(not part or part.startswith(".") or part.endswith((".", ".lock"))
                   for part in value.split("/"))):
        raise ValueError("请输入有效的目标分支短名")
    return value
