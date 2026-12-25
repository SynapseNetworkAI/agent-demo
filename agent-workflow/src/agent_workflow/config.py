"""工作流只解析数据库和执行器配置，外部 SDK 模式无需加载自研模型或分词器。"""

import os
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path


class Backend(StrEnum):
    LOCAL = "local"
    DEEPSEEK = "deepseek_harness"


@dataclass(frozen=True, slots=True)
class LocalProfile:
    """只在选中自研 SDK 时才解析其模型、工具和上下文配置。"""

    name: str
    backend: Backend = Backend.LOCAL


@dataclass(frozen=True, slots=True)
class DeepSeekProfile:
    """运行时数据与任务文件分开存放。只允许服务端配置，禁止从用户问题拼路径。"""

    name: str
    model: str
    home_root: Path
    workspace_root: Path
    request_timeout_seconds: int
    backend: Backend = Backend.DEEPSEEK


Profile = LocalProfile | DeepSeekProfile


@dataclass(frozen=True, slots=True)
class WorkflowSettings:
    source: Path
    database: Path
    default_profile: str  # 新建任务在写入时固定这个名字
    profiles: dict[str, Profile]

    def profile(self, name: str | None = None) -> Profile:
        """找不到旧配置时明确停止，不能换一个 SDK 重跑旧任务。"""
        key = self.default_profile if name is None else name
        if key not in self.profiles:
            raise ValueError(f"未配置执行器 {key}")
        return self.profiles[key]


def load_settings(path: Path | None = None) -> WorkflowSettings:
    """工作流只读取自己的配置，独立部署时用 AGENT_WORKFLOW_CONFIG 指定文件。"""
    default = Path(__file__).resolve().parents[2] / "config/application.toml"
    source = Path(path or os.environ.get("AGENT_WORKFLOW_CONFIG", default)).expanduser().resolve()
    # 默认布局为 <项目>/config/application.toml。自定义单文件配置也可与 data/ 同级。
    root = source.parents[1] if source.parent.name == "config" else source.parent
    with source.open("rb") as stream:
        data = tomllib.load(stream)
    database = data["workflow"]["database"]
    if not isinstance(database, str) or not database.strip():
        raise ValueError("workflow.database 必须是非空路径")
    config = data["harness"]
    profiles: dict[str, Profile] = {}
    for name, spec in config["profiles"].items():
        if not name.strip():
            raise ValueError("执行配置名不能为空")
        backend = Backend(spec["backend"])
        if backend is Backend.LOCAL:
            profiles[name] = LocalProfile(name)
            continue
        timeout = spec["request_timeout_seconds"]
        if type(timeout) is not int or timeout <= 0 or not spec["model"].strip():
            raise ValueError(f"{name} 需要有效的模型名和正整数秒超时")
        home = (root / spec["home_root"]).resolve()
        work = (root / spec["workspace_root"]).resolve()
        if home.is_relative_to(work) or work.is_relative_to(home):
            raise ValueError("运行时数据与工作区目录不能重叠")
        profiles[name] = DeepSeekProfile(name, spec["model"], home, work, timeout)
    settings = WorkflowSettings(source, (root / Path(database).expanduser()).resolve(),
                                config["default_profile"], profiles)
    settings.profile()
    return settings


@cache
def get_settings() -> WorkflowSettings:
    """一个进程复用同一份配置。切换默认值后重启 API 和 Worker。"""
    return load_settings()
