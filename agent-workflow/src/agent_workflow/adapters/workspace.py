"""每仓库一个裸缓存。每次尝试单独检出工作树，模型看不到控制端的 Git 索引。"""
import fcntl
import logging
import os
import re
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from ..workflow.domain.entities import Candidate, StepPurpose, WorkflowRun, WorkflowStep
from ..workflow.domain.errors import ExecutionInterrupted
from ..workflow.domain.repository import Repository, branch

logger = logging.getLogger(__name__)


class WorkspaceError(ExecutionInterrupted):
    """命令可能包含网络信息，只向看板返回操作名和安全的故障描述。"""


def git(cache: Path, *args: str, tree: Path | None = None, timeout: int = 120) -> str:
    """执行受控 Git 命令，返回标准输出。进程异常和 Git 非零退出统一转换为工作区错误。"""
    # 禁止继承调用者的 GIT_DIR、索引或模型密钥。SSH 和 HTTPS 分别使用本机 Git 凭据。
    env = {k: os.environ[k] for k in ("PATH", "HOME", "SSH_AUTH_SOCK", "TMPDIR") if k in os.environ}
    # 缓存若被误删，Git 发现仓库时也不能退回上层的开发工程。
    env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", LC_ALL="C",
               GIT_CEILING_DIRECTORIES=str(cache.parent),
               GIT_AUTHOR_NAME="Agent Workflow", GIT_COMMITTER_NAME="Agent Workflow",
               GIT_AUTHOR_EMAIL="agent-workflow@users.noreply.github.com",
               GIT_COMMITTER_EMAIL="agent-workflow@users.noreply.github.com")
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false"]
    if tree:
        # 工作树共用裸库中的对象，每次检出的索引单独存放，避免并发暂存时混入其他任务的文件。
        env["GIT_INDEX_FILE"] = str(tree.parent / "index")
        command += ["--git-dir", str(cache), "--work-tree", str(tree)]
    try:
        result = subprocess.run([*command, *args], cwd=tree or cache, env=env, capture_output=True,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise WorkspaceError(f"Git {args[0]} 无法运行或超时") from exc
    if result.returncode:
        # stderr 可能包含 URL、用户名或本机路径。仅映射已知原因，不把原文写进看板。
        error = result.stderr.lower()
        if b"couldn't find remote ref" in error:
            reason = "远端分支不存在或已被删除"
        elif b"permission denied" in error or b"authentication failed" in error:
            reason = "认证失败或没有仓库访问权限"
        elif b"could not resolve" in error or b"failed to connect" in error:
            reason = "无法连接远端，请检查网络和代理"
        elif args[0] == "push":
            reason = "远端未确认写入，请检查推送权限和分支保护规则"
        else:
            reason = "请检查仓库地址、分支和 Git 凭据"
        raise WorkspaceError(f"Git {args[0]} 失败，{reason}（{result.returncode}）")
    return result.stdout.decode("utf-8", errors="replace").rstrip("\n")


def _remote_heads(cache: Path, remote: str, *names: str) -> dict[str, str]:
    """只查指定的远端分支。查询失败让异常向上传播，成功且没有匹配记录才表示缺失。"""
    refs = {"refs/heads/" + branch(name): name for name in names}
    output = git(cache, "ls-remote", "--heads", remote, *refs)
    heads = {}
    for line in output.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
            raise WorkspaceError("Git ls-remote 返回了无效的分支记录，停止写入")
        # ls-remote 的模式也能匹配路径后缀，必须再次比较完整引用名。
        if ref in refs:
            heads[refs[ref]] = sha
    return heads


def _create_branch(cache: Path, remote: str, name: str, sha: str) -> None:
    """仅在远端分支不存在时创建。并发创建或回执丢失时，由调用方核实远端的实际版本。"""
    ref = "refs/heads/" + branch(name)
    try:
        # 冒号后预期值为空，要求旧引用不存在。即使可快进，也不能移动别人的分支。
        git(cache, "push", "--no-follow-tags", "--force-with-lease=" + ref + ":", remote, sha + ":" + ref)
    except WorkspaceError as exc:
        # 推送失败不等于远端没有分支。若能读到同名分支，后续再获取真实基线或核对待发布的 SHA。
        if name not in _remote_heads(cache, remote, name):
            raise WorkspaceError(f"无法创建远端分支 {name}，{exc}") from exc


def _test_file(path: str) -> bool:
    """识别测试目录和常见测试文件名，供提交时划分开发与测试的改动范围。"""
    parts = path.lower().split("/")
    return (bool({"test", "tests", "__tests__"}.intersection(parts[:-1]))
            or parts[-1].startswith("test_") or parts[-1].endswith("_test.py")
            or ".test." in parts[-1] or ".spec." in parts[-1])


@dataclass(frozen=True)
class WorkspaceManager:
    """管理工单的 Git 基线、临时工作树与候选提交。只有交付流程会推送验收后的代码。"""

    root: Path
    repositories: tuple[str, ...]
    clock: Callable[[], int]

    def repository(self, run: WorkflowRun) -> Repository:
        """把工单的仓库地址转换为已获准访问的仓库，开发与发布采用同一套校验。"""
        try:
            # 任务来自前端，执行前还要核对完整地址、目标分支和本机允许访问的仓库清单。
            repo = Repository.parse(run.repository)
            branch(run.target_branch)
        except ValueError as exc:
            raise WorkspaceError("任务缺少有效的完整 Git 地址或目标分支") from exc
        if repo.slug not in self.repositories:
            raise WorkspaceError("仓库未登记，不能下载或交付")
        return repo

    def remote(self, run: WorkflowRun) -> str:
        """Git 使用校验后的完整地址，保留任务选择的 SSH 或 HTTPS 访问方式。"""
        return self.repository(run).address

    def cache(self, run: WorkflowRun) -> Path:
        """按仓库标识复用裸库，避免同一仓库因任务或访问方式不同而重复下载。"""
        return self.root / "repositories" / (self.repository(run).slug + ".git")

    @staticmethod
    def prefix(run: WorkflowRun) -> str:
        """同一裸仓库可服务多个任务，按会话编号隔离每个任务的基线和候选引用。"""
        return f"refs/workflow/{UUID(run.session_id)}"

    def base(self, run: WorkflowRun) -> str:
        """读取首次开发固定的提交，后续比较差异和发布前检查都使用这份基线。"""
        return git(self.cache(run), "rev-parse", "--verify", self.prefix(run) + "/base^{commit}")

    def _ensure_target(self, run: WorkflowRun, before_create: Callable[[], None] | None) -> None:
        """取得 PR 的目标分支。只允许复制主干提交，Agent 生成的代码经独立验收后另发任务分支。"""
        cache, remote, target = self.cache(run), self.remote(run), run.target_branch
        heads = _remote_heads(cache, remote, target, "master", "main")
        if target in heads:
            return

        # 目标已存在时直接使用。只有远端明确缺少目标时，才按 master、main 的顺序选择起点。
        source = next((name for name in ("master", "main") if name in heads), None)
        if source is None:
            raise WorkspaceError(f"目标分支 {target} 不存在，远端也没有 master 或 main，无法创建")

        # 位于仓库锁内，先取回主干对象。此时不能固定工单基线，推送仍可能失败或输给其他 Worker。
        git(cache, "fetch", "--no-tags", "--no-recurse-submodules", remote, "refs/heads/" + source)
        sha = git(cache, "rev-parse", "--verify", "FETCH_HEAD^{commit}")
        # 拉取对象可能很慢。允许调用方在写远端分支前再次核实执行权，校验失败则终止创建。
        if before_create is not None:
            before_create()
        logger.info("尝试创建目标分支 | run_id=%s，目标=%s，来源=%s，提交=%s",
                    run.run_id, target, source, sha)
        _create_branch(cache, remote, target, sha)

    def _pin(self, run: WorkflowRun, before_create: Callable[[], None] | None = None) -> str:
        """只在首次开发时 fetch，技术重试继续使用该任务已固定的基线。"""
        cache = self.cache(run)
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        # 文件锁保护裸库初始化和共享的 FETCH_HEAD。只锁定准备阶段，不让漫长的 Agent 执行阻塞其他任务。
        with (cache.parent / (cache.name + ".lock")).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not (cache / "HEAD").is_file():
                git(cache, "init", "--bare", ".")
            ref = self.prefix(run) + "/base"
            if not git(cache, "for-each-ref", "--format=%(objectname)", ref):
                self._ensure_target(run, before_create)
                # 两条路径都拉取真实目标。若别人抢先创建，采用对方的提交，不能假定它仍等于主干。
                git(cache, "fetch", "--no-tags", "--no-recurse-submodules",
                    self.remote(run), f"refs/heads/{run.target_branch}:{ref}")
            return self.base(run)

    def parent(self, run: WorkflowRun) -> str:
        """首次开发基于任务基线，补测试或修复则接着上一份候选提交工作。"""
        return run.candidate_sha or self.base(run)

    def ref(self, run: WorkflowRun, step: WorkflowStep) -> str:
        """同一步骤被重新领取后 epoch 会增加，每个代次都有自己的 Git 引用。"""
        if not re.fullmatch(r"execute-[1-9][0-9]*", step.step_id) or step.run_id != run.run_id:
            raise WorkspaceError("无效的执行步骤")
        return f"{self.prefix(run)}/{step.step_id}/epoch-{step.epoch}"

    @contextmanager
    def checkout(self, run: WorkflowRun, sha: str, name: str) -> Iterator[Path]:
        """显式工作树和独立索引具有 worktree 的检出效果，目录内没有指向缓存的 .git 文件。"""
        cache = self.cache(run)
        parent = self.root / "runs" / str(UUID(run.session_id))
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=name + "-", dir=parent) as tmp:
            path = Path(tmp) / "source"
            path.mkdir()
            # 先把指定提交写入专属索引，再从索引还原文件。这样无需切换裸库的 HEAD 或修改其他工作树。
            git(cache, "read-tree", sha, tree=path)
            git(cache, "checkout-index", "--all", tree=path)
            # 拒绝通过仓库符号链接把 Agent 的写入引向工作区之外。
            if any(p.is_symlink() for p in path.rglob("*")):
                raise WorkspaceError("暂不支持包含符号链接的仓库")
            yield path

    @contextmanager
    def prepare(self, run: WorkflowRun, step: WorkflowStep, *,
                before_create: Callable[[], None] | None = None) -> Iterator[Path]:
        """先检查步骤归属再准备代码。退出 with 时回收临时目录，已登记的 Git 引用仍保留。"""
        self.ref(run, step)
        sha = run.candidate_sha or self._pin(run, before_create)
        with self.checkout(run, sha, f"{step.step_id}-e{step.epoch}") as path:
            yield path

    def commit(self, run: WorkflowRun, step: WorkflowStep, tree: Path) -> None:
        """只写私有引用。旧租约无法覆盖新代次的提交，跨任务不共享工作树和暂存区。"""
        cache, parent = self.cache(run), self.parent(run)
        if tree.is_symlink() or any(p.is_symlink() or p.name.lower() == ".git" for p in tree.rglob("*")):
            raise WorkspaceError("工作区包含禁止的链接或嵌套仓库")
        git(cache, "add", "--all", "--", ".", tree=tree)
        changes = git(cache, "diff", "--cached", "--name-status", "--no-renames", "-z", parent, tree=tree)
        # 空改动没有新候选。find 查不到本代引用时，调用方可以区分模型回答成功与实际产出代码。
        if not changes:
            return
        # Git 的 -z 用空字节分隔状态和路径，文件名中的空格、换行不会改变配对。
        # 禁用重命名检测后，移动文件会分别检查原路径的删除和新路径的新增。
        entries = changes.rstrip("\0").split("\0")
        for status, path in zip(entries[::2], entries[1::2], strict=True):
            parts = path.lower().split("/")
            if (any(p in (".github", ".gitmodules", ".gitattributes", ".gitconfig", ".ssh") or
                    p.startswith(".env") or p.endswith((".pem", ".key")) for p in parts)
                    or status not in ("A", "M", "D")):
                raise WorkspaceError("候选涉及受保护文件或不允许的变更类型")
            # 测试 Agent 只能增加新用例，开发和修复也不能直接改测试，防止通过修改验收标准让任务通过。
            if step.purpose is StepPurpose.WRITE_TESTS:
                if status != "A" or not _test_file(path) or not parts[-1].endswith(".py") or not parts[-1].startswith("test_"):
                    raise WorkspaceError("测试 Agent 仅能新增 Python 测试用例，不能修改原有文件")
            elif _test_file(path):
                raise WorkspaceError("开发与修复不能改动测试文件")
        tree_id = git(cache, "write-tree", tree=tree)
        purpose = step.purpose or StepPurpose.DEVELOP
        sha = git(cache, "commit-tree", tree_id, "-p", parent, "-m",
                  f"AG-{run.run_id} {purpose.value} · {step.step_id}")
        # 最后一个空参数要求引用尚不存在。即使同一代次的提交逻辑被重复调用，也不能覆盖原产物。
        git(cache, "update-ref", self.ref(run, step), sha, "")

    def find(self, run: WorkflowRun, step: WorkflowStep) -> Candidate | None:
        """恢复只读取原代次的引用和父提交，不重新提交，也不相信回答中的版本号。"""
        cache, ref = self.cache(run), self.ref(run, step)
        sha = git(cache, "for-each-ref", "--format=%(objectname)", ref)
        if not sha:
            return None
        # 候选必须直接继承本次输入。仅凭引用名无法证明这份代码包含上一个步骤的结果。
        if git(cache, "show", "-s", "--format=%P", sha) != self.parent(run):
            raise WorkspaceError("候选的父提交与本次输入不一致")
        return Candidate(run_id=run.run_id, step_id=step.step_id, candidate_sha=sha,
                         source_branch=f"agent/{run.run_id}-{run.session_id[:8]}",
                         diff_ref=f"git:{self.base(run)}..{sha}", created_at=self.clock())

    def preflight(self, run: WorkflowRun) -> None:
        """目标分支若已前移，原验收结果不能直接证明新基线上的代码可交付。"""
        # 发布阶段只核对，不能把开发期间被删除的目标分支自动建回来。
        heads = _remote_heads(self.cache(run), self.remote(run), run.target_branch)
        if heads.get(run.target_branch) != self.base(run):
            raise WorkspaceError("目标分支基线已变化，请从最新代码重新开发和验收")

    def publish(self, run: WorkflowRun, candidate: Candidate) -> None:
        """推送的源永远是已验证 SHA。仅在远端分支不存在时创建，不能覆盖任何既有分支。"""
        self.preflight(run)
        cache, remote = self.cache(run), self.remote(run)
        name = candidate.source_branch
        current = _remote_heads(cache, remote, name).get(name)
        if current is None:
            _create_branch(cache, remote, name, candidate.candidate_sha)
            current = _remote_heads(cache, remote, name).get(name)
        # 重入时远端可能已有同一笔提交。确认源分支指向验收版本后，再检查推送期间目标分支是否变化。
        if current != candidate.candidate_sha:
            raise WorkspaceError("远端任务分支已存在不同版本，停止交付")
        self.preflight(run)
