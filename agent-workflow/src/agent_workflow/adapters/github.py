"""由 Worker 控制一次写、后续只读的 GitHub 草稿 PR 客户端。"""
import json
import subprocess
from dataclasses import dataclass, replace

from ..workflow.domain.entities import Candidate, DeliveryOperation, DeliveryStatus, WorkflowRun
from .workspace import WorkspaceManager


@dataclass(frozen=True)
class GitHubDraftGateway:
    workspaces: WorkspaceManager

    def _api(self, path: str, body: dict | None = None) -> object:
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
        slug = self.workspaces.repository(run).slug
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
        return self.lookup(run, candidate, operation)

    def lookup(self, run: WorkflowRun, candidate: Candidate,
               operation: DeliveryOperation) -> DeliveryOperation:
        slug = self.workspaces.repository(run).slug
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
