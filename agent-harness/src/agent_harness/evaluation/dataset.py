"""样本集负责题目质量和分组，不读取 SDK 配置，不创建会话。"""

from dataclasses import dataclass

from .models import EvaluationCase, Strategy


@dataclass(frozen=True, slots=True, kw_only=True)
class EvaluationDataset:
    """把题目固定为有序元组，A/B 共用同一个快照。第一版直接用 Python 夹具。"""

    cases: tuple[EvaluationCase, ...]

    def validate(self) -> None:
        """第一步手写。在任何执行器调用之前检查整批题目，非法时抛 ValueError。

        题集非空。case_id 不得为空或重复，prompts 和 required_checks 都要有内容，
        各项不能是空白，检查名不能重复。COMPLETE 不指定 expected_stop，STOP 必须
        指定一个非 COMPLETED 的结束原因。不要修改输入或悄悄跳过错误题目。
        """
        raise NotImplementedError("13.1 校验完整样本集")

    def select(self, strategy: Strategy, *, paired_only: bool = True) -> tuple[EvaluationCase, ...]:
        """按原顺序选题。先校验，再过滤，选完为空也抛 ValueError。

        默认只选无策略限制的公共题，两组使用相同分母。单独排查摘要超时等故障时，
        paired_only=False 还可加入适用于本组的专项题，不能把另一组的专项题混进来。
        """
        raise NotImplementedError("13.1 选择公共题或本组适用的全部题目")
