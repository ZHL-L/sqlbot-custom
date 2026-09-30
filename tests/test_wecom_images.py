import base64
import hashlib
from dataclasses import replace
from unittest.mock import AsyncMock, patch
import unittest

import httpx

from integrations.wecom.images import fetch_image_item, image_endpoint, image_item, upload_image, CHUNK_BYTES
import test_wecom_bridge as fixtures
from test_wecom_bridge import frame, result

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl6n0AAAAAASUVORK5CYII=")
URL = "http://localhost:8001/images/c_42_r_1.png"
MCP = "http://127.0.0.1:8001/mcp"


class DownloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_encodes_bytes_and_checksum_without_sending_credentials(self):
        def handler(request):
            self.assertEqual(str(request.url), URL.replace("localhost", "127.0.0.1"))
            self.assertNotIn("authorization", request.headers)
            return httpx.Response(200, content=PNG)
        item = await fetch_image_item(URL, MCP, transport=httpx.MockTransport(handler))
        self.assertEqual(item["msgtype"], "image")
        self.assertEqual(base64.b64decode(item["image"]["base64"]), PNG)
        self.assertEqual(item["image"]["md5"], hashlib.md5(PNG).hexdigest())

    async def test_rejects_other_hosts_paths_credentials_and_redirects(self):
        for url in ["http://example.com/images/c_42_r_1.png", "http://localhost:8000/images/c_42_r_1.png",
                    "file:///private.png", "http://127.0.0.1:8001/.env", URL + "?token=secret",
                    URL + "#fragment", URL.replace("localhost", "user:pass@localhost"),
                    URL.replace("c_42_r_1.png", "%2e%2e/private.png")]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                image_endpoint(url, MCP)
        requests = []
        def redirect(request):
            requests.append(request)
            return httpx.Response(302, headers={"location": "http://example.com/private"})
        with self.assertRaises(httpx.HTTPStatusError):
            await fetch_image_item(URL, MCP, transport=httpx.MockTransport(redirect))
        self.assertEqual(len(requests), 1)

    async def test_rejects_errors_html_and_oversize_images(self):
        for response, exc in [(httpx.Response(404), httpx.HTTPStatusError),
                              (httpx.Response(200, content=b'<html>error</html>'), ValueError),
                              (httpx.Response(200, headers={"content-length": "999999999"}), ValueError)]:
            with self.subTest(status=response.status_code), self.assertRaises(exc):
                await fetch_image_item(URL, MCP, transport=httpx.MockTransport(lambda _: response))
        with patch("integrations.wecom.images.MAX_IMAGE_BYTES", 4), self.assertRaises(ValueError):
            await fetch_image_item(URL, MCP, transport=httpx.MockTransport(
                lambda _: httpx.Response(200, content=PNG, headers={"content-length": "1"})))


class ImageReplyTests(unittest.IsolatedAsyncioTestCase):
    setUp = fixtures.BridgeTests.setUp
    tearDown = fixtures.BridgeTests.tearDown

    async def test_image_diagnostic_uses_bundled_chart_without_query(self):
        await self.bridge.handle(frame(text="测试图片"))
        self.assertFalse(self.sql.calls)
        self.assertEqual(len(self.client.replies), 2)
        self.assertTrue(self.client.replies[-1][3])
        self.assertFalse(self.client.replies[0][3])
        chunk = self.client.media_calls[1][1]["base64_data"]
        self.assertTrue(base64.b64decode(chunk).startswith(b"\x89PNG"))
        self.assertEqual(self.client.media_calls[-1][1], {"msgtype": "image", "image": {"media_id": "media-test"}})
        self.assertIn("虚构数据", self.client.replies[-1][2])

    async def test_unauthorized_member_cannot_trigger_image_diagnostic(self):
        await self.bridge.handle(frame(user="outsider", text="测试图片"))
        self.assertFalse(self.sql.calls)
        self.assertEqual(self.client.attachments, [None])

    async def test_image_rejection_logs_numeric_code_without_private_message(self):
        original_reply = self.client.reply
        async def reject_image(frame, body, cmd=None):
            if body.get("msgtype") == "image":
                raise RuntimeError("Reply ack error: errcode=40008, errmsg=private-secret-content")
            return await original_reply(frame, body, cmd)
        self.client.reply = reject_image
        with self.assertLogs("sqlbot.wecom") as logs:
            await self.bridge.handle(frame(text="测试图片"))
        self.assertIn("40008", str(logs.output))
        self.assertIn("40008", self.client.replies[-1][2])
        self.assertNotIn("private-secret", str(logs.output) + str(self.client.replies))
        self.assertFalse(self.sql.calls)

    async def test_image_is_sent_as_separate_media_message(self):
        data = result()
        data["image_url"] = URL
        self.sql.question = AsyncMock(return_value=data)
        item = image_item(PNG)
        with patch("integrations.wecom.bot.fetch_image_item", AsyncMock(return_value=item)):
            await self.bridge.handle(frame())
        self.assertEqual(len(self.client.replies), 3)
        self.assertEqual(self.client.attachments, [None, None, None])
        self.assertEqual(self.client.media_calls[-1][0]["headers"], frame()["headers"])
        self.assertEqual(self.client.media_calls[-1][1]["msgtype"], "image")
        self.assertTrue(self.client.replies[-1][3])

    async def test_multichunk_upload_preserves_bytes_order_checksum_and_unique_ids(self):
        raw = PNG + b"x" * CHUNK_BYTES * 2
        self.assertEqual(await upload_image(self.client, image_item(raw)), "media-test")
        calls = self.client.media_calls
        self.assertEqual(calls[0][1]["total_chunks"], 3)
        self.assertEqual(calls[0][1]["total_size"], len(raw))
        self.assertEqual(calls[0][1]["md5"], hashlib.md5(raw).hexdigest())
        chunks = [body for _, body, cmd in calls if cmd == "aibot_upload_media_chunk"]
        self.assertEqual([x["chunk_index"] for x in chunks], [0, 1, 2])
        self.assertEqual(b"".join(base64.b64decode(x["base64_data"]) for x in chunks), raw)
        self.assertEqual(len({f["headers"]["req_id"] for f, _, _ in calls}), len(calls))

    async def test_upload_errors_keep_text_and_do_not_send_image_or_repeat_query(self):
        for stage in ("init", "chunk", "finish"):
            original = fixtures.Client()
            async def reject(frame, body, cmd=None):
                if cmd == "aibot_upload_media_" + stage:
                    return {"errcode": 40008, "errmsg": "private-secret-content"}
                return await original.reply(frame, body, cmd)
            self.client.reply = reject
            with self.assertLogs("sqlbot.wecom"):
                await self.bridge.handle(frame(mid=stage, text="测试图片"))
            self.assertIn("图表发送未完成", self.client.replies[-1][2])
            self.assertIn("40008", self.client.replies[-1][2])
            self.assertFalse(any(b.get("msgtype") == "image" for _, b, _ in original.media_calls))
            self.assertFalse(self.sql.calls)

    async def test_missing_upload_identifiers_fail_without_leaking_response(self):
        for stage in ("init", "finish"):
            original = fixtures.Client()
            async def missing(frame, body, cmd=None):
                if cmd == "aibot_upload_media_" + stage:
                    return {"errcode": 0, "body": {"private": "secret"}}
                return await original.reply(frame, body, cmd)
            self.client.reply = missing
            with self.assertRaisesRegex(ValueError, "missing_(upload|media)_id"):
                await upload_image(self.client, image_item(PNG))

    async def test_failed_download_keeps_text_and_chat(self):
        data = result()
        data["image_url"] = URL
        key = ("single", "", "alice")
        self.state.set_chat(key, 42)
        self.sql.question = AsyncMock(return_value=data)
        with patch("integrations.wecom.bot.fetch_image_item", AsyncMock(side_effect=ValueError("private-url"))):
            with self.assertLogs("sqlbot.wecom") as logs:
                await self.bridge.handle(frame())
        self.assertIn("测试员工", self.client.replies[-1][2])
        self.assertIn("图片暂时不可用", self.client.replies[-1][2])
        self.assertEqual(self.state.get_chat(key), 42)
        self.assertEqual(self.sql.question.await_count, 1)
        self.assertNotIn("private-url", str(logs.output))

    async def test_table_and_disabled_images_skip_download(self):
        for enabled, with_url in [(True, False), (False, True)]:
            data = result()
            data["chart"]["type"] = "table"
            if with_url:
                data["image_url"] = URL
            self.bridge.config = replace(self.cfg, return_images=enabled)
            with patch("integrations.wecom.bot.fetch_image_item", AsyncMock()) as fetch:
                await self.bridge.finish_result(frame(), "stream", data)
                fetch.assert_not_awaited()
            self.assertIn("测试员工", self.client.replies[-1][2])
            self.assertNotIn("未生成", self.client.replies[-1][2])
