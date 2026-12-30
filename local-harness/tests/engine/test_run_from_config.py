"""验证 run_from_config 的会话恢复、保存规则和执行限制。"""

from unittest.mock import patch

from agent_harness.contracts import Answer, Message
from agent_harness.engine import run_from_config
from agent_harness.session.sqllite import SQLiteSessionStore

from tests.config_fixture import ConfigTestCase
from tests.sqlite_fixture import prepare_database


class RunFromConfigTests(ConfigTestCase):
    @patch("agent_harness.models.factory.create_model")
    def test_resume_and_disable_save(self, factory):
        prepare_database(self.db)
        factory.return_value.meter = None
        decide = factory.return_value.decide
        decide.return_value = Answer("你好", raw_message='{"role":"assistant","content":"你好"}')
        run_from_config("第一问", config_path=self.path, session_id="abc")
        self.write_config(save="false")
        run_from_config("第二问", config_path=self.path, session_id="abc")
        history = decide.call_args.args[0]
        self.assertEqual([m.text for m in history], ["第一问", "你好", "第二问"])
        self.assertEqual(history[1].raw_message, decide.return_value.raw_message)
        with SQLiteSessionStore(self.db) as store:
            saved = store.load("abc")
            assert saved is not None
            self.assertEqual(saved.snapshot(), history[:2])

    @patch("agent_harness.models.factory.create_model")
    def test_memory_and_disabled_save_do_not_create_files(self, factory):
        factory.return_value.meter = None
        factory.return_value.decide.return_value = Answer("完成")
        for case in (dict(storage='"memory"'), dict(save="false")):
            self.write_config(**case)
            run_from_config("测试", config_path=self.path, session_id="abc")
            self.assertFalse(self.db.exists())

    @patch("agent_harness.engine.uuid4", side_effect=["t1", "t2"])
    @patch("agent_harness.models.factory.create_model")
    def test_failed_turn_keeps_previous_snapshot(self, factory, new_id):
        prepare_database(self.db)
        factory.return_value.meter = None
        factory.return_value.decide.side_effect = [Answer("成功"), RuntimeError("失败")]
        run_from_config("第一问", config_path=self.path, session_id="abc")
        with self.assertRaisesRegex(RuntimeError, "失败"):
            run_from_config("第二问", config_path=self.path, session_id="abc")
        self.assertEqual(new_id.call_count, 2)
        with SQLiteSessionStore(self.db) as store:
            saved = store.load("abc")
            assert saved is not None
            self.assertEqual(saved.snapshot(), (
                Message("user", "第一问", turn_id="t1"),
                Message("assistant", "成功", turn_id="t1"),
            ))
            self.assertEqual(saved.turn_messages("t2"), ())

    @patch("agent_harness.models.factory.create_model")
    def test_engine_limits(self, factory):
        prepare_database(self.db)
        from agent_harness.contracts import Call
        factory.return_value.meter = None
        self.write_config(steps=1)
        factory.return_value.decide.return_value = Call("c1", "get_disk_space", "{}")
        with self.assertRaisesRegex(RuntimeError, "最大模型决策次数"):
            run_from_config("测试", config_path=self.path)
        with patch("agent_harness.engine.monotonic", side_effect=[0, 1, 11]):
            with self.assertRaises(TimeoutError):
                run_from_config("测试", config_path=self.path)
