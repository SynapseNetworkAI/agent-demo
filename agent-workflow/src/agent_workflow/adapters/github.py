"""由 Worker 控制一次写、后续只读的 GitHub 草稿 PR 客户端。"""
import json
import subprocess
from dataclasses import dataclass, replace

from ..workflow.domain.entities import Candidate, DeliveryOperation, DeliveryStatus, WorkflowRun
from .workspace import WorkspaceManager


@dataclass(frozen=True)
class GitHubDraftGateway:
    """Worker 授权写入后创建 GitHub 草稿。首次发送和接管恢复都通过 lookup 核实最终状态。"""

    workspaces: WorkspaceManager

    def _api(self, path: str, body: dict | None = None) -> object:
        """有请求体时创建草稿，无请求体时读取全部分页，避免在第一页之外漏掉已创建的 PR。"""
        # 固定 github.com，不把任务文本拼入 shell 参数，不把 gh 错误原文写到看板。
        cmd = ["gh", "api", "--hostname", "github.com", path]
        if body is not None:
            cmd.extend(["--method", "POST", "--input", "-"])
        else:
            cmd.extend(["--paginate", "--slurp"])
        response = subprocess.run(cmd, input=json.dumps(body) if body else None, capture_output=True,
                                  text=True, check=True, timeout=60)
        return json.loads(response.stdout)

    def create_draft(self, run: WorkflowRun, candidate: Candidate,
                     operation: DeliveryOperation) -> DeliveryOperation:
        """提交一次创建请求，响应丢失时保留未知状态，后续由工作流查询原操作。"""
        slug = self.workspaces.repository(run).slug
        # 把交付操作号写进 PR 正文。标题可以被编辑，同名分支也可能有多个 PR，查回时按操作号定位。
        body = {"head": candidate.source_branch, "base": run.target_branch, "draft": True,
                "title": f"AG-{run.run_id} {run.title}",
                "body": (f"<!-- workflow:{operation.operation_id} -->\n"
                         f"工单 AG-{run.run_id}，自动验收通过。\n\n"
                         f"候选提交 `{candidate.candidate_sha}`")}
        try:
            self._api(f"repos/{slug}/pulls", body)
        except (subprocess.SubprocessError, OSError, ValueError):
            # 请求可能已经生效。后续任何持有人都只能按同一 operation_id 回读。
            return replace(operation, status=DeliveryStatus.UNKNOWN)
        # 写请求成功后也要走同一个回读流程，确认 GitHub 上的实际提交和验收证据相符。
        return self.lookup(run, candidate, operation)

    def lookup(self, run: WorkflowRun, candidate: Candidate,
               operation: DeliveryOperation) -> DeliveryOperation:
        """按操作号核对 GitHub 草稿、源提交和目标基线，只有唯一且一致的记录才算交付成功。"""
        slug = self.workspaces.repository(run).slug
        # 暂时找不到匹配记录或读取失败都返回 UNKNOWN。查到记录但与验收证据冲突才返回 CONFLICT。
        # 只查询服务端生成的源分支，包含已关闭的记录，禁止对超时操作重复 POST。
        from urllib.parse import urlencode
        params = urlencode({"state": "all", "head": f"{slug.split('/')[0]}:{candidate.source_branch}"})
        try:
            pages = self._api(f"repos/{slug}/pulls?{params}")
            matches = [item for page in pages for item in page
                       if f"<!-- workflow:{operation.operation_id} -->" in (item["body"] or "")]
            if not matches:
                return replace(operation, status=DeliveryStatus.UNKNOWN)
            pr = matches[0]
            head, base = pr["head"], pr["base"]
            number = pr["number"]
            # 一次操作只能对应一个打开的草稿。源和目标都要检查仓库、分支及提交，防止同名分支或后续推送混淆结果。
            if (len(matches) != 1 or pr["draft"] is not True or pr["state"] != "open"
                    or head["repo"]["full_name"].lower() != slug or base["repo"]["full_name"].lower() != slug
                    or base["ref"] != run.target_branch or base["sha"] != self.workspaces.base(run)
                    or head["ref"] != candidate.source_branch or head["sha"] != candidate.candidate_sha
                    or type(number) is not int or number < 1
                    or pr["html_url"].lower() != f"https://github.com/{slug}/pull/{number}"):
                return replace(operation, status=DeliveryStatus.CONFLICT)
            return replace(operation, status=DeliveryStatus.CONFIRMED, pr_number=number,
                           pr_url=pr["html_url"], remote_sha=head["sha"])
        except (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, AttributeError):
            return replace(operation, status=DeliveryStatus.UNKNOWN)
