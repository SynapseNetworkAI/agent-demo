"""受信任的验收入口。由 IsolatedTests 将本文件作为 -c 参数送入沙箱。

此处只用标准库，不能 import Worker 或启动仓库的脚本。工作目录始终是被验收的
候选根目录。sys.argv[1] 是可信依赖目录（容器中为空），其余参数是新增测试路径。
"""
import json
import re
import sys
import unittest
from collections import defaultdict
from pathlib import Path

# 只有加载成功且明确暴露计算或编程错误的用例才进入修复流程。文件、权限、
# 依赖等异常，以及无法识别的异常仍然缺乏定位证据，不能消耗开发修复次数。
PROGRAM_ERRORS = {"ZeroDivisionError", "OverflowError", "TypeError", "ValueError",
                  "KeyError", "IndexError", "AttributeError", "NameError", "NotImplementedError"}


def project_for(file: Path, root: Path) -> Path:
    """从测试文件向上找最近的 Python 子项目，绝不查找仓库外的 pyproject.toml。"""
    project = file.parent
    while project != root and not (project / "pyproject.toml").is_file():
        project = project.parent
    return project


def discover(file: Path, root: Path, project: Path, search: list[str]) -> unittest.TestSuite:
    """针对当前文件重建模块搜索路径，优先加载候选子项目中的业务包。"""
    # unittest 的 top 决定测试模块名，project 决定业务包的导入目录。tests 没有
    # __init__.py 时 top 只是 tests 本身，不能用它推导 agent-core/src。
    top = file.parent
    while top != root and (top / "__init__.py").is_file():
        top = top.parent
    sys.path[:] = [str(project / "src"), str(project), str(top), str(top / "src"), *search]
    return unittest.TestLoader().discover(str(file.parent), pattern=file.name, top_level_dir=str(top))


def run() -> int:
    """逐个子项目运行回归测试，单独统计本次新增文件里实际执行的用例数。"""
    root = Path.cwd()
    added = set(sys.argv[2:])
    groups = defaultdict(list)
    # 按相邻的 pyproject.toml 分组，兼容同一仓库下各自拥有 src 和 tests 的多个项目。
    for file in sorted(root.rglob("test*.py")):
        if file.is_file() and not any(p.startswith(".") or p == "node_modules"
                                      for p in file.relative_to(root).parts):
            groups[project_for(file, root)].append(file)

    search = [str(root), str(root / "src"), *sys.path]
    if sys.argv[1]:
        search.append(sys.argv[1])
    count = new_count = 0
    failed, errors = [], []
    for project, files in groups.items():
        # 同仓库的两个子项目都可能定义 tests.test_add。切换前清除先前从候选
        # 导入的模块，避免 Python 直接命中缓存，导致重复执行第一个项目的用例。
        for name, module in tuple(sys.modules.items()):
            path = getattr(module, "__file__", None)
            if path and Path(path).is_relative_to(root):
                sys.modules.pop(name, None)
        for file in files:
            relative = file.relative_to(root).as_posix()
            try:
                suite = discover(file, root, project, search)
                result = unittest.TextTestRunner(verbosity=1).run(suite)
            except (ImportError, OSError, ValueError) as exc:
                errors.append([file.stem, type(exc).__name__, ""])
                continue
            # _FailedTest 也会让 testsRun 加一。它代表模块未能加载，不能算新增测试。
            executed = result.testsRun - len(result.skipped)
            for case, trace in result.errors:
                loading = isinstance(case, unittest.loader._FailedTest)
                if loading:
                    executed -= 1
                # 只上报异常类型和缺失模块名。原始堆栈仅保存在私有 evidence 文件中。
                names = re.findall(r"^([\w.]+(?:Error|Exception)):", trace, re.M)
                missing = re.findall(r"^ModuleNotFoundError: No module named '([\w.]+)'", trace, re.M)
                kind = names[-1] if names else "Error"
                # 加载阶段报错时用例尚未运行。只有已执行用例里能识别的编程错误才转给开发 Agent 修复。
                if not loading and not missing and kind in PROGRAM_ERRORS:
                    failed.append([case.id(), kind])
                else:
                    errors.append([case.id(), kind, missing[-1] if missing else ""])
            count += executed
            # 新增文件列表来自控制端的 Git 差异。只用相对路径比对，防止其他子项目的同名文件被误算。
            if relative in added:
                new_count += executed
            failed.extend([case.id(), "AssertionError"] for case, _ in result.failures)
            if result.unexpectedSuccesses:
                errors.append([file.stem, "UnexpectedSuccess", ""])
    # 父进程读取最后一行并核对退出码。保留汇总数量，只传回有限的诊断样本。
    print(json.dumps(dict(count=count, added=new_count, failed=failed[:10], errors=errors[:10])))
    return int(bool(errors or failed))


if __name__ == "__main__":
    sys.exit(run())
