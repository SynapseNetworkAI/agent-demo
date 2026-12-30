"""可在 PyCharm 中以模块 agent_rag 启动，工作目录选 agent-rag。"""

import argparse
from pathlib import Path

from .ingestion import DocumentLoader
from .lab import load_lab


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="校验教学数据、调试文档读取，或单独联调公共文本模型")
    parser.add_argument("action", nargs="?", default="check", choices=["check", "load", "check-model", "generate"])
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--prompt", help="仅 generate 使用。会向配置的模型发送一次真实请求")
    args = parser.parse_args(argv)
    if args.action == "generate" and not (args.prompt or "").strip():
        parser.error("generate 需要非空的 --prompt")
    if args.action != "generate" and args.prompt is not None:
        parser.error("只有 generate 接受 --prompt")
    if args.action in ("check-model", "generate"):
        # 模型联调与教学数据相互独立，避免把评测答案或仓库内容自动传给模型。
        from agent_harness_sdk.errors import CallError, SetupError
        from .runtime import build_runtime

        try:
            runtime = build_runtime(args.root)
            if args.action == "check-model":
                probe = runtime.registry.text(runtime.settings.profile).health_check()
                if not probe.healthy:
                    raise SystemExit(probe.message)
                print(probe.message)
                return
            result = runtime.generate(instruction="简要回答问题。证据不足时明确说明。", content=args.prompt)
        except (CallError, SetupError) as exc:
            raise SystemExit(str(exc)) from exc
        print(f"模型={result.model} | trace_id={runtime.trace_id}")
        print(result.text)
        return
    lab = load_lab(args.root)
    count = sum(not case.answerable for case in lab.examples)
    print(f"清单校验通过 | {lab.settings.snapshot} | {len(lab.sources)} 篇 | "
          f"{len(lab.examples)} 题 | {count} 道应拒答")
    if args.action == "load":
        # 第一个断点放在这里。进入 load，观察原始文件路径和清洗后的正文。
        doc = DocumentLoader().load(lab.sources[0])
        print(f"{doc.source.doc_id} | {doc.source.title} | {len(doc.text)} 字符")


if __name__ == "__main__":
    main()
