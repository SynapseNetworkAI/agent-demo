"""工作流加载数据库、执行器和计价配置，外部 SDK 模式无需加载自研模型或分词器。"""

import os
import tomllib
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from functools import cache
from pathlib import Path

from .db_time import db_time, unix_ms
from .metering import PriceRule, VersionedPriceCatalog
from .workflow.domain.errors import ConfigurationError
from .workflow.domain.repository import Repository


class Backend(StrEnum):
    LOCAL = "local"
    DEEPSEEK = "deepseek_harness"


class PermissionMode(StrEnum):
    """服务端允许的工作区权限。任务标题、模型回答和前端参数都不能指定权限。"""

    READ_ONLY = "read-only"              # 代码阅读、需求分析，默认使用。
    WORKSPACE_WRITE = "workspace-write"  # 允许在授权的独立工作区修改代码。


@dataclass(frozen=True, slots=True)
class ExecutorProfile:
    """健康检查属于执行配置。不同后端独立决定检查哪些依赖。"""

    name: str
    health_check_enabled: bool = field(default=True, kw_only=True)
    health_check_interval: int = field(default=60, kw_only=True)  # 进程内复用结果的秒数。

    def __post_init__(self) -> None:
        # bool 是 int 的子类，不能把 true 当成等待 1 秒，也不接受字符串 "false"。
        if type(self.health_check_enabled) is not bool:
            raise ConfigurationError(f"{self.name}.health_check_enabled 必须是布尔值")
        if type(self.health_check_interval) is not int or self.health_check_interval <= 0:
            raise ConfigurationError(f"{self.name}.health_check_interval 必须是正整数秒")


@dataclass(frozen=True, slots=True)
class LocalProfile(ExecutorProfile):
    """只在选中自研 SDK 时才解析其模型、工具和上下文配置。"""

    backend: Backend = Backend.LOCAL


@dataclass(frozen=True, slots=True)
class DeepSeekProfile(ExecutorProfile):
    """运行时数据与任务文件分开存放。只允许服务端配置，禁止从用户问题拼路径。"""

    model: str
    home_root: Path
    workspace_root: Path
    request_timeout_seconds: int
    backend: Backend = Backend.DEEPSEEK
    permission_mode: PermissionMode = PermissionMode.READ_ONLY


Profile = LocalProfile | DeepSeekProfile


@dataclass(frozen=True, slots=True)
class WorkflowSettings:
    source: Path
    data_root: Path  # 解析后的绝对路径。新增本地存储也从这里派生，避免依赖进程工作目录。
    database: Path  # CLI 的 --database 可以临时指定独立的练习库。
    default_profile: str  # 新建任务在写入时固定这个名字
    profiles: dict[str, Profile]
    repositories: tuple[str, ...] = ()  # 保留配置中的协议和大小写，供表单自动填入。
    verification_image: str = "python:3.12-slim"
    price_catalog: VersionedPriceCatalog = field(default_factory=VersionedPriceCatalog)

    @property
    def workspace_root(self) -> Path:
        return self.data_root / "workspace"

    @property
    def slugs(self) -> tuple[str, ...]:
        return tuple(Repository.parse(url).slug for url in self.repositories)

    def profile(self, name: str | None = None) -> Profile:
        """找不到旧配置时明确停止，不能换一个 SDK 重跑旧任务。"""
        key = self.default_profile if name is None else name
        if key not in self.profiles:
            raise ConfigurationError(f"未配置执行器 {key}")
        return self.profiles[key]


def load_settings(path: Path | None = None) -> WorkflowSettings:
    """工作流只读取自己的配置，独立部署时用 AGENT_WORKFLOW_CONFIG 指定文件。"""
    try:
        return _read_settings(path)
    except ConfigurationError:
        raise
    except (OSError, tomllib.TOMLDecodeError, UnicodeError) as exc:
        raise ConfigurationError(f"无法读取工作流 TOML 配置，{type(exc).__name__}") from exc
    except KeyError as exc:
        raise ConfigurationError(f"工作流配置缺少字段 {exc.args[0]}") from exc
    except (ValueError, TypeError) as exc:
        # 已知的配置约束都有明确提示。其他转换异常只暴露类型，避免原始配置值进入日志。
        raise ConfigurationError(f"工作流配置值或类型错误，{type(exc).__name__}") from exc


def _data_root(workflow: dict, root: Path) -> Path:
    """解析工作流唯一存储根目录。拒绝新旧路径混用，避免同时读写两套队列。"""
    if "database" in workflow or "workspace_root" in workflow:
        raise ConfigurationError("请将旧 database 和 workspace_root 迁移到统一的 workflow.data_root")
    directory = workflow.get("data_root")
    if not isinstance(directory, str) or not directory.strip():
        raise ConfigurationError("workflow.data_root 必须为非空目录")
    # 只在配置边界解析一次 ~ 和相对路径。读取配置不会建目录，更不会创建空数据库。
    try:
        data_root = (root / Path(directory).expanduser()).resolve()
    except RuntimeError as exc:
        raise ConfigurationError("无法解析 workflow.data_root，请检查用户主目录") from exc
    if root.is_relative_to(data_root) or (data_root.exists() and not data_root.is_dir()):
        raise ConfigurationError("请为 workflow.data_root 指定独立目录，不能包含项目自身")
    # 工作树对 Agent 可写，不能经符号链接与会话或任务库重叠。
    for child in ("workspace", "dsh", "workflow.sqlite3", "archive-origins"):
        if (data_root / child).is_symlink():
            raise ConfigurationError(f"workflow.data_root 下的 {child} 不能是符号链接")
    return data_root


def _price_catalog(section: dict) -> VersionedPriceCatalog:
    """价格只读 Workflow 配置。未配置规则时保留 Token，不套用测试单价。"""
    if not isinstance(section, dict) or not isinstance(section.get("prices", []), list):
        raise ConfigurationError("metering.prices 必须是 TOML 表数组")

    def timestamp(value: str) -> int:
        if not isinstance(value, str):
            raise ValueError("价目时间需要东八区整秒文本")
        result = unix_ms(value)
        if db_time(result) != value:
            raise ValueError("价目时间需要东八区整秒文本")
        return result

    # TOML 中不加引号的日期由 tomllib 解析成 date。拒绝字符串和 datetime，
    # 否则类型不一致会让假日悄悄落入工作日高峰价。
    holidays = section.get("off_peak_dates", [])
    if not isinstance(holidays, list) or any(type(day) is not date for day in holidays):
        raise ConfigurationError("metering.off_peak_dates 需要不带引号的 TOML 日期数组")
    rules = []
    for number, spec in enumerate(section.get("prices", []), start=1):
        try:
            rules.append(PriceRule(
                version=spec["version"], provider=spec["provider"], model=spec["model"],
                currency=spec["currency"], valid_from_ms=timestamp(spec["valid_from"]),
                valid_until_ms=timestamp(spec["valid_until"]) if "valid_until" in spec else None,
                input_per_million=Decimal(str(spec["input_per_million"])),
                cache_read_per_million=Decimal(str(spec["cache_read_per_million"])),
                cache_write_per_million=Decimal(str(spec["cache_write_per_million"])),
                output_per_million=Decimal(str(spec["output_per_million"])),
                peak_multiplier=Decimal(str(spec.get("peak_multiplier", 1))),
            ))
        except (OSError, OverflowError, ValueError, TypeError, KeyError, InvalidOperation) as exc:
            raise ConfigurationError(f"metering.prices 第 {number} 条的字段、时间或金额格式错误") from exc
    return VersionedPriceCatalog(rules=tuple(rules), off_peak_dates=frozenset(holidays))


def _read_settings(path: Path | None) -> WorkflowSettings:
    """解析单个文件，发现无效字段时在接触队列之前终止。"""
    default = Path(__file__).resolve().parents[2] / "config/application.toml"
    source = Path(path or os.environ.get("AGENT_WORKFLOW_CONFIG", default)).expanduser().resolve()
    # 默认布局为 <项目>/config/application.toml。自定义单文件配置也可与 data/ 同级。
    root = source.parents[1] if source.parent.name == "config" else source.parent
    with source.open("rb") as stream:
        data = tomllib.load(stream, parse_float=Decimal)
    workflow = data["workflow"]
    data_root = _data_root(workflow, root)
    urls = workflow.get("repositories", [])
    if not isinstance(urls, list) or any(not isinstance(url, str) for url in urls):
        raise ConfigurationError("workflow.repositories 应为 Git 地址数组")
    repositories = tuple(dict.fromkeys(Repository.parse(url).address for url in urls))
    image = workflow.get("verification_image", "python:3.12-slim")
    if not isinstance(image, str) or not image or image.startswith("-"):
        raise ConfigurationError("verification_image 必须为受信任的 Docker 镜像名")
    config = data["harness"]
    profiles: dict[str, Profile] = {}
    if not isinstance(config["profiles"], dict):
        raise ConfigurationError("harness.profiles 必须是配置表")
    for name, spec in config["profiles"].items():
        if not name.strip():
            raise ConfigurationError("执行配置名不能为空")
        if not isinstance(spec, dict):
            raise ConfigurationError(f"{name} 必须是执行器配置表")
        if "home_root" in spec:
            raise ConfigurationError(f"{name}.home_root 已改为从 workflow.data_root 派生，请删除旧字段")
        try:
            backend = Backend(spec["backend"])
        except ValueError as exc:
            raise ConfigurationError(f"{name}.backend 不支持该执行器类型") from exc
        health = {
            "health_check_enabled": spec.get("health_check_enabled", True),
            "health_check_interval": spec.get("health_check_interval", 60),
        }
        if backend is Backend.LOCAL:
            if "permission_mode" in spec:
                raise ConfigurationError(f"{name}.permission_mode 仅用于 DeepSeek Harness，不能约束自研工具")
            profiles[name] = LocalProfile(name, **health)
            continue
        timeout = spec["request_timeout_seconds"]
        if type(timeout) is not int or timeout <= 0 or not isinstance(spec["model"], str) or not spec["model"].strip():
            raise ConfigurationError(f"{name} 需要有效的模型名和正整数秒超时")
        # 兼容未指定权限的配置。拼错或越权的值在启动时拒绝，不能沿用 SDK 的默认写权限。
        try:
            mode = PermissionMode(spec.get("permission_mode", PermissionMode.READ_ONLY))
        except ValueError as exc:
            raise ConfigurationError(f"{name}.permission_mode 仅支持 read-only 或 workspace-write") from exc
        profiles[name] = DeepSeekProfile(
            name=name, model=spec["model"], home_root=data_root / "dsh",
            workspace_root=data_root / "workspace", request_timeout_seconds=timeout,
            permission_mode=mode, **health,
        )
    settings = WorkflowSettings(
        source=source, data_root=data_root, database=data_root / "workflow.sqlite3",
        default_profile=config["default_profile"], profiles=profiles,
        repositories=repositories, verification_image=image,
        price_catalog=_price_catalog(data.get("metering", {})),
    )
    settings.profile()
    return settings


@cache
def get_settings() -> WorkflowSettings:
    """一个进程复用同一份配置。切换默认值后重启 API 和 Worker。"""
    return load_settings()
