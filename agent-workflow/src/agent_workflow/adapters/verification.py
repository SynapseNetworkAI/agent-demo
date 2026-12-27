"""独立运行实际测试。按确定的提交检出，无网络、无模型令牌、无可写源码。"""
import json
import os
import re
import signal
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ..workflow.domain.entities import Candidate, CheckResult, VerificationReport, Verdict, WorkflowRun
from .workspace import WorkspaceError, WorkspaceManager, git

# 入口来自 Worker 安装包。候选只提供测试和业务源码，不能替换验收命令。
_RUNNER = Path(__file__).with_name("unittest_runner.py").read_text(encoding="utf-8")


def _name(value: object) -> str:
    """只放行短的 Python 名称，不把测试 stdout、绝对路径或任意异常文本送到浏览器。"""
    return value if isinstance(value, str) and re.fullmatch(r"[\w.]{1,160}", value) else "未知名称"


def loader_diagnosis(root: Path | None, report: VerificationReport) -> str:
    """原来的 _FailedTest 没有区分业务与环境。仅从本机同任务、同 SHA 的受控证据中提取包名。

    不让浏览器指定文件，不把日志、栈帧、路径或任意异常正文带出服务端。
    旧证据被清理或损坏时仍可查看数据库内的原检查项。
    """
    hint = "测试模块加载失败，未验证业务断言。请检查源码目录和依赖。"
    if (root is None or not re.fullmatch(r"[0-9a-f-]{36}", report.report_id)
            or report.evidence_ref != f"evidence:{report.report_id}"):
        return hint
    folder = root / "evidence" / str(report.run_id)
    file = folder / f"{report.report_id}.json"
    try:
        if file.is_symlink() or file.stat().st_size > 1_000_000:
            return hint
        record = json.loads(file.read_text(encoding="utf-8"))
        if record["sha"] == report.candidate_sha:
            match = re.search(r"^ModuleNotFoundError: No module named '([\w.]{1,100})'$", record["output"], re.M)
            if match:
                return f"ModuleNotFoundError · 缺少模块 {match[1]}。请检查源码目录和依赖。"
    except (OSError, ValueError, KeyError, TypeError):
        return hint
    return hint


def inconclusive(reason: str) -> tuple[Verdict, list[CheckResult]]:
    """缺少有效验收证据时保留诊断。调用方可以重验原提交，避免把环境故障当成代码缺陷。"""
    return Verdict.INCONCLUSIVE, [CheckResult(label=reason, passed=False)]


def interpret(code: int, log: str) -> tuple[Verdict, list[CheckResult]]:
    """只有退出码、运行数量、有效新增用例、逐项结果相符时才允许 PASS。

    unittest 的模块加载异常和断言失败都可能返回 1。加载失败时并没有完成验收，
    交给 VERIFY 的有限退避处理。明确的断言失败或用例中的程序错误才进入修复流程。
    """
    try:
        # 前面可能有测试打印的文本和堆栈。只解析固定入口最后输出的一行摘要，并与进程退出码交叉核对。
        summary = json.loads(log.splitlines()[-1])
        count, added = summary["count"], summary["added"]
        errors, failed = summary["errors"], summary["failed"]
        if (type(count) is not int or type(added) is not int or not 0 <= added <= count
                or not isinstance(failed, list) or not isinstance(errors, list)
                or code not in (0, 1) or bool(code) != bool(errors or failed)):
            raise ValueError
        checks = []
        for test, kind, missing in errors[:10]:
            message = f"{_name(test)} · {_name(kind)}"
            if missing:
                message += f" · 缺少模块 {_name(missing)}，请检查源码目录与依赖"
            checks.append(CheckResult(label=message, passed=False))
        for case, kind in failed[:10]:
            checks.append(CheckResult(label=f"{_name(case)} · {_name(kind)}", passed=False))
    except (TypeError, ValueError, KeyError, IndexError):
        return inconclusive("测试进程未返回有效报告，请检查沙箱和测试入口")
    # 同一轮可能同时有断言失败和模块加载错误。先排除验收环境问题，再决定是否让开发 Agent 修复。
    if errors:
        return Verdict.INCONCLUSIVE, checks
    if failed:
        return Verdict.FAIL, checks
    # 已有的回归用例全部通过，也无法证明本任务新增的验收用例确实运行过。
    if not added:
        return inconclusive("未运行有效的新增测试，拒绝发布")
    return Verdict.PASS, [CheckResult(label=f"{count} 项测试通过，含 {added} 项新增测试", passed=True)]


_MAC_PROFILE = """(version 1)
(deny default)
(import "dyld-support.sb")
(allow process-exec (literal (param "PYTHON")))
(allow sysctl-read file-map-executable)
(allow file-read-metadata)
(allow file-read* (subpath "/System") (subpath "/usr") (subpath "/Library/Apple")
    (subpath "/private/var/db/dyld") (subpath "/dev") (subpath (param "SOURCE"))
    (subpath (param "RUNTIME")) (subpath (param "PACKAGES")))
(allow file-read* file-write* (subpath (param "SCRATCH")))
"""


@dataclass(frozen=True)
class IsolatedTests:
    """在隔离环境中执行候选代码，返回退出码和日志，最终业务结论由 interpret 判断。"""

    image: str

    def run(self, tree: Path, added: list[str]) -> tuple[int, str]:
        """macOS 使用系统沙箱，其他平台仅用无网络容器。启动失败不能降级为宿主直接执行。"""
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryFile() as output:
            scratch = str(Path(scratch).resolve())
            # 只把运行测试所需的少数变量交给子进程，临时文件和用户目录指向本轮专用的可写目录。
            env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "TMPDIR": scratch,
                   "HOME": scratch, "PYTHONDONTWRITEBYTECODE": "1"}
            container = None
            if sys.platform == "darwin":
                python = str(Path(sys.executable).resolve())
                packages = str(Path(sysconfig.get_path("purelib")).resolve())
                params = {"PYTHON": python, "RUNTIME": str(Path(sys.base_prefix).resolve()),
                          "SOURCE": str(tree.resolve()), "SCRATCH": scratch, "PACKAGES": packages}
                cmd = ["/usr/bin/sandbox-exec"]
                for key, value in params.items():
                    cmd.extend(["-D", f"{key}={value}"])
                cmd += ["-p", _MAC_PROFILE, python, "-I", "-B", "-S", "-c", _RUNNER, packages, *added]
            else:
                container = "verify-" + uuid4().hex
                cmd = ["docker", "run", "--rm", "--name", container, "--network=none",
                       "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                       "--tmpfs=/tmp:size=128m", "--pids-limit=64", "--memory=1g", "--cpus=2",
                       "--mount", f"type=bind,src={tree},dst=/source,readonly", "-w", "/source",
                       "--entrypoint", "python", self.image, "-I", "-B", "-c", _RUNNER, "", *added]
            with subprocess.Popen(cmd, cwd=tree, env=env, stdout=output, stderr=subprocess.STDOUT,
                                  start_new_session=True) as process:
                try:
                    code = process.wait(timeout=180)
                except subprocess.TimeoutExpired:
                    # 终止整个测试进程组。Docker 客户端退出后容器仍可能运行，因此还要按本次生成的名称清理。
                    os.killpg(process.pid, signal.SIGKILL)
                    if container:
                        subprocess.run(["docker", "rm", "-f", container], timeout=10, capture_output=True)
                    raise
            # 只保留最后 64 KiB，限制证据文件中的日志体积，同时尽量保留末尾的验收摘要。
            output.seek(max(0, output.tell() - 65536))
            return code, output.read().decode(errors="replace")


@dataclass(frozen=True)
class TestVerifier:
    """把候选版本、独立测试结果和本次证据关联为一份可供工作流判断的验收报告。"""

    workspaces: WorkspaceManager
    tests: IsolatedTests

    def verify(self, run: WorkflowRun, candidate: Candidate) -> VerificationReport:
        """报告保存在仓库外，避免产生一个未经验证的额外提交。"""
        report_id = str(uuid4())
        sha = candidate.candidate_sha
        log = ""
        try:
            cache = self.workspaces.cache(run)
            # 基线固定在首次开发前。与它比较才能覆盖开发、补测试和修复的完整差异，
            # 若只比较最后一次修复的父提交，会漏掉前几步已经新增的测试。
            files = git(cache, "diff", "--diff-filter=A", "--name-only", "-z",
                        self.workspaces.base(run), sha).split("\0")
            added = [name for name in files if Path(name).match("test_*.py")]
            # 验收在干净目录中运行指定提交。开发目录里没有提交的文件不能帮助测试通过。
            with self.workspaces.checkout(run, sha, "verify") as tree:
                code, log = self.tests.run(tree, added)
            verdict, checks = interpret(code, log)
        except WorkspaceError as exc:
            # Git 包装层只返回脱敏说明。缓存丢失时绝不能改用最新分支来替代原 SHA。
            verdict, checks = inconclusive(f"无法检出验收候选，{exc}")
        except subprocess.TimeoutExpired:
            verdict, checks = inconclusive("验收超时，请检查测试耗时和沙箱资源")
        except (OSError, subprocess.SubprocessError) as exc:
            verdict, checks = inconclusive(f"验收环境启动失败，{type(exc).__name__}，请检查本机沙箱")
        # 每次验收都生成独立的报告编号。同一提交再次验收时也保留前一次的诊断，供任务详情追溯。
        path = self.workspaces.root / "evidence" / str(run.run_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (path / f"{report_id}.json").open("x", encoding="utf-8") as out:
            json.dump({"sha": sha, "verdict": verdict, "checks": [c.label for c in checks],
                       "output": log}, out, ensure_ascii=False)
        return VerificationReport(report_id=report_id, run_id=run.run_id, candidate_sha=sha,
                                  verdict=verdict, checks=tuple(checks), evidence_ref=f"evidence:{report_id}",
                                  created_at=self.workspaces.clock())
