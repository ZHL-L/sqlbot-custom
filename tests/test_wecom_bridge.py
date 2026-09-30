import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from integrations.wecom.bot import Bridge
from integrations.wecom.config import Config
from integrations.wecom.diagnostics import error_message
from integrations.wecom.formatting import clip, format_result
from integrations.wecom.mcp_client import MCPFailure, SQLBot, unpack
from integrations.wecom.state import State, single_instance


def config(path):
    return Config("bot-test", "secret-test", "sqlbot-test", "password-test", "1", 1, "2",
                  frozenset({"alice", "bob"}), frozenset({"group1", "group2"}), state_path=path)


def frame(mid="m1", user="alice", group=None, text="今年业绩排名前10的业务员", **extra):
    body = {"msgid": mid, "aibotid": "bot-test", "from": {"userid": user},
            "chattype": "group" if group else "single", "text": {"content": text},
            "msgtype": "text", **extra}
    if group:
        body["chatid"] = group
    return {"cmd": "aibot_msg_callback", "headers": {"req_id": "req-" + mid}, "body": body}


def result():
    return {"success": True, "title": "测试结果", "sql": "PRIVATE SQL",
            "data": {"fields": ["person", "amount"], "data": [{"person": "测试员工", "amount": 10}]},
            "chart": {"axis": {"x": {"value": "person", "name": "业务员"},
                               "y": [{"value": "amount", "name": "业绩"}]}}}


class Client:
    def __init__(self):
        self.replies = []
        self.attachments = []
        self.media_calls = []

    async def reply(self, frame, body, cmd=None):
        self.media_calls.append((frame, body, cmd))
        if cmd == "aibot_upload_media_init":
            return {"errcode": 0, "body": {"upload_id": "upload-test"}}
        if cmd == "aibot_upload_media_finish":
            return {"errcode": 0, "body": {"media_id": "media-test"}}
        return {"errcode": 0}

    async def reply_stream(self, frame, stream_id, text, finish, msg_item=None):
        self.replies.append((frame, stream_id, text, finish))
        self.attachments.append(msg_item)


class FakeSQLBot:
    def __init__(self):
        self.calls = []
        self.gate = None
        self.error = None

    async def question(self, question, chat_id, on_chat):
        self.calls.append((question, chat_id))
        on_chat(chat_id or len(self.calls) + 100)
        if self.gate:
            await self.gate.wait()
        if self.error:
            raise self.error
        return result()


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config(Path(self.tmp.name) / "state.db")
        self.state = State(self.cfg.state_path, self.cfg.namespace)
        self.client = Client()
        self.sql = FakeSQLBot()
        self.bridge = Bridge(self.cfg, self.state, self.sql, self.client)

    def tearDown(self):
        self.state.close()
        self.tmp.cleanup()

    async def test_query_followup_reset_and_stream_identity(self):
        await self.bridge.handle(frame())
        self.assertEqual(self.client.replies[0][1], self.client.replies[1][1])
        self.assertFalse(self.client.replies[0][3])
        self.assertTrue(self.client.replies[1][3])
        self.assertIn("业务员：测试员工", self.client.replies[-1][2])
        self.assertNotIn("PRIVATE SQL", self.client.replies[-1][2])
        await self.bridge.handle(frame("m2", text="只看青岛"))
        self.assertEqual(self.sql.calls[-1][1], 101)
        await self.bridge.handle(frame("m3", text="新建对话"))
        await self.bridge.handle(frame("m4"))
        self.assertIsNone(self.sql.calls[-1][1])

    async def test_dedup_survives_restart(self):
        await self.bridge.handle(frame())
        self.state.close()
        self.state = State(self.cfg.state_path, self.cfg.namespace)
        self.bridge.state = self.state
        await self.bridge.handle(frame())
        self.assertEqual(len(self.sql.calls), 1)
        await self.bridge.handle(frame("m2"))
        self.assertEqual(self.sql.calls[-1][1], 101)

    async def test_users_groups_and_direct_messages_are_isolated(self):
        for mid, user, group in [("1", "alice", None), ("2", "bob", None),
                                 ("3", "alice", "group1"), ("4", "bob", "group1"),
                                 ("5", "alice", "group2")]:
            await self.bridge.handle(frame(mid, user, group))
        self.assertTrue(all(chat is None for _, chat in self.sql.calls))

    async def test_deny_user_group_wrong_bot_and_malformed_identity(self):
        await self.bridge.handle(frame(user="outsider"))
        await self.bridge.handle(frame("m2", group="unknown"))
        await self.bridge.handle(frame("m3", aibotid="other-bot"))
        await self.bridge.handle(frame("m4", user=""))
        self.assertEqual(self.sql.calls, [])
        self.assertEqual(len(self.client.replies), 2)
        self.assertIn("`outsider`", self.client.replies[0][2])
        self.assertIn("WECOM_ALLOWED_USERS", self.client.replies[0][2])
        self.assertIn("当前群聊尚未开放", self.client.replies[1][2])

    async def test_identity_discovery_does_not_authorize_or_query(self):
        await self.bridge.handle(frame("id1", user="Real_User.42", text="我的ID"))
        self.assertIn("`Real_User.42`", self.client.replies[-1][2])
        await self.bridge.handle(frame("id2", user="Real_User.42", text="查看业绩"))
        self.assertIn("尚未加入", self.client.replies[-1][2])
        self.assertNotIn("Real_User.42", self.cfg.allowed_users)
        self.assertFalse(self.sql.calls)

    async def test_nontext_help_and_empty_do_not_query(self):
        for mid, text in [("m1", ""), ("m2", "帮助"), ("m3", "x" * 2001)]:
            await self.bridge.handle(frame(mid, text=text))
        await self.bridge.handle(frame("m4", msgtype="image"))
        self.assertFalse(self.sql.calls)
        self.assertTrue(all(r[3] for r in self.client.replies))

    async def test_concurrent_same_session_is_busy_and_no_duplicate_query(self):
        self.sql.gate = asyncio.Event()
        first = asyncio.create_task(self.bridge.handle(frame()))
        while not self.sql.calls:
            await asyncio.sleep(0)
        await self.bridge.handle(frame("m2"))
        await self.bridge.handle(frame())
        await self.bridge.handle(frame("m3", text="新建对话"))
        self.assertEqual(len(self.sql.calls), 1)
        self.assertIn("上一条", self.client.replies[-1][2])
        self.sql.gate.set()
        await first
        self.assertFalse(self.bridge.active)

    async def test_global_capacity(self):
        self.bridge.config = replace(self.cfg, max_concurrent=1)
        self.sql.gate = asyncio.Event()
        task = asyncio.create_task(self.bridge.handle(frame()))
        while not self.sql.calls:
            await asyncio.sleep(0)
        await self.bridge.handle(frame("m2", user="bob"))
        self.assertEqual(len(self.sql.calls), 1)
        self.assertIn("查询较多", self.client.replies[-1][2])
        self.sql.gate.set()
        await task

    async def test_timeout_is_safe_and_resets_session_without_retry(self):
        self.sql.error = TimeoutError("private-password-and-sql")
        with self.assertLogs("sqlbot.wecom") as logs:
            await self.bridge.handle(frame())
        self.assertEqual(len(self.sql.calls), 1)
        self.assertIsNone(self.state.get_chat(("single", "", "alice")))
        self.assertTrue(self.client.replies[-1][3])
        self.assertNotIn("private-password", repr(logs.output) + repr(self.client.replies))

    async def test_disconnect_cancels_query_and_invalidates_chat(self):
        self.sql.gate = asyncio.Event()
        task = asyncio.create_task(self.bridge.handle(frame()))
        while not self.sql.calls:
            await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertIsNone(self.state.get_chat(("single", "", "alice")))
        self.assertFalse(self.bridge.active)

    async def test_ack_failure_does_not_start_query(self):
        async def failure(*args):
            raise ConnectionError("secret")
        self.client.reply_stream = failure
        with self.assertLogs("sqlbot.wecom"):
            await self.bridge.handle(frame())
        self.assertFalse(self.sql.calls)
        self.assertFalse(self.bridge.active)


class UtilityTests(unittest.TestCase):
    def test_nested_connection_error_has_actionable_safe_message(self):
        import httpx
        error = ExceptionGroup("secret-group", [ExceptionGroup("secret-inner", [
            httpx.ConnectError("secret-url-password")])])
        message = error_message(error)
        self.assertIn("start-local.ps1", message)
        self.assertNotIn("secret", message)

    def test_login_and_resource_diagnostics(self):
        failure = MCPFailure("api_error")
        failure.operation = "access_token"
        self.assertIn("SQLBot 登录未通过", error_message(ExceptionGroup("errors", [failure])))
        self.assertIn("模型", error_message(MCPFailure("unavailable_model")))

    def test_http_timeout_and_unknown_diagnostics_hide_raw_details(self):
        import httpx
        request = httpx.Request("GET", "https://example.com/secret-token")
        error = httpx.HTTPStatusError("secret-body", request=request,
                                     response=httpx.Response(404, request=request))
        self.assertIn("404", error_message(error))
        for exc in [error, TimeoutError("secret-timeout"), RuntimeError("secret-error")]:
            self.assertNotIn("secret", error_message(exc))
        self.assertIn("超时", error_message(TimeoutError()))

    def test_mcp_envelopes_and_errors(self):
        def response(value, structured=False, error=False):
            return SimpleNamespace(isError=error, structuredContent=value if structured else None,
                content=[SimpleNamespace(type="text", text=json.dumps(value))])
        for structured in (True, False):
            self.assertEqual(unpack(response({"code": 0, "data": {"chat_id": 4}}, structured)), {"chat_id": 4})
            self.assertEqual(unpack(response(result(), structured)), result())
        for value, error in [({"code": 500, "msg": "secret"}, False), ({}, True)]:
            with self.assertRaises(MCPFailure) as ctx:
                unpack(response(value, error=error))
            self.assertNotIn("secret", str(ctx.exception))

    def test_result_limits_escape_and_no_sql(self):
        data = result()
        data["data"]["data"] *= 100
        data["data"]["data"][0]["person"] = "[click](https://example.com) @all <tag>"
        text = format_result(data)
        self.assertIn("100 条", text)
        self.assertIn("前 20 行", text)
        self.assertNotIn("[click]", text)
        self.assertNotIn("@all", text)
        self.assertNotIn("PRIVATE SQL", text)
        text = clip("中" * 10000)
        self.assertLessEqual(len(text.encode()), 12000)
        self.assertNotIn("\ufffd", text)

    def test_empty_result(self):
        data = result()
        data["data"]["data"] = []
        self.assertIn("未找到", format_result(data))

    def test_state_expiry_namespace_and_instance_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.db"
            state = State(path, "one", ttl=60)
            state.set_chat("alice", 4)
            with patch("integrations.wecom.state.time.time", return_value=99999999999):
                self.assertIsNone(state.get_chat("alice"))
            other = State(path, "two")
            self.assertIsNone(other.get_chat("alice"))
            other.close()
            state.close()
            with single_instance(path.with_suffix(".lock")):
                with self.assertRaises(RuntimeError):
                    with single_instance(path.with_suffix(".lock")):
                        pass
            with single_instance(path.with_suffix(".lock")):
                pass

    def test_config_defaults_and_validation(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", {}, clear=True):
            path = Path(directory) / ".env"
            path.write_text("WECOM_BOT_ID=b\nWECOM_BOT_SECRET=s\nWECOM_ALLOWED_USERS=alice,bob\n"
                            "SQLBOT_MCP_USERNAME=u\nSQLBOT_MCP_PASSWORD='p${LITERAL}'\n"
                            "SQLBOT_MCP_WORKSPACE_ID=1\nSQLBOT_MCP_DATASOURCE_ID=1\nSQLBOT_MCP_MODEL_ID=2\n")
            cfg = Config.load(path)
            self.assertEqual(cfg.password, "p${LITERAL}")
            self.assertNotIn(cfg.password, repr(cfg))
            self.assertEqual(cfg.allowed_users, frozenset({"alice", "bob"}))
            self.assertFalse(cfg.allowed_groups)
            with patch.dict("os.environ", {"WECOM_ALLOWED_USERS": "*"}):
                with self.assertRaises(ValueError):
                    Config.load(path)
            with patch.dict("os.environ", {"SQLBOT_MCP_URL": "http://example.com/mcp"}):
                with self.assertRaises(ValueError):
                    Config.load(path)
            with patch.dict("os.environ", {"WECOM_QUERY_TIMEOUT": "999"}):
                with self.assertRaises(ValueError):
                    Config.load(path)


if __name__ == "__main__":
    unittest.main()
