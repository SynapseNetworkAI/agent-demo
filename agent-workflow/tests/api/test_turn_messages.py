"""FastAPI 读取执行消息。任务库、SDK 会话与压缩归档都使用临时数据。"""

import hashlib
import json
import shutil
import subprocess
from dataclasses import replace
from unittest import skipUnless
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent_workflow.api.main import app, database_path, local_actor
from agent_workflow.config import load_settings
from agent_workflow.workflow.domain.state import WorkflowEvent
from agent_workflow.workflow.domain.store import StepResult
from tests.workflow.test_execution_journal import JournalFixture


class TurnFixture(JournalFixture):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict(app.dependency_overrides, {
            database_path: lambda: self.path, local_actor: lambda: "tester",
        }))
        self.http = self.enterContext(TestClient(app))

    def finish(self, sdk="sdk-A", *, external=None):
        invocation = self.journal.begin(self.snapshot.run, self.step, sdk, "查磁盘", lambda: 3_000)
        turn = self.journal.complete(self.snapshot.run, self.step, invocation,
                                     session_id=sdk, turn_id=None if external else "sdk-turn",
                                     external_turn=external, answer="完成", clock=lambda: 4_000)
        # 即使没有可验收的提交，也能查看已经成功返回的 Agent 对话。
        result = StepResult(event=WorkflowEvent.EXECUTION_BLOCKED, turn_id=turn, error="未提交")
        self.assertTrue(self.store.finish(self.ticket, result=result, now=5_000))
        self.url = f"/api/tasks/{self.run_id}/turns/{turn}/messages"


class MessageAccessTests(TurnFixture):
    def test_forbidden_wrong_task_or_turn_does_not_read_storage(self):
        """访问无权查看的任务或错误轮次时直接返回未找到，不能尝试读取底层会话。"""
        self.finish()
        with patch("agent_workflow.api.main.read_messages") as read:
            for url in (self.url.replace("sdk-turn", "invalid"), self.url.replace("/1/", "/999/")):
                self.assertEqual(self.http.get(url).status_code, 404)
            app.dependency_overrides[local_actor] = lambda: "stranger"
            self.assertEqual(self.http.get(self.url).status_code, 404)
            read.assert_not_called()

    def test_completed_invocation_not_yet_accepted_is_private(self):
        """SDK 已经完成但工作流尚未采纳的回执不能通过任务详情访问。"""
        turn = self.complete(self.begin())
        self.assertEqual(self.http.get(f"/api/tasks/{self.run_id}/turns/{turn}/messages").status_code, 404)

    def test_only_a_verified_adoption_may_link_an_older_epoch(self):
        """只有经过接管确认的旧代次结果可以回放，读取归档仍使用产出它的原始代次。"""
        self.finish()
        with self.db:
            self.db.execute("UPDATE workflow_steps SET epoch=2")
        with patch("agent_workflow.api.main.read_messages", return_value=[]) as read:
            self.assertEqual(self.http.get(self.url).status_code, 404)
            read.assert_not_called()
            with self.db:
                self.db.execute("UPDATE workflow_agent_turns SET adopted_epoch=2")
            self.assertEqual(self.http.get(self.url).status_code, 200)
            self.assertEqual(read.call_args.args[1].epoch, 1)

    def test_local_shows_arguments_and_output_without_raw_sdk_data(self):
        """回放自研会话时保留消息顺序、工具参数和结果，隐藏密钥及内部字段，并禁止浏览器缓存。"""
        from agent_harness import AgentHarness
        from agent_harness.config import load_settings as local_settings
        from agent_harness.contracts import Message
        from agent_harness.session.sqllite import SQLiteSessionStore
        from tests.config_fixture import prepare_session_database

        self.finish()
        db = self.path.with_name("conversation.sqlite3")
        prepare_session_database(db)
        with SQLiteSessionStore(db) as store:
            store.save_turn("sdk-A", "old", (Message("user", "旧问题", turn_id="old"),
                                            Message("assistant", "旧回答", turn_id="old")))
            store.save_turn("sdk-A", "sdk-turn", (
                Message("user", "查磁盘\nDEEPSEEK_API_KEY=private", turn_id="sdk-turn"),
                Message("assistant", '{"path": ".", "api_key": "private"}', "c1", "disk",
                        raw_message="private", turn_id="sdk-turn"),
                Message("tool", "剩余 32 GiB\nTOKEN=private\n查询完成", "c1", "disk", turn_id="sdk-turn"),
                Message("assistant", "完成 /Users/private/src", raw_message="private", turn_id="sdk-turn"),
            ))
        settings = local_settings()
        sdk = AgentHarness(settings=replace(settings, session=replace(settings.session, database=db)))
        # 模拟任务已切换到其他 SDK 会话，详情仍须使用原步骤保存的 sdk_session_id。
        with self.db:
            self.db.execute("UPDATE workflow_runs SET external_session_id='newer'")
        with patch("agent_harness.AgentHarness", return_value=sdk):
            response = self.http.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual([m["position"] for m in data], [2, 3, 4, 5])
        self.assertEqual([m["role"] for m in data], ["user", "assistant", "tool", "assistant"])
        self.assertEqual([m["call_id"] for m in data], [None, "c1", "c1", None])
        self.assertIn("查磁盘", data[0]["text"])
        self.assertEqual(json.loads(data[1]["text"]), {"path": ".", "api_key": "[敏感内容已隐藏]"})
        self.assertIn("剩余 32 GiB", data[2]["text"])
        self.assertIn("查询完成", data[2]["text"])
        self.assertIn("完成", data[-1]["text"])
        for hidden in ("private", "旧问题", "旧回答", "raw_message", "sdk-A"):
            self.assertNotIn(hidden, response.text)


@skipUnless(shutil.which("zstd"), "DeepSeek 归档测试使用本地 zstd")
class DeepSeekMessagesTests(TurnFixture):
    def setUp(self):
        super().setUp()
        root = self.path.resolve().parent
        settings = load_settings()
        profile = replace(settings.profile("ds_v1"), home_root=root/"homes", workspace_root=root/"work")
        self.enterContext(patch("agent_workflow.api.main.get_settings", return_value=replace(
            settings, default_profile="local_v1", profiles={profile.name: profile})))
        sid, sdk = self.snapshot.run.session_id, "session-" + "b"*32
        self.finish(sdk, external=2)
        with self.db:
            for table in ("workflow_runs", "workflow_agent_turns"):
                self.db.execute(f"UPDATE {table} SET harness_profile=?", (profile.name,))
        self.file = profile.home_root/sid/"sessions"/"project"/sdk/"session.v4.jsonl.zstd"
        self.file.parent.mkdir(parents=True)
        self.header = dict(type="session", version=4, id=sdk, isSeeded=False,
                           cwd=str(profile.workspace_root/"runs"/sid/"execute-1-e1-xyz"/"source"))
        self.events = [
            dict(type="turn/start", data=dict(turn=1)),
            dict(type="user/message", data=dict(source=dict(kind="user"), content=[dict(type="text", text="旧问题")])),
            dict(type="turn/end", data=dict(turn=1, reason=dict(kind="completed"))),
            dict(type="turn/start", data=dict(turn=2)),
            dict(type="user/message", data=dict(source=dict(kind="user"), content=[dict(type="text", text="查磁盘")])),
            dict(type="user/message", data=dict(source=dict(kind="runtime-context"),
                                               content=[dict(type="text", text="private")])),
            dict(type="assistant/message", data=dict(turn=2, message=dict(content=[
                dict(type="reasoning", text="private"), dict(type="tool-call", arguments="private")]))),
            dict(type="tool/call", data=dict(turn=2, callId="c1", name="bash",
                                             arguments='{"command":"df -h", "description":"查询磁盘"}')),
            dict(type="tool/result", data=dict(turn=2, meta=dict(cwd="private"), message=dict(
                toolCallId="c1", content=[dict(type="text", text="磁盘容量\nTOKEN=private"),
                                          dict(type="image", data="private"),
                                          dict(type="text", text="剩余 32 GiB")]))),
            dict(type="assistant/message", data=dict(turn=2, message=dict(content=[
                dict(type="text", text="完成\nAuthorization: Bearer private")]))),
            dict(type="turn/end", data=dict(turn=2, reason=dict(kind="completed"))),
        ]

    def write(self):
        data = "\n".join(json.dumps(event) for event in [self.header, *self.events])
        self.file.write_bytes(subprocess.check_output(["zstd", "-qc"], input=data.encode()))

    def test_only_requested_turn_and_no_private_blocks(self):
        """DeepSeek 多轮归档只返回指定轮次的可见消息，排除其他轮次和私有内容，读操作不改变任务。"""
        self.write()
        before = self.store.get(self.run_id)
        response = self.http.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual([m["role"] for m in data], ["user", "assistant", "tool", "assistant"])
        self.assertEqual([m["call_id"] for m in data], [None, "c1", "c1", None])
        self.assertEqual([m["position"] for m in data], [4, 7, 8, 9])
        self.assertEqual([m["tool_name"] for m in data[1:3]], ["bash", "bash"])
        self.assertEqual(json.loads(data[1]["text"]), {"command": "df -h", "description": "查询磁盘"})
        self.assertIn("磁盘容量", data[2]["text"])
        self.assertIn("剩余 32 GiB", data[2]["text"])
        self.assertNotIn("旧问题", response.text)
        self.assertNotIn("private", response.text)
        self.assertIn("完成", response.text)
        self.assertEqual(self.store.get(self.run_id), before)

    def test_parallel_tools_pair_by_call_id_and_keep_long_output(self):
        """并行工具逆序返回时仍能按调用编号配对，长输出末尾的信息完整保留。"""
        # 与 AG-2 一样，工具输出可能远超对话预览长度。并行工具按返回顺序展示。
        output = "line\n" * 3200 + "最后一行"
        self.events[8:8] = [
            dict(type="tool/call", data=dict(turn=2, callId="c2", name="read", arguments={"file": "demo.py"})),
            dict(type="tool/result", data=dict(turn=2, message=dict(toolCallId="c2", content=output))),
        ]
        self.write()
        data = self.http.get(self.url).raise_for_status().json()
        self.assertEqual([(m["tool_name"], m["call_id"]) for m in data[1:5]],
                         [("bash", "c1"), ("read", "c2"), ("read", "c2"), ("bash", "c1")])
        self.assertEqual(json.loads(data[2]["text"]), {"file": "demo.py"})
        self.assertEqual(data[3]["text"], output)
        self.assertIn("剩余 32 GiB", data[4]["text"])

    def test_multiline_script_and_error_keep_file_names_but_not_credentials(self):
        """多行脚本和报错保留文件名与退出码，将用户主目录替换为波浪号并隐藏凭据。"""
        script = "cd /Users/private/project\ncat task-result.txt\ncli --token private"
        self.events[7]["data"]["arguments"] = json.dumps({
            "command": script, "headers": {"Authorization": "private"},
        })
        self.events[8]["data"]["message"].update(
            isError=True, content="File /Users/private/project/task-result.txt\nexit code 1",
        )
        self.write()
        response = self.http.get(self.url).raise_for_status()
        self.assertNotIn("private", response.text)
        args = json.loads(response.json()[1]["text"])
        self.assertIn("cd ~/project\ncat task-result.txt", args["command"])
        self.assertEqual(response.json()[2]["text"], "File ~/project/task-result.txt\nexit code 1")

    def test_moved_archive_needs_exact_offline_proof_and_original_task_boundary(self):
        """搬迁过的归档必须同时匹配离线指纹和原任务工作区，篡改内容或路径后拒绝展示。"""
        # 迁移凭据只认可离线核对过的归档。根目录变化不能放宽任务、步骤或 epoch 的校验。
        old = self.path.resolve().parent / "old"
        self.header["cwd"] = self.header["cwd"].replace("/work/runs/", "/old/runs/")
        self.write()
        proofs = old.parent / "archive-origins"
        proofs.mkdir()

        def remember():
            raw = subprocess.check_output(["zstd", "-qdc", str(self.file)])
            fingerprint = hashlib.sha256(raw).hexdigest()
            (proofs / fingerprint).write_text(str(old), encoding="utf-8")

        with self.assertLogs("agent_workflow.api.board", level="ERROR"):
            self.assertEqual(self.http.get(self.url).status_code, 503)
            remember()
            self.assertEqual(len(self.http.get(self.url).raise_for_status().json()), 4)
            self.header["cwd"] = self.header["cwd"].replace("execute-1-e1-", "execute-1-e2-")
            self.write()
            self.assertEqual(self.http.get(self.url).status_code, 503)
            remember()
            self.assertEqual(self.http.get(self.url).status_code, 503)

    def test_missing_history_does_not_fabricate_messages(self):
        """历史已清理时返回空消息列表，不根据任务标题或结果伪造对话。"""
        response = self.http.get(self.url)
        self.assertEqual((response.status_code, response.json()), (200, []))

    def test_mismatched_corrupt_or_unfinished_archive_never_leaks_partial_messages(self):
        """会话归属不符、文件损坏或轮次未结束时返回服务异常，不泄露部分消息和私有内容。"""
        with self.assertLogs("agent_workflow.api.board", level="ERROR") as logs:
            self.file.write_bytes(b"private")
            self.assertEqual(self.http.get(self.url).status_code, 503)
            for key in ("id", "cwd"):
                old = self.header[key]
                self.header[key] = "private"
                self.write()
                self.assertEqual(self.http.get(self.url).status_code, 503)
                self.header[key] = old
            self.events.pop()
            self.write()
            self.assertEqual(self.http.get(self.url).status_code, 503)
        self.assertNotIn("private", str(logs.output).replace("/private/", "/"))

    def test_symlink_to_other_file_is_rejected(self):
        """指向其他文件的归档符号链接无法通过校验，消息接口拒绝读取。"""
        self.write()
        other = self.file.rename(self.path.with_name("other.zstd"))
        self.file.symlink_to(other)
        with self.assertLogs("agent_workflow.api.board", level="ERROR"):
            self.assertEqual(self.http.get(self.url).status_code, 503)
