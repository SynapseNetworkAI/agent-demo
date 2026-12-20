# 手写 Agent 核心引擎

[进阶阅读｜DeepSeek Harness 的工具路由与按需加载](docs/deepseek-harness-tool-routing.md)

[进阶阅读｜DeepSeek Harness 如何管理和压缩上下文](docs/deepseek-harness-context.md)

[快速复习｜Agent 每轮发送哪些消息？](docs/agent-loop.md)

目标是亲手写出一个能决定何时调用工具、读取工具结果并停止的 Python Agent。第一版只做单任务、同步、每轮一次决策，方便在断点里逐条检查消息。

**当前进度**　已提供消息类型、模型和工具接口、离线示例及测试。核心入口 [run](src/agent_core/engine.py) 留空，调用会抛出 `NotImplementedError`。示例模型固定演示 2 + 3，不理解任意问题。

## 从这里开始

在当前子项目目录下使用 Python 3.11+，无需 API Key 或安装第三方库。

```sh
PYTHONPATH=src python3 -m agent_core.demo
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

第一条命令打印模型提出的 `add` 调用。第二条命令检查示例，初始应有 3 项通过、1 项跳过。

1. 阅读 [架构设计](docs/architecture.md)，对照 [接口定义](src/agent_core/contracts.py) 理解数据如何流转。
2. 在 [engine.py](src/agent_core/engine.py) 中实现循环。先用只返回 Answer 的模型测试，再接入 [示例工具](src/agent_core/demo.py)。
3. 删除 [test_run 上方的跳过标记](tests/test_demo.py)，重跑测试，检查两次模型决策能否得到「结果是 5」。
4. 按 [依赖与扩展](docs/dependencies.md) 选择真实模型适配器。

项目使用 src 布局。需要在其他目录导入时，可在虚拟环境中运行 `python -m pip install -e .`。
