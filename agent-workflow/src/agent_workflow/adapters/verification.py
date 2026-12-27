"""独立运行实际测试。按确定的提交检出，无网络、无模型令牌、无可写源码。"""
import json
import os
import signal
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from ..workflow.domain.entities import Candidate, CheckResult, VerificationReport, Verdict, WorkflowRun
from .workspace import WorkspaceManager, git

# 只由受信任的 Worker 选择命令。忽略仓库中的启动脚本和用户 site，逐个发现标准库测试。
_RUNNER = """
import json, os, sys, unittest
from pathlib import Path
root = Path.cwd()
if sys.argv[1]:
    sys.path.append(sys.argv[1])
sys.path[:0] = [str(root), str(root/'src')]
files = sorted(p for p in root.rglob('test*.py')
               if not any(x.startswith('.') or x == 'node_modules' for x in p.relative_to(root).parts))
count = new_count = 0
failures = []
for file in files:
    top = file.parent
    while top != root and (top / '__init__.py').exists():
        top = top.parent
    sys.path[:0] = [str(top), str(top/'src')]
    suite = unittest.TestLoader().discover(str(file.parent), pattern=file.name, top_level_dir=str(top))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    executed = result.testsRun - len(result.skipped)
    count += executed
    if str(file.relative_to(root)) in sys.argv[2:]:
        new_count += executed
    for case, reason in result.errors + result.failures:
        failures.append(case.id()[:140])
    if not result.wasSuccessful() and not failures:
        failures.append(str(file.relative_to(root)))
print(json.dumps(dict(count=count, added=new_count, failed=failures[:10])))
sys.exit(int(bool(failures)))
"""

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
    image: str

    def run(self, tree: Path, added: list[str]) -> tuple[int, str]:
        """macOS 使用系统沙箱，其他平台仅用无网络容器。启动失败不能降级为宿主直接执行。"""
        with tempfile.TemporaryDirectory() as scratch, tempfile.TemporaryFile() as output:
            scratch = str(Path(scratch).resolve())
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
                    os.killpg(process.pid, signal.SIGKILL)
                    if container:
                        subprocess.run(["docker", "rm", "-f", container], timeout=10, capture_output=True)
                    raise
            output.seek(max(0, output.tell() - 65536))
            return code, output.read().decode(errors="replace")


@dataclass(frozen=True)
class TestVerifier:
    workspaces: WorkspaceManager
    tests: IsolatedTests

    def verify(self, run: WorkflowRun, candidate: Candidate) -> VerificationReport:
        """报告保存在仓库外，避免产生一个未经验证的额外提交。"""
        report_id = str(uuid4())
        sha = candidate.candidate_sha
        cache = self.workspaces.cache(run)
        files = git(cache, "diff", "--diff-filter=A", "--name-only", "-z",
                    self.workspaces.base(run), sha).split("\0")
        added = [path for path in files if Path(path).match("test_*.py")]
        checks: list[CheckResult] = []
        verdict = Verdict.INCONCLUSIVE
        log = ""
        try:
            with self.workspaces.checkout(run, sha, "verify") as tree:
                code, log = self.tests.run(tree, added)
                summary = json.loads(log.splitlines()[-1])
                count, new, failed = summary["count"], summary["added"], summary["failed"]
                if (code == 0 and count > 0 and new > 0 and not failed):
                    checks.append(CheckResult(label=f"{count} 项测试通过，含 {new} 项新增测试", passed=True))
                    verdict = Verdict.PASS
                elif code == 1 and failed:
                    checks.extend(CheckResult(label=str(case)[:140], passed=False) for case in failed)
                    verdict = Verdict.FAIL
                else:
                    checks.append(CheckResult(label="未运行有效的新增测试，拒绝发布", passed=False))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
            checks.append(CheckResult(label="沙箱启动、测试执行或结果解析失败，请检查本机验收环境", passed=False))
        path = self.workspaces.root / "evidence" / str(run.run_id)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        with (path / f"{report_id}.json").open("x", encoding="utf-8") as out:
            json.dump({"sha": sha, "verdict": verdict, "checks": [c.label for c in checks],
                       "output": log}, out, ensure_ascii=False)
        return VerificationReport(report_id=report_id, run_id=run.run_id, candidate_sha=sha,
                                  verdict=verdict, checks=tuple(checks), evidence_ref=f"evidence:{report_id}",
                                  created_at=self.workspaces.clock())
