# 动手实验 · 用独立工作目录交接一张工单

[回到自动开发架构](automated-development.md) · [学习计划](next-steps.md)

目标是亲眼看到 D → T → F 三次本地提交，以及两个独立验收目录如何得到不同结果。需要 Git 2.28+ 和 Python 3.11+。复制下面整段到终端。所有仓库、文件和 Git 配置都在临时目录内，结束时自动清理。唯一一次推送指向临时目录里的本地裸仓库。脚本不访问网络、不调用大模型、不创建真实 PR，也不连接项目数据库。

为方便学习，脚本直接写入几行示例源码，代替两位 Agent 的文件编辑动作。提交、工作树、单元测试、失败、修复和分支头核对都实际执行。生产代码需要额外校验租约、权限、路径和制品归属。

```sh
python3 -I -B - <<'PY'
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


with TemporaryDirectory(prefix="workflow-lab-") as tmp:
    root = Path(tmp).resolve()
    # 不继承调用者的工作树、远端凭据、用户 Git 配置或提交钩子。
    env = {"PATH": os.environ["PATH"], "HOME": str(root),
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "Workflow Lab", "GIT_COMMITTER_NAME": "Workflow Lab",
           "GIT_AUTHOR_EMAIL": "lab@example.invalid", "GIT_COMMITTER_EMAIL": "lab@example.invalid"}

    def git(cwd, *args):
        # 分开读取标准输出和错误流，避免环境警告混入 rev-parse 返回的 SHA。
        result = subprocess.run(
            ["git", "-c", "core.hooksPath=" + os.devnull, *args], cwd=cwd, env=env,
            text=True, capture_output=True,
        )
        if result.returncode:
            raise RuntimeError(result.stderr)
        return result.stdout.strip()

    def commit(path, message, *files):
        git(path, "add", "--", *files)
        git(path, "commit", "-m", message)
        return git(path, "rev-parse", "HEAD")

    def checkout(name, sha, *, writable):
        path = root / name
        mode = ["-b", "work/42/" + name] if writable else ["--detach"]
        git(cache, "worktree", "add", *mode, str(path), sha)
        assert git(path, "rev-parse", "HEAD") == sha
        assert not git(path, "status", "--porcelain")
        return path

    def verify(name, sha):
        path = checkout(name, sha, writable=False)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-m", "unittest", "discover", "-s", "."],
            cwd=path, env=env, text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, timeout=15,
        )
        print(name, sha[:10], result.stdout, sep="\n")
        # 本实验明确知道有两个用例。正式运行器应读取结构化测试结果和必测清单。
        assert "Ran 2 tests" in result.stdout
        assert git(path, "rev-parse", "HEAD") == sha
        assert not git(path, "status", "--porcelain")
        return path, result

    # 1. 用临时裸库模拟远端，再创建 Worker 的本地对象缓存。
    seed, origin, cache = root / "seed", root / "origin.git", root / "cache.git"
    git(root, "init", "-b", "main", str(seed))
    (seed / "README.md").write_text("计算器\n", encoding="utf-8")
    B = commit(seed, "initial", "README.md")
    git(root, "clone", "--bare", "--no-local", str(seed), str(origin))
    git(root, "init", "--bare", str(cache))
    git(cache, "remote", "add", "origin", str(origin))
    git(cache, "fetch", "origin", "refs/heads/main:refs/remotes/origin/main")
    assert git(cache, "rev-parse", "refs/remotes/origin/main") == B

    # 2. 开发提交 D 故意遗漏业务约定的异常类型。
    dev = checkout("execute-1", B, writable=True)
    code = "def add(a, b): return a + b\ndef divide(a, b): return a / b\n"
    (dev / "calc.py").write_text(code, encoding="utf-8")
    D = commit(dev, "develop calculator", "calc.py")
    (dev / "local-only.txt").write_text("未提交", encoding="utf-8")

    # 3. 测试 Agent 只拿到 D，在另一个目录里增加测试并生成 T。
    tests = checkout("execute-2", D, writable=True)
    assert not (tests / "local-only.txt").exists()
    (tests / "test_calc.py").write_text(
        "import unittest, calc\n"
        "class TestCalc(unittest.TestCase):\n"
        "    def test_add(self): self.assertEqual(calc.add(2, 3), 5)\n"
        "    def test_zero(self): self.assertRaises(ValueError, calc.divide, 2, 0)\n",
        encoding="utf-8",
    )
    T = commit(tests, "test addition and division by zero", "test_calc.py")
    assert git(cache, "diff", "--name-only", D, T) == "test_calc.py"
    first, failed = verify("verify-1", T)
    assert failed.returncode == 1 and "ZeroDivisionError" in failed.stdout

    # 4. 修复从 T 开始，保留测试，再从 F 创建全新的验收目录。
    repair = checkout("execute-3", T, writable=True)
    fixed = code.replace(" return a / b", "\n    if b == 0: raise ValueError('zero')\n    return a / b")
    (repair / "calc.py").write_text(fixed, encoding="utf-8")
    F = commit(repair, "fix zero divisor", "calc.py")
    assert git(cache, "diff", "--name-only", T, F) == "calc.py"
    second, passed = verify("verify-2", F)
    assert passed.returncode == 0 and "OK" in passed.stdout
    assert git(first, "rev-parse", "HEAD") == T
    assert git(second, "rev-parse", "HEAD") == F

    # 5. 只在临时目录的本地裸库发布通过测试的 F。目标分支 main 保持不变。
    assert git(cache, "remote", "get-url", "--push", "origin") == str(origin)
    git(cache, "push", "origin", F + ":refs/heads/agent/42")
    assert git(origin, "rev-parse", "refs/heads/agent/42") == F
    assert git(origin, "rev-parse", "refs/heads/main") == B
    print("已核对 main=B、agent/42=F。未创建 PR。")
    print(git(origin, "log", "--oneline", "main..agent/42"))
PY
```

## 如何读结果

第一次有意出现 `ZeroDivisionError`。验收条件要求的是 `ValueError`，因此在 T 上运行的两条用例中有一条报错。第二次仍运行两条，结果为 `OK`。最后看到同一源分支上修复、测试、开发三条提交。整段脚本正常退出才代表实验完成。

可以在第 4 步把 `checkout("execute-3", T, ...)` 的 T 换为 D 做一次反例。测试文件会从修复提交中消失，差异校验会阻止发布。也可以在第 5 步前检查第一个验收目录的 HEAD，观察它仍然冻结在 T。

实验中 `--detach` 只固定检出的版本，文件系统依然可以写。不要把这个示例当成执行不可信仓库的沙箱。真实运行时需按[环境管理方案](automated-development.md)隔离进程、凭据、依赖、网络和证据。
