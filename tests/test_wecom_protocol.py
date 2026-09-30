"""Offline wire test: official WeCom SDK -> bridge -> real MCP client/server.

Only loopback sockets and fabricated data are used; no external services.
"""
import asyncio
import base64
import hashlib
import json
import logging
import socket
import sys
import tempfile
import unittest
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import uvicorn
from mcp.server.fastmcp import FastMCP
from websockets.asyncio.server import serve
from starlette.responses import Response
from starlette.routing import Route

from integrations.wecom.__main__ import QuietSDKLogger
from integrations.wecom.bot import Bridge
from integrations.wecom.config import ROOT
from integrations.wecom.mcp_client import SQLBot
from integrations.wecom.state import State
from test_wecom_bridge import config, frame, result

if (ROOT / ".tools/wecom-sdk").is_dir():
    sys.path.insert(0, str(ROOT / ".tools/wecom-sdk"))
from aibot import WSClient, WSClientOptions


class TestServer(uvicorn.Server):
    @contextmanager
    def capture_signals(self):
        yield


class ProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_sdk_stream_ack_mcp_sse_auth_and_duplicate_callback(self):
        await self.run_protocol()

    async def test_image_rejected_by_wecom_falls_back_to_text_without_requery(self):
        await self.run_protocol(reject_image=True)

    async def run_protocol(self, reject_image=False):
        for name in ("mcp", "httpx", "websockets", "asyncio"):
            logger = logging.getLogger(name)
            old_level = logger.level
            logger.setLevel(logging.ERROR)
            self.addCleanup(logger.setLevel, old_level)
        calls = []
        mcp = FastMCP("offline-sqlbot")

        def wrapped(value):
            return {"code": 0, "data": value}

        @mcp.tool()
        def access_token(username: str, password: str):
            self.assertEqual(username, "sqlbot-test")
            self.assertEqual(password, "password-test")
            return wrapped({"access_token": "fake-token"})

        @mcp.tool()
        def mcp_ws_list(token: str):
            self.assertEqual(token, "fake-token")
            return wrapped([{"id": 1}])

        @mcp.tool()
        def mcp_datasource_list(token: str, oid: str):
            self.assertEqual(oid, "1")
            return wrapped([{"id": 1}])

        @mcp.tool()
        def mcp_model_list(oid: str):
            return wrapped([{"id": 2}])

        @mcp.tool()
        def mcp_start(token: str, oid: str):
            calls.append("start")
            return wrapped({"chat_id": 42, "access_token": "fake-token"})

        @mcp.tool()
        def mcp_question(token: str, chat_id: int, question: str, datasource_id: int,
                         custom_model: str, stream: bool, return_img: bool, lang: str):
            self.assertEqual(token, "fake-token")
            self.assertEqual(chat_id, 42)
            self.assertEqual(datasource_id, 1)
            self.assertEqual(custom_model, "2")
            self.assertFalse(stream)
            self.assertTrue(return_img)
            calls.append("question")
            data = result()
            data["image_url"] = f"http://localhost:{port}/images/c_42_r_1.png"
            return wrapped(data)

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6n0AAAAAASUVORK5CYII=")
        async def chart_image(request):
            return Response(png, media_type="image/png")
        app = mcp.sse_app()
        app.routes.append(Route("/images/c_42_r_1.png", chart_image))
        server = TestServer(uvicorn.Config(app, log_level="critical", access_log=False))
        server_task = asyncio.create_task(server.serve(sockets=[sock]))
        sdk_client = None
        handlers = []
        seen = []
        finished = asyncio.Event()
        temp = tempfile.TemporaryDirectory()
        state = None
        try:
            async with asyncio.timeout(10):
                while not server.started:
                    if server_task.done():
                        server_task.result()
                    await asyncio.sleep(0.01)
            cfg = replace(config(Path(temp.name) / "state.db"), mcp_url=f"http://127.0.0.1:{port}/sse")
            sqlbot = SQLBot(cfg)
            self.assertEqual(await sqlbot.check(), 6)
            self.assertFalse(calls, "preflight must not create chats or query")
            state = State(cfg.state_path, cfg.namespace)

            async def fake_wecom(ws):
                async for raw in ws:
                    item = json.loads(raw)
                    seen.append(item)
                    rejected = reject_image and item.get("body", {}).get("msgtype") == "image"
                    ack = {"headers": item["headers"], "errcode": 400 if rejected else 0}
                    if item["cmd"] == "aibot_upload_media_init":
                        ack["body"] = {"upload_id": "wire-upload"}
                    elif item["cmd"] == "aibot_upload_media_finish":
                        ack["body"] = {"media_id": "wire-media"}
                    await ws.send(json.dumps(ack))
                    if item["cmd"] == "aibot_subscribe":
                        self.assertEqual(item["body"], {"bot_id": "bot-test", "secret": "secret-test"})
                        await ws.send(json.dumps(frame()))
                        await ws.send(json.dumps(frame()))
                    elif item["cmd"] == "aibot_respond_msg" and item["body"].get("stream", {}).get("finish"):
                        finished.set()

            async with serve(fake_wecom, "127.0.0.1", 0) as ws_server:
                ws_port = ws_server.sockets[0].getsockname()[1]
                sdk_client = WSClient(WSClientOptions(
                    bot_id=cfg.bot_id, secret=cfg.bot_secret, max_reconnect_attempts=0,
                    ws_url=f"ws://127.0.0.1:{ws_port}", logger=QuietSDKLogger()))
                bridge = Bridge(cfg, state, sqlbot, sdk_client)

                def receive(item):
                    handlers.append(asyncio.create_task(bridge.handle(item)))

                sdk_client.on("message", receive)
                sdk_client.on("error", lambda exc: None)
                # Production SDK always uses TLS. Only the local fake socket disables TLS.
                with patch("aibot.ws._SSL_CONTEXT", None):
                    await sdk_client.connect()
                    await asyncio.wait_for(finished.wait(), timeout=20)
                    await asyncio.gather(*handlers)
                    sdk_client.disconnect()
                    await asyncio.sleep(0.05)
            self.assertEqual(calls, ["start", "question"])
            replies = [x for x in seen if x["cmd"] == "aibot_respond_msg"]
            self.assertEqual(len(replies), 4)
            self.assertEqual(replies[0]["headers"]["req_id"], "req-m1")
            self.assertEqual(replies[0]["body"]["stream"]["id"], replies[1]["body"]["stream"]["id"])
            self.assertFalse(replies[0]["body"]["stream"]["finish"])
            self.assertTrue(replies[-1]["body"]["stream"]["finish"])
            self.assertIn("测试员工", replies[-1]["body"]["stream"]["content"])
            self.assertEqual(replies[2]["body"], {"msgtype": "image", "image": {"media_id": "wire-media"}})
            self.assertEqual(replies[2]["headers"]["req_id"], "req-m1")
            uploads = [x for x in seen if x["cmd"].startswith("aibot_upload_media_")]
            self.assertEqual([x["cmd"] for x in uploads], ["aibot_upload_media_init", "aibot_upload_media_chunk", "aibot_upload_media_finish"])
            self.assertEqual(uploads[0]["body"]["total_size"], len(png))
            self.assertEqual(uploads[0]["body"]["total_chunks"], 1)
            self.assertEqual(uploads[0]["body"]["md5"], hashlib.md5(png).hexdigest())
            self.assertEqual(uploads[1]["body"]["chunk_index"], 0)
            self.assertEqual(uploads[1]["body"]["upload_id"], "wire-upload")
            self.assertEqual(base64.b64decode(uploads[1]["body"]["base64_data"]), png)
            self.assertEqual(len({x["headers"]["req_id"] for x in uploads}), 3)
            self.assertTrue(all(x["headers"]["req_id"] != "req-m1" for x in uploads))
            self.assertNotIn("msg_item", replies[1]["body"]["stream"])
            if reject_image:
                self.assertNotIn("msg_item", replies[-1]["body"]["stream"])
                self.assertIn("图表发送未完成", replies[-1]["body"]["stream"]["content"])
            self.assertEqual(state.get_chat(("single", "", "alice")), 42)
        finally:
            if sdk_client is not None:
                sdk_client.disconnect()
            for task in handlers:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*handlers, return_exceptions=True)
            server.should_exit = True
            await asyncio.wait_for(server_task, timeout=10)
            sock.close()
            if state is not None:
                state.close()
            temp.cleanup()


if __name__ == "__main__":
    unittest.main()
