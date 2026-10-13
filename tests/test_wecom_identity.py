import asyncio
import json
import tempfile
import unittest
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import httpx

from integrations.wecom.bot import Bridge
from integrations.wecom.config import Config
from integrations.wecom.identity import IdentityError, IdentityResolver
from integrations.wecom.state import State
from test_wecom_bridge import Client, FakeSQLBot, config, frame


class IdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = replace(config(Path("unused.db")), identity_mode="directory",
                           corp_id="test-corp", app_secret="app-secret-private")
        self.calls = []
        self.response = {"errcode": 0, "userid_list": [
            {"open_userid": "encrypted-alice", "userid": "alice"}]}
        self.resolver = IdentityResolver(self.cfg, transport=httpx.MockTransport(self.api))

    def api(self, request):
        self.calls.append(request)
        if request.url.path.endswith("gettoken"):
            return httpx.Response(200, json={"access_token": "token-private", "expires_in": 7200})
        return httpx.Response(200, json=self.response)

    async def test_official_contract_caches_and_concurrent_requests(self):
        users = await asyncio.gather(*(self.resolver.resolve("encrypted-alice") for _ in range(8)))
        self.assertEqual(users, ["alice"] * 8)
        self.assertEqual(len(self.calls), 2)
        token, conversion = self.calls
        self.assertEqual(token.url.params["corpid"], "test-corp")
        self.assertEqual(token.url.params["corpsecret"], "app-secret-private")
        self.assertEqual(conversion.method, "POST")
        self.assertEqual(str(conversion.url.copy_with(query=None)),
                         "https://qyapi.weixin.qq.com/cgi-bin/batch/openuserid_to_userid")
        self.assertEqual(conversion.url.params["access_token"], "token-private")
        self.assertEqual(json.loads(conversion.content), {"open_userid_list": ["encrypted-alice"]})

    async def test_expiry_revalidates_identity_and_token(self):
        with patch("integrations.wecom.identity.time.monotonic", return_value=10):
            await self.resolver.resolve("encrypted-alice")
        with patch("integrations.wecom.identity.time.monotonic", return_value=311):
            await self.resolver.resolve("encrypted-alice")
        self.assertEqual(len(self.calls), 3)
        with patch("integrations.wecom.identity.time.monotonic", return_value=8000):
            await self.resolver.resolve("encrypted-alice")
        self.assertEqual(len(self.calls), 5)

    async def test_only_exact_unambiguous_success_can_authorize(self):
        for value in [[], {"errcode": 48002, "errmsg": "private details"},
                      {"userid_list": []}, {"userid_list": [{"open_userid": "other", "userid": "alice"}]},
                      {"userid_list": [{"open_userid": "encrypted-alice", "userid": 42}]},
                      {"userid_list": self.response["userid_list"] * 2},
                      {**self.response, "invalid_open_userid_list": ["encrypted-alice"]}]:
            self.response = value
            with self.assertRaises(IdentityError) as caught:
                await self.resolver.resolve("encrypted-alice")
            self.assertNotIn("private", str(caught.exception))
            self.assertFalse(self.resolver._users)

    async def test_expired_token_refreshes_once_and_no_fallback(self):
        self.response = {"errcode": 42001, "errmsg": "token-private"}
        with self.assertRaises(IdentityError):
            await self.resolver.resolve("alice")
        self.assertEqual(len(self.calls), 4)
        self.assertFalse(self.resolver._users)

    async def test_expired_token_retry_can_succeed(self):
        def api(request):
            if request.url.path.endswith("openuserid_to_userid") and len(self.calls) == 1:
                self.calls.append(request)
                return httpx.Response(200, json={"errcode": 40014})
            return self.api(request)
        resolver = IdentityResolver(self.cfg, transport=httpx.MockTransport(api))
        self.assertEqual(await resolver.resolve("encrypted-alice"), "alice")
        self.assertEqual(len(self.calls), 4)

    async def test_network_failure_hides_credentials_and_never_follows_redirect(self):
        for outcome in ("error", "redirect", "invalid-json"):
            def api(request):
                if outcome == "error":
                    raise httpx.ConnectError("app-secret-private " + str(request.url))
                if outcome == "redirect":
                    return httpx.Response(302, headers={"Location": "https://example.com"})
                return httpx.Response(200, text="token-private")
            resolver = IdentityResolver(self.cfg, transport=httpx.MockTransport(api))
            with self.assertRaises(IdentityError) as caught:
                await resolver.resolve("encrypted-alice")
            self.assertNotIn("private", str(caught.exception))
            self.assertNotIn("https", str(caught.exception))

    async def test_callback_mode_uses_original_id_without_network(self):
        resolver = IdentityResolver(replace(self.cfg, identity_mode="callback"),
                                    transport=httpx.MockTransport(self.api))
        self.assertEqual(await resolver.resolve("emilly.yu"), "emilly.yu")
        self.assertEqual(self.calls, [])

    async def test_bridge_matches_directory_identity_keeps_original_reply_route(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = replace(self.cfg, state_path=Path(directory) / "state.db")
            state = State(cfg.state_path, cfg.namespace)
            self.addCleanup(state.close)
            client, sql = Client(), FakeSQLBot()
            bridge = Bridge(cfg, state, sql, client, identity=self.resolver)
            message = frame(user="encrypted-alice")
            await bridge.handle(message)
            self.assertEqual(len(sql.calls), 1)
            self.assertIsNotNone(state.get_chat(("single", "", "alice")))
            self.assertIsNone(state.get_chat(("single", "", "encrypted-alice")))
            self.assertTrue(all(reply[0] is message for reply in client.replies))
            self.assertEqual(message["body"]["from"]["userid"], "encrypted-alice")
            await bridge.handle(frame("id", user="encrypted-alice", text="我的ID"))
            self.assertIn("`alice`", client.replies[-1][2])
            # A cached successful conversion must still pass the current allowlist.
            bridge.config = replace(cfg, allowed_users=frozenset({"bob"}))
            await bridge.handle(frame("removed", user="encrypted-alice"))
            self.assertEqual(len(sql.calls), 1)
            self.assertIn("尚未加入", client.replies[-1][2])
            state.close()

    async def test_bridge_conversion_failure_cannot_use_raw_allowlist(self):
        with tempfile.TemporaryDirectory() as directory:
            cfg = replace(self.cfg, allowed_users=frozenset({"encrypted-alice"}),
                          state_path=Path(directory) / "state.db")
            state = State(cfg.state_path, cfg.namespace)
            client, sql = Client(), FakeSQLBot()
            bridge = Bridge(cfg, state, sql, client, identity=self.resolver)
            self.response = {"errcode": 0, "userid_list": [],
                             "invalid_open_userid_list": ["encrypted-alice"]}
            with self.assertLogs("sqlbot.wecom") as logs:
                await bridge.handle(frame(user="encrypted-alice"))
            self.assertEqual(sql.calls, [])
            self.assertIn("身份核验未完成", client.replies[-1][2])
            self.assertNotIn("private", str(logs.output))
            state.close()

    async def test_trusted_ip_failure_is_actionable_without_exposing_api_details(self):
        with tempfile.TemporaryDirectory() as directory, closing(State(
                Path(directory) / "state.db", self.cfg.namespace)) as state:
            cfg = replace(self.cfg, state_path=Path(directory) / "state.db")
            client, sql = Client(), FakeSQLBot()
            bridge = Bridge(cfg, state, sql, client, identity=self.resolver)
            self.response = {"errcode": 60020, "errmsg": "token-private app-secret-private"}
            with self.assertLogs("sqlbot.wecom", level="INFO") as logs:
                await bridge.handle(frame(user="encrypted-alice"))
            self.assertEqual(sql.calls, [])
            self.assertIn("企业可信 IP", client.replies[-1][2])
            self.assertIn("60020", client.replies[-1][2])
            self.assertIn("message_received", str(logs.output))
            self.assertNotIn("query_started", str(logs.output))
            self.assertNotIn("private", str(logs.output) + str(client.replies))

    def test_configuration_required_secrets_hidden_and_context_isolation(self):
        values = {"WECOM_BOT_ID": "bot", "WECOM_BOT_SECRET": "secret", "WECOM_ALLOWED_USERS": "alice",
                  "SQLBOT_MCP_USERNAME": "u", "SQLBOT_MCP_PASSWORD": "p", "SQLBOT_MCP_WORKSPACE_ID": "1",
                  "SQLBOT_MCP_DATASOURCE_ID": "1", "SQLBOT_MCP_MODEL_ID": "2"}
        with tempfile.TemporaryDirectory() as directory, patch.dict("os.environ", values, clear=True):
            path = Path(directory) / "empty.env"
            path.write_text("")
            old = Config.load(path)
            self.assertEqual(old.identity_mode, "callback")
            with patch.dict("os.environ", {"WECOM_IDENTITY_MODE": "directory"}):
                with self.assertRaisesRegex(ValueError, "WECOM_APP_SECRET"):
                    Config.load(path)
                with patch.dict("os.environ", {"WECOM_CORP_ID": "corp", "WECOM_APP_SECRET": "secret-private"}):
                    new = Config.load(path)
                    self.assertNotIn("secret-private", repr(new))
                    self.assertNotEqual(old.namespace, new.namespace)
                    self.assertNotEqual(new.namespace, replace(new, corp_id="other").namespace)
            with patch.dict("os.environ", {"WECOM_IDENTITY_MODE": "auto"}):
                with self.assertRaisesRegex(ValueError, "WECOM_IDENTITY_MODE"):
                    Config.load(path)


if __name__ == "__main__":
    unittest.main()
