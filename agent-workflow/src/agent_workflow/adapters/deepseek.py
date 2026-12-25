"""DeepSeek Harness 适配器。官方 SDK 自己运行 Agent Loop，不再调用自研 engine.run。"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from deepseek_harness import DeepSeekHarness, RunResult
from deepseek_harness.errors import HarnessError

from ..config import DeepSeekProfile
from ..workflow.entities import WorkflowRun, WorkflowStep
from ..workflow.executor import CandidateReader
from ..workflow.runner import AgentResult, ExecutionInterrupted
from ..workflow.turn_store import ExecutionJournal


class HarnessFailure(ExecutionInterrupted):
    """收到非成功结果。不要把 SDK 的失败诊断当作模型回答或直接回显给看板。"""


def _task_dir(root: Path, session_id: str) -> Path:
    """只使用入队时生成的 UUID。任务标题、仓库名称和模型输出不能决定本机路径。"""
    folder = root / str(UUID(session_id))
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink() or folder.resolve().parent != root.resolve():
        raise ValueError("工作目录必须直接位于受控根目录下")
    return folder


def _external_turn(result: RunResult) -> int | None:
    """官方运行时的 turn 编号只在该会话内有意义。没有时保留空值，绝不猜编号。"""
    for event in reversed(result.events):
        if event.get("type") == "turn/end":
            data = event.get("data")
            value = data.get("turn") if isinstance(data, dict) else None
            return value if type(value) is int else None
    return None


@dataclass(frozen=True, kw_only=True)
class DeepSeekHarnessExecutor:
    """实现 AgentExecutor。每次关闭子进程，跨进程靠持久目录和外部会话 ID 恢复。"""

    profile: DeepSeekProfile
    journal: ExecutionJournal
    now_ms: Callable[[], int]
    candidates: CandidateReader | None = None

    def execute(self, run: WorkflowRun, step: WorkflowStep, *, prompt: str) -> AgentResult:
        """一次已领取的 EXECUTE 只提交一条任务输入。只读权限命令是应用固定的控制消息。"""
        if run.harness_profile != self.profile.name or step.run_id != run.run_id:
            raise ValueError("任务与执行配置或步骤不匹配")
        if not prompt.strip() or prompt.lstrip().startswith("/"):
            raise ValueError("任务输入必须是普通文本，不能直接执行 Harness 命令")
        try:
            return self._run(run, step, prompt)
        except (HarnessError, TimeoutError, OSError) as exc:
            # 官方异常可能携带原始响应或本机路径。上层只得到可展示的通用说明。
            raise HarnessFailure("DeepSeek 运行中断，请核对会话和执行记录") from exc

    def _run(self, run: WorkflowRun, step: WorkflowStep, prompt: str) -> AgentResult:
        home = _task_dir(self.profile.home_root, run.session_id)
        workspace = _task_dir(self.profile.workspace_root, run.session_id)
        # 密钥由官方 SDK 从进程环境读取。工作区默认为新建的只读目录，不自动复制宿主仓库。
        with DeepSeekHarness(
            dsh_home=str(home), cwd=str(workspace), model=self.profile.model,
            request_timeout_seconds=self.profile.request_timeout_seconds,
        ) as sdk:
            if run.external_session_id is None:
                session = sdk.start_session()
            else:
                # 恢复失败必须报错。偷偷创建另一个会话会丢失上一轮的真实执行历史。
                session = sdk.resume_session(run.external_session_id, {"permission_mode": "read-only"})

            # 写入意图后再发任何输入。期间断电、超时或返回结果不明，都留下 STARTED 供核查。
            invocation = self.journal.begin(run, step, session.id, prompt, self.now_ms)
            # 日志练习 3。权限命令与业务输入属于同一次登记。区分权限被明确拒绝、
            # 任务发送前的暂时失败、发送后没有可靠回执三种情况。保留 invocation，
            # 只传递脱敏分类。失租或 begin 冲突不能标记成这次 SDK 执行失败。
            if run.external_session_id is None:
                permission = session.run("/permission read-only")
                if permission.finish_reason != "completed" or permission.session_id != session.id:
                    raise HarnessFailure("未能启用只读权限")
                self.journal.check_before_input(run, step, self.now_ms)
            result = session.run(prompt)
            # 聊天补全的 stop 与 Harness 的 completed 属于不同层次。
            if (result.session_id != session.id or result.finish_reason != "completed"
                    or not result.final_response.strip()):
                raise HarnessFailure("运行未正常结束或缺少最终回答，请核查本轮记录")
            # 只读权限命令不建立任务绑定。只有业务输入成功才确认本轮和 SDK 会话。
            turn_id = self.journal.complete(
                run, step, invocation, session_id=result.session_id, answer=result.final_response,
                external_turn=_external_turn(result), clock=self.now_ms,
            )

        # 文本不能证明已经修改代码。未接入受控 Git 读取器时只返回对话，候选始终为空。
        candidate = self.candidates.find(run, step) if self.candidates is not None else None
        return AgentResult(turn_id=turn_id, answer=result.final_response, candidate=candidate)
