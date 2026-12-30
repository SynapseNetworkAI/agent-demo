"""真实工作流和临时 SQLite。替换外部 SDK 边界即可验证路由、事务和异常路径。"""

import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import ANY, Mock, patch

from agent_harness_sdk.metering import UsageRecorder
from deepseek_harness import RunResult
from deepseek_harness.models import Notification

from agent_workflow.workflow.execution.executor import HarnessExecutor
from agent_workflow.workflow.domain.errors import HarnessFailure
from agent_workflow.bootstrap import create_executor
from agent_workflow.config import PermissionMode, load_settings
from agent_workflow.workflow.execution.contracts import HealthCheckResult, WorkerOutcome
from agent_workflow.workflow.domain.entities import Candidate, StepStatus
from agent_workflow.workflow.execution.executor import CandidateReader
from agent_workflow.workflow.persistence.sqlite_worker import SQLiteWorkerStore
from agent_workflow.workflow.domain.state import WorkflowEvent, WorkflowState
from agent_workflow.workflow.domain.store import StepResult
from agent_workflow.workflow.persistence.turn_store import ExecutionConflict
from agent_workflow.workflow.scheduling.runner import DefaultWorkflowRunner
from tests.sqlite_fixture import prepare_database
from tests.workflow.test_workflow_lease import submit_task


def response(text="完成", reason="completed", session_id="remote-17"):
    return RunResult(session_id=session_id, final_response=text, finish_reason=reason,
                     events=[{"type": "turn/end", "data": {"turn": 7}}], notifications=[])


def rejected_input(model: str, *, after_tool: bool = False) -> RunResult:
    """回放官方 SDK 的首次请求拒绝。只改一处时序就应失去重放资格。"""
    error = {"status": 400, "code": "INVALID_REQUEST", "message":
             f"The supported API model names are deepseek-flash, deepseek-v4-pro, but you passed {model}."}
    result = response("不能公开的回答", "error")
    stream = [{"type": "chunk", "chunk": {"type": "finish", "reason": {"kind": "error", "failure": error}}}]
    result.events[:] = [
        {"type": "turn/start", "data": {"turn": 1}},
        {"type": "step/start", "data": {"turn": 1, "step": 1}},
        {"type": "request/context", "data": {"model": model}},
        {"type": "assistant/attempt", "data": {"turn": 1, "step": 1, "stream": stream}},
        {"type": "step/end", "data": {"turn": 1, "step": 1}},
        {"type": "turn/end", "data": {"turn": 1, "reason": {"kind": "error", "error": error}}},
    ]
    if after_tool:
        result.events.insert(2, {"type": "tool/start", "data": {}})
    return result


class ExecutorTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        db = self.root / "queue.sqlite3"
        prepare_database(db)
        self.settings = replace(load_settings(), database=db)
        self.profile = replace(self.settings.profile("ds_v1"), home_root=self.root / "home",
                               workspace_root=self.root / "work", permission_mode=PermissionMode.READ_ONLY)
        self.worker = SQLiteWorkerStore(db, profile=self.profile.name)
        self.local = SQLiteWorkerStore(db)
        self.db = self.enterContext(closing(sqlite3.connect(db)))
        self.clock = Mock(return_value=50)
        self.executor = create_executor(self.settings, self.profile, self.clock)
        # 单元测试只替换探测网络边界，避免读取本机凭据。真实 HTTP 回放在 runtime_lab。
        self.probe = self.enterContext(patch("agent_harness_sdk.providers.deepseek.check_model_service",
                                              return_value=HealthCheckResult(True, "离线就绪")))
        self.runner = DefaultWorkflowRunner(store=self.worker, executor=self.executor, now_ms=self.clock)
        self.factory = self.enterContext(patch("agent_harness_sdk.providers.deepseek.DeepSeekHarness", autospec=True))
        self.sdk = self.factory.return_value.__enter__.return_value
        self.session = self.sdk.start_session.return_value
        self.session.id = "remote-17"
        self.session.run.return_value = response()

    def claim(self):
        run_id = submit_task(self.worker, "remote", now=1)
        work = self.runner._claim_one("worker")
        self.assertEqual(work.snapshot.run.run_id, run_id)
        return work

    def test_profile_is_pinned_on_create_and_rechecked_on_claim(self):
        """切换默认 Harness 后，已入队的任务仍归原配置处理，其他配置的 Worker 无权领取。"""
        old = submit_task(self.local, "old", now=1)
        new = submit_task(self.worker, "new", now=2)
        # 默认配置切换后，重发旧请求不能给老任务换 SDK。队首是别人负责的任务时跳过。
        self.assertEqual(submit_task(self.worker, "old", now=3), old)
        self.assertEqual(self.local.get(old).run.harness_profile, "local_v1")
        self.assertEqual(self.worker.next_step(now=10).run_id, new)
        self.assertEqual(self.local.next_step(now=10).run_id, old)
        self.assertIsNone(self.worker.claim(old, "execute-1", "A", now=10, ttl=5))
        self.assertIsNone(self.local.claim(new, "execute-1", "B", now=10, ttl=5))
        self.factory.assert_not_called()

    def test_submit_to_worker_persists_turn_before_reporting_no_candidate(self):
        """SDK 已回答但没有可验收的 Git 提交时，保存会话和轮次，将任务标为受阻并释放租约。"""
        run_id = submit_task(self.worker, "new", now=1)

        def observe(prompt, *, on_notification):
            # 权限已在启动参数里设置，在唯一一次业务输入收到回答前只能看到调用意图。
            self.assertIsNone(self.worker.get(run_id).run.external_session_id)
            self.assertEqual(self.db.execute(
                "SELECT status, sdk_session_id FROM workflow_agent_turns"
            ).fetchone(), ("STARTED", self.session.id))
            return response()

        self.session.run.side_effect = observe
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.BLOCKED)
        self.assertIs(self.runner.run_once("A"), WorkerOutcome.IDLE)
        self.assertIsInstance(self.executor, HarnessExecutor)
        snapshot = self.worker.get(run_id)
        self.assertEqual(snapshot.run.external_session_id, self.session.id)
        self.assertIs(snapshot.run.status, WorkflowState.BLOCKED)
        self.assertEqual(snapshot.last_seq, 3)
        step, = snapshot.steps
        self.assertIsNone(step.owner)
        self.assertTrue(step.turn_id)
        self.assertNotEqual(step.turn_id, self.session.id)
        self.assertEqual(self.db.execute(
            "SELECT turn_id, status, external_turn, answer_chars FROM workflow_agent_turns"
        ).fetchone(), (step.turn_id, "COMPLETED", 7, 2))
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone())
        self.session.run.assert_called_once()
        self.assertIn(snapshot.run.title, self.session.run.call_args.args[0])
        self.assertEqual(self.factory.call_args.kwargs["env"], {"DSH_PERMISSION_MODE": "read-only"})
        self.assertEqual(self.factory.call_args.kwargs["cwd"],
                         str(self.profile.workspace_root / snapshot.run.session_id))
        self.factory.return_value.__exit__.assert_called_once()

    def test_run_once_queues_test_authoring_for_confirmed_candidate(self):
        """开发候选经 Git 取证后，完成开发步骤并排队编写测试，任务仍处于执行中。"""
        run_id = submit_task(self.worker, "patch", now=1)
        reader = Mock(spec=CandidateReader)
        reader.find.return_value = Candidate(
            run_id=run_id, step_id="execute-1", candidate_sha="a" * 40,
            source_branch="agent/test", diff_ref="diff-1", created_at=50,
        )
        executor = replace(self.executor, candidates=reader)
        runner = replace(self.runner, executor=executor)

        self.assertIs(runner.run_once("A"), WorkerOutcome.COMPLETED)
        snapshot = self.worker.get(run_id)
        self.assertIs(snapshot.run.status, WorkflowState.EXECUTING)
        self.assertEqual(snapshot.run.candidate_sha, reader.find.return_value.candidate_sha)
        execute, write = snapshot.steps
        self.assertIs(execute.status, StepStatus.SUCCEEDED)
        self.assertTrue(execute.turn_id)
        self.assertEqual((write.step_id, write.status), ("execute-2", StepStatus.PENDING))
        reader.find.assert_called_once()

    def test_crash_after_complete_recovers_same_candidate_without_resending_prompt(self):
        """轮次已完成但步骤提交前进程退出，接管者核对同一候选后继续排队，业务输入只发送一次。"""
        run_id = submit_task(self.worker, "recover", now=1)
        reader = Mock(spec=CandidateReader)
        reader.find.return_value = Candidate(
            run_id=run_id, step_id="execute-1", candidate_sha="a" * 40,
            source_branch="agent/test", diff_ref="diff-1", created_at=50,
        )
        runner = replace(self.runner, executor=replace(self.executor, candidates=reader))
        # A 的 SDK 成功回执已经提交，但进程在进入 finish 的写事务前退出。
        with patch.object(self.worker, "finish", side_effect=RuntimeError("模拟进程退出")):
            with self.assertRaisesRegex(RuntimeError, "模拟进程退出"):
                runner.run_once("A")
        first = self.executor.journal.latest(run_id, "execute-1")
        self.assertEqual((first.finish_reason, first.result_ref), ("completed", "git:" + "a" * 40))
        self.clock.return_value = self.worker.get(run_id).steps[0].lease_until
        self.assertIs(runner.run_once("B"), WorkerOutcome.COMPLETED)
        self.session.run.assert_called_once()
        self.assertEqual(reader.find.call_count, 2)
        self.assertEqual(self.executor.journal.latest(run_id, "execute-1"), replace(first, adopted_epoch=2))
        snapshot = self.worker.get(run_id)
        self.assertIs(snapshot.run.status, WorkflowState.EXECUTING)
        self.assertEqual([s.step_id for s in snapshot.steps], ["execute-1", "execute-2"])
        self.assertEqual(snapshot.steps[0].turn_id, first.turn_id)

    def test_changed_candidate_pauses_without_adopting_or_calling_sdk_again(self):
        """接管时 Git 候选与原回执不一致，暂停任务，既不采纳变更也不再次调用 SDK。"""
        work = self.claim()
        reader = Mock(spec=CandidateReader)
        original = Candidate(run_id=work.step.run_id, step_id=work.step.step_id, candidate_sha="a" * 40,
                             source_branch="agent/test", diff_ref="diff-1", created_at=50)
        reader.find.side_effect = [original, replace(original, candidate_sha="b" * 40)]
        executor = replace(self.executor, candidates=reader)
        executor.execute(work.snapshot.run, work.step, prompt="修复")
        self.clock.return_value = work.ticket.lease_until
        self.assertIs(replace(self.runner, executor=executor).run_once("B"), WorkerOutcome.PAUSED)
        self.session.run.assert_called_once()
        self.assertEqual(reader.find.call_count, 2)
        self.assertIsNone(self.executor.journal.latest(work.step.run_id, work.step.step_id).adopted_epoch)
        self.assertIsNone(self.worker.get(work.step.run_id).candidate)

    def test_followup_restores_same_session_instead_of_starting_another(self):
        """收到带外部会话编号的后续请求时恢复原会话，重新指定只读权限并发送一次新提示词。"""
        work = self.claim()
        # 模拟一张已经绑定外部会话的卡。恢复时强制只读，不额外创建会话。
        self.db.execute("UPDATE workflow_runs SET external_session_id='remote-17'")
        self.db.commit()
        run = self.worker.get(work.ticket.run_id).run
        remote = self.sdk.resume_session.return_value
        remote.id = "remote-17"
        remote.run.return_value = response()
        result = self.executor.execute(run, work.step, prompt="上次测试没有通过")
        self.sdk.resume_session.assert_called_once_with("remote-17", {"permission_mode": "read-only"})
        self.sdk.start_session.assert_not_called()
        remote.run.assert_called_once_with("上次测试没有通过", on_notification=ANY)
        self.assertEqual(result.answer, "完成")

    def test_workspace_write_applies_to_both_fresh_and_restored_sessions(self):
        """配置工作区可写时，新建和恢复会话都应用相同权限，每次只发送业务提示词。"""
        # 不能只改首次启动的默认值，否则恢复时可能静默沿用旧权限。
        executor = replace(self.executor, client=replace(self.executor.client, permission_mode=PermissionMode.WORKSPACE_WRITE))
        first = self.claim()
        executor.execute(first.snapshot.run, first.step, prompt="检查")
        self.session.run.assert_called_once_with("检查", on_notification=ANY)
        self.assertEqual(self.factory.call_args.kwargs["env"], {"DSH_PERMISSION_MODE": "workspace-write"})
        second = submit_task(self.worker, "restored", now=2)
        with self.db:
            self.db.execute("UPDATE workflow_runs SET external_session_id='sdk-2' WHERE run_id=?", (second,))
        work = self.runner._claim_one("worker")
        remote = self.sdk.resume_session.return_value
        remote.id = "sdk-2"
        remote.run.return_value = response(session_id=remote.id)
        executor.execute(work.snapshot.run, work.step, prompt="继续")
        self.sdk.resume_session.assert_called_once_with("sdk-2", {"permission_mode": "workspace-write"})
        remote.run.assert_called_once_with("继续", on_notification=ANY)

    def test_rejects_returned_diagnostics_and_refuses_replay(self):
        """SDK 以错误结束时不能把诊断文本当成答案，也不能在同一租约内再次发送输入。"""
        work = self.claim()
        self.session.run.return_value = response("错误信息", "error")
        with self.assertRaisesRegex(HarnessFailure, "结束原因=error"):
            self.executor.execute(work.snapshot.run, work.step, prompt="修复")
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="再来一次")
        self.session.run.assert_called_once_with("修复", on_notification=ANY)
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_first_request_rejection_blocks_until_manual_retry(self):
        """首个模型请求明确被拒后，保存脱敏原因并等待人工重试，等待再久也不会自动重试。"""
        run_id = submit_task(self.worker, "model", now=1)
        self.session.run.return_value = rejected_input(self.profile.model)
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING"):
            self.assertIs(self.runner.run_once("A"), WorkerOutcome.BLOCKED)
        attempt = self.executor.journal.latest(run_id, "execute-1")
        self.assertEqual((attempt.status, attempt.error_code, attempt.retryable),
                         ("FAILED", "SDK_REJECTED", False))
        self.assertIsNone(self.worker.next_step(now=9999999))
        self.assertEqual(self.worker.get(run_id).steps[0].error, attempt.error_message)
        self.assertEqual(self.worker.events(run_id, after_seq=2, limit=1)[0].detail, attempt.error_message)
        for field in ("INVALID_REQUEST", "HTTP 400", self.profile.model, "模型"):
            self.assertIn(field, attempt.error_message)
        self.assertNotIn("不能公开", attempt.error_message)

    def test_same_rejection_after_a_tool_is_uncertain(self):
        """工具已被调用后再遇到请求拒绝，无法排除写入副作用，记录结果未知并暂停。"""
        run_id = submit_task(self.worker, "after-tool", now=1)
        self.session.run.return_value = rejected_input(self.profile.model, after_tool=True)
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING"):
            self.assertIs(self.runner.run_once("A"), WorkerOutcome.PAUSED)
        attempt = self.executor.journal.latest(run_id, "execute-1")
        self.assertEqual(attempt.status, "UNKNOWN")
        self.assertIn("INVALID_REQUEST", attempt.error_message)

    def test_terminal_error_is_paused_without_exposing_raw_diagnostics(self):
        """缺少首步拒绝证据时暂停任务，仅展示终态认证错误，不泄露原始诊断或先前错误。"""
        # SDK 内部可能先遇到 429，最后才遇到 401。只采用最后的终态，绝不写入原文。
        run_id = submit_task(self.worker, "auth", now=1)
        failed = response("敏感回答", "error")
        failed.events[:] = [
            {"type": "turn/end", "data": {"reason": {"error": {"code": "RATE_LIMIT", "status": 429}}}},
            {"type": "turn/end", "data": {"reason": {"error": {
                "code": "AUTH", "status": 401, "message": "敏感诊断",
            }}}},
        ]
        self.session.run.return_value = failed
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING") as logs:
            self.assertIs(self.runner.run_once("A"), WorkerOutcome.PAUSED)
        step, = self.worker.get(run_id).steps
        self.assertIs(step.status, StepStatus.FAILED)
        self.assertIsNone(step.owner)
        for message in (step.error, logs.output[-1]):
            self.assertIn("AUTH", message)
            self.assertIn("HTTP 401", message)
            self.assertNotIn("429", message)
            self.assertNotIn("敏感", message)
        # 终态错误没有证明整轮工具都未执行。记录可排查的脱敏原因，不能盲目重试。
        self.assertEqual(self.db.execute(
            "SELECT status, retryable, error_message, finish_reason FROM workflow_agent_turns"
        ).fetchone(), ("UNKNOWN", 0, step.error, "error"))

    def test_timeout_keeps_partial_usage_without_replaying_agent(self):
        """超时前已收到模型响应时保留已知用量，整次采集标为不完整，不能再次提交业务输入。"""
        run_id = submit_task(self.worker, "partial", now=1)

        def interrupted(prompt, *, on_notification):
            # SDK 已经返回一次模型响应，随后中断。通知属于当前会话，不能把子会话混进来。
            event = {"type": "assistant/message", "time": 1_798_275_396_129, "data": {
                "message": {"id": "m1"}, "usage": {"inputTokens": 10, "outputTokens": 1},
            }}
            for sid in ("child", self.session.id, self.session.id):
                on_notification(Notification(method="session.event", payload={"sessionId": sid, "event": event}))
            raise TimeoutError("超时")

        self.session.run.side_effect = interrupted
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING"):
            self.assertIs(self.runner.run_once("A"), WorkerOutcome.PAUSED)
        attempt = self.executor.journal.latest(run_id, "execute-1")
        self.assertEqual((attempt.status, attempt.usage_granularity, attempt.expected_usage_count),
                         ("UNKNOWN", "CALL", None))
        self.assertEqual(self.db.execute(
            "SELECT source_call_id, total_tokens FROM workflow_model_calls"
        ).fetchall(), [("remote-17:m1", 11)])
        self.session.run.assert_called_once()

    def test_metering_failure_keeps_sdk_result_and_logs_context(self):
        """计量组件出错时保留 SDK 的成功结果，记录调用编号和异常堆栈供排查，不重跑模型。"""
        work = self.claim()
        with patch.object(UsageRecorder, "record", side_effect=OSError("写入失败")), \
                self.assertLogs("agent_workflow.workflow.execution.executor", level="ERROR") as logs:
            result = self.executor.execute(work.snapshot.run, work.step, prompt="检查")
        self.assertEqual(result.answer, "完成")
        attempt = self.executor.journal.latest(work.ticket.run_id, "execute-1")
        self.assertEqual((attempt.status, attempt.usage_granularity), ("COMPLETED", None))
        self.assertIn(attempt.invocation_id, logs.output[0])
        self.assertIn("Traceback", logs.output[0])
        self.session.run.assert_called_once()

    def test_transport_timeout_after_input_pauses_and_redacts_sensitive_data(self):
        """输入发出后连接超时，日志保留调用链，看板只显示安全原因，其他 Worker 不能自动重发。"""
        run_id = submit_task(self.worker, "timeout", now=1)
        self.session.run.side_effect = TimeoutError("敏感请求原文")
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING") as logs:
            self.assertIs(self.runner.run_once("A"), WorkerOutcome.PAUSED)
        attempt = self.executor.journal.latest(run_id, "execute-1")
        self.assertEqual((attempt.status, attempt.error_code, attempt.retryable), ("UNKNOWN", "TIMEOUT", False))
        self.assertNotIn("敏感请求原文", attempt.error_message)
        message, = logs.output
        self.assertIn("in _run", message)
        self.assertIn("in _execute", message)
        self.assertIn("in run_once", message)
        self.assertIn("TimeoutError", message)
        self.assertIn("AttemptInterrupted", message)
        self.assertIn(attempt.invocation_id, message)
        self.assertNotIn("敏感请求原文", message)
        self.assertNotIn("Traceback", attempt.error_message)
        self.assertNotIn("Traceback", self.worker.get(run_id).steps[0].error)
        self.assertIs(self.runner.run_once("B"), WorkerOutcome.IDLE)
        self.session.run.assert_called_once()

    def test_empty_text_has_its_own_failure_reason(self):
        """SDK 声称已完成却没有有效正文时，明确报告最终回答为空。"""
        work = self.claim()
        self.session.run.return_value = response("  ")
        with self.assertRaisesRegex(HarnessFailure, "最终回答为空"):
            self.executor.execute(work.snapshot.run, work.step, prompt="分析")

    def test_expired_after_begin_never_sends_task(self):
        """尝试登记后租约到期，保留已开始的记录，禁止把任务发给 SDK。"""
        work = self.claim()
        # 第一次读取时间发生在 begin，第二次发生在 check_before_input。
        self.clock.side_effect = [50, work.ticket.lease_until]
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="不可发出")
        self.session.run.assert_not_called()
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_restored_session_also_checks_lease_immediately_before_input(self):
        """恢复旧会话也必须在发送前复核租约，已失去执行权的 Worker 不能续写历史。"""
        work = self.claim()
        with self.db:
            self.db.execute("UPDATE workflow_runs SET external_session_id='remote-17'")
        self.sdk.resume_session.return_value.id = "remote-17"
        self.clock.side_effect = [50, work.ticket.lease_until]
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(self.worker.get(work.ticket.run_id).run, work.step, prompt="不可发出")
        self.sdk.resume_session.return_value.run.assert_not_called()

    def test_resume_error_never_opens_a_new_session(self):
        """恢复外部会话失败时停止执行，不新开会话、不登记输入，也不公开本机诊断信息。"""
        work = self.claim()
        self.db.execute("UPDATE workflow_runs SET external_session_id='remote-17'")
        self.db.commit()
        run = self.worker.get(work.ticket.run_id).run
        self.sdk.resume_session.side_effect = TimeoutError("本机详情不可回显")
        with self.assertRaises(HarnessFailure) as caught:
            self.executor.execute(run, work.step, prompt="检查修复")
        self.assertNotIn("本机详情", str(caught.exception))
        self.sdk.start_session.assert_not_called()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))

    def test_unknown_profile_does_not_fall_back(self):
        """配置名无法识别时拒绝执行，不自动切换到其他 Harness。"""
        with self.assertRaises(ValueError):
            self.settings.profile("removed")
        self.factory.assert_not_called()

    def test_lease_expired_after_call_leaves_unknown_result(self):
        """模型返回时原租约已失效，旧 Worker 不能确认回执或提交步骤结果。"""
        work = self.claim()

        def answer(prompt, *, on_notification):
            if not prompt.startswith("/"):
                self.clock.return_value = work.ticket.lease_until
            return response()

        self.session.run.side_effect = answer
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, work.step, prompt="分析")
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))
        self.assertFalse(self.worker.finish(work.ticket, now=work.ticket.lease_until,
                                           result=StepResult(event=WorkflowEvent.EXECUTION_BLOCKED)))

    def test_runtime_start_failure_prevents_task_input(self):
        """运行时启动失败时暂停任务，保留脱敏异常链，不产生虚假的模型调用记录。"""
        task = submit_task(self.worker, "denied", now=1)
        self.factory.return_value.__enter__.side_effect = PermissionError("敏感诊断")
        with self.assertLogs("agent_workflow.workflow.worker", level="WARNING") as logs:
            self.assertIs(self.runner.run_once("worker"), WorkerOutcome.PAUSED)
        message, = logs.output
        self.assertIn("PermissionError", message)
        self.assertIn("in run_once", message)
        self.assertIn("in execute", message)
        self.assertNotIn("敏感诊断", message)
        self.session.run.assert_not_called()
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM workflow_agent_turns").fetchone(), (0,))
        step, = self.worker.get(task).steps
        self.assertNotIn("敏感诊断", step.error)
        self.assertIsNone(step.turn_id)
        self.assertIsNone(self.worker.next_step(now=100000))

    def test_wrong_owner_and_native_commands_never_submit_input(self):
        """原生控制命令或非当前持有人的执行请求都不得到达模型。"""
        work = self.claim()
        with self.assertRaises(ValueError):
            self.executor.execute(work.snapshot.run, work.step, prompt=" /permission workspace-write")
        self.factory.assert_not_called()
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(work.snapshot.run, replace(work.step, owner="other"), prompt="分析")
        self.session.run.assert_not_called()

    def test_failure_to_write_event_rolls_back_all_step_changes(self):
        """写入任务动态失败时回滚步骤变更，允许用原结果重新提交且只生效一次。"""
        work = self.claim()
        result = self.runner._process(work)
        self.db.execute("""CREATE TRIGGER fail_event BEFORE INSERT ON workflow_outbox
                           BEGIN SELECT RAISE(ABORT, '模拟写入失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.worker.finish(work.ticket, result=result, now=55)
        self.assertEqual(self.worker.get(work.ticket.run_id), replace(
            work.snapshot, run=replace(work.snapshot.run, external_session_id=self.session.id)))
        self.db.execute("DROP TRIGGER fail_event")
        self.assertTrue(self.worker.finish(work.ticket, result=result, now=56))
        self.assertFalse(self.worker.finish(work.ticket, result=result, now=57))
        self.session.run.assert_called_once()

    def test_no_binding_when_result_belongs_to_another_session(self):
        """SDK 回执属于另一会话时拒绝绑定，原尝试不能被标记为成功。"""
        work = self.claim()
        self.session.run.return_value = response(session_id="other")
        with self.assertRaisesRegex(HarnessFailure, "会话编号"):
            self.executor.execute(work.snapshot.run, work.step, prompt="检查")
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_binding_failure_also_rolls_back_completed_receipt(self):
        """首次绑定外部会话写库失败时，完成回执也须一起回滚。"""
        work = self.claim()
        self.db.execute("""CREATE TRIGGER deny_binding BEFORE UPDATE OF external_session_id ON workflow_runs
                           BEGIN SELECT RAISE(ABORT, '模拟映射写入失败'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.executor.execute(work.snapshot.run, work.step, prompt="检查")
        self.assertIsNone(self.worker.get(work.ticket.run_id).run.external_session_id)
        self.assertEqual(self.db.execute("SELECT status FROM workflow_agent_turns").fetchone(), ("STARTED",))

    def test_one_external_session_cannot_attach_to_two_tasks(self):
        """同一个 SDK 会话已归属另一任务时，拒绝第二次绑定并阻止跨任务发送提示词。"""
        first = self.claim()
        self.executor.execute(first.snapshot.run, first.step, prompt="首次执行")
        submit_task(self.worker, "another", now=2)
        second = self.runner._claim_one("worker")
        with self.assertRaises(ExecutionConflict):
            self.executor.execute(second.snapshot.run, second.step, prompt="不可跨任务继续")
        self.assertIsNone(self.worker.get(second.ticket.run_id).run.external_session_id)
        self.session.run.assert_called_once_with("首次执行", on_notification=ANY)
