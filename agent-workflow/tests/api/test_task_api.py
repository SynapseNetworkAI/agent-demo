"""只验收 HTTP 契约。测试请求无须真实模型、前端进程或开发数据库。"""

import unittest

from fastapi.testclient import TestClient
from pydantic import ValidationError

from agent_workflow.api.main import app
from agent_workflow.api.schemas import CreateTask, DecideTask, ReconcileTask
from agent_workflow.workflow.domain.state import WorkflowState


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(app))
        self.form = {
            "request_id": "create-17",
            "title": "修复磁盘告警",
            "criteria": "覆盖 19、20、21 GiB",
            "kind": "缺陷修复",
            "priority": "高",
            "agent": "Code Agent",
            "repository": "https://github.com/SynapseNetworkAI/agent-demo.git",
            "target_branch": "main",
        }

    def test_openapi_lists_all_actions_and_statuses(self):
        """接口文档应列出各任务操作的响应码、参数校验错误和工作流定义的完整状态集合。"""
        response = self.client.get("/openapi.json")
        self.assertEqual(response.status_code, 200)
        spec = response.json()
        for verb, suffix, code in (
            ("post", "", "202"), ("get", "", "200"), ("get", "/{run_id}", "200"),
            ("get", "/{run_id}/cost", "200"),
            ("post", "/{run_id}/reverify", "202"),
            ("post", "/{run_id}/retry", "202"),
            ("post", "/{run_id}/decisions", "200"), ("post", "/{run_id}/reconcile", "202"),
            ("get", "/{run_id}/events", "200"),
            ("get", "/{run_id}/turns/{turn_id}/messages", "200"),
        ):
            with self.subTest(verb=verb, suffix=suffix):
                operation = spec["paths"]["/api/tasks" + suffix][verb]
                self.assertIn(code, operation["responses"])
                self.assertIn("422", operation["responses"])
        states = spec["components"]["schemas"]["WorkflowState"]["enum"]
        self.assertCountEqual(states, [state.value for state in WorkflowState])

    def test_form_accepts_board_fields_without_the_demo_scenario(self):
        """看板只提交正式任务字段即可创建请求，无需附带演示场景参数。"""
        self.assertEqual(CreateTask(**self.form).model_dump(), self.form)

    def test_rejects_forged_or_empty_fields(self):
        """客户端伪造受控字段或提交空白必填项时，请求在参数校验阶段被拒绝。"""
        for changes in ({"status": "READY"}, {"session_id": "other"}, {"submitted_by": "admin"},
                        {"scenario": "disk"}, {"title": "  "}, {"criteria": "测" * 801},
                        {"repository": "../private"}):
            with self.subTest(changes=list(changes)):
                response = self.client.post("/api/tasks", json=self.form | changes)
                self.assertEqual(response.status_code, 422)

    def test_decision_binds_complete_sha_report_and_version(self):
        """验收决策须关联完整提交号、验收报告和任务版本，避免批准错误的代码版本。"""
        decision = dict(request_id="approve-17", expected_version=5, report_id="rep-1",
                        candidate_sha="a" * 40, decision="APPROVE")
        self.assertEqual(DecideTask(**decision).expected_version, 5)
        for changes in ({"expected_version": 0}, {"candidate_sha": "a" * 12},
                        {"candidate_sha": "g" * 40}, {"report_id": ""}, {"reviewer": "admin"}):
            with self.subTest(changes=changes):
                response = self.client.post("/api/tasks/17/decisions", json=decision | changes)
                self.assertEqual(response.status_code, 422)

    def test_reconcile_requires_a_reference_to_an_existing_operation(self):
        """核对交付结果时必须指定原操作编号，不能凭任务信息直接发起新的交付。"""
        request = dict(request_id="check-1", expected_version=9)
        with self.assertRaises(ValidationError):
            ReconcileTask(**request)
        self.assertEqual(ReconcileTask(**request, operation_id="op-17").operation_id, "op-17")

    def test_invalid_identifiers_filters_and_cursors(self):
        """任务标识、筛选条件或分页游标不符合约定时返回参数校验错误。"""
        for suffix in ("/0", "?status=FINISHED", "?limit=101", "/2/events?after_seq=-1"):
            with self.subTest(suffix=suffix):
                self.assertEqual(self.client.get("/api/tasks" + suffix).status_code, 422)
