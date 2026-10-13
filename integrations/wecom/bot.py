import asyncio
import base64
import logging
import re
import uuid
from pathlib import Path

from .formatting import format_result
from .images import checked_reply, fetch_image_item, image_item, upload_image
from .identity import IdentityError, IdentityResolver, identity_hint
from .sales import SalesPermissionDenied, SalesNotice

LOG = logging.getLogger("sqlbot.wecom")
HELP = "请直接发送数据问题。发送“新建对话”开始独立查询，发送“帮助”查看说明，发送“我的ID”查看当前成员标识。"


def reply_error_code(error):
    # The SDK embeds errcode and a free-form errmsg in RuntimeError. Log only code.
    match = re.search(r"\berrcode=(-?\d+)\b", str(error))
    return match.group(1) if match else "unknown"


def identity_text(user, group):
    # Display the resolved member ID, without changing case/punctuation.
    # Backticks/newlines are excluded so an ID cannot introduce Markdown content.
    def quoted(value):
        return "`" + str(value).replace("`", "").replace("\r", "").replace("\n", "")[:200] + "`"

    text = "你的企微成员 userid：" + quoted(user)
    if group:
        text += "\n当前群聊 chatid：" + quoted(group)
    return text


class Bridge:
    def __init__(self, config, state, sqlbot, client, *, identity=None):
        self.config, self.state, self.sqlbot, self.client = config, state, sqlbot, client
        self.identity = identity if identity is not None else IdentityResolver(config)
        self.active = set()

    async def reply(self, frame, stream_id, text, finish=True, msg_item=None):
        async with asyncio.timeout(8):
            kwargs = {"msg_item": msg_item} if msg_item else {}
            ack = await self.client.reply_stream(frame, stream_id, text, finish, **kwargs)
            if isinstance(ack, dict) and ack.get("errcode", 0) != 0:
                raise RuntimeError(f"errcode={int(ack['errcode'])}")

    async def send_image_result(self, frame, stream_id, text, item):
        try:
            media_id = await upload_image(self.client, item)
            LOG.info("chart_upload_complete reference=%s", stream_id)
            await checked_reply(self.client, frame,
                {"msgtype": "image", "image": {"media_id": media_id}})
            LOG.info("chart_media_reply_ack reference=%s", stream_id)
        except Exception as exc:
            code = reply_error_code(exc)
            LOG.warning("chart_reply_failed reference=%s type=%s errcode=%s", stream_id, type(exc).__name__, code)
            # Retry only delivery of the existing text, never the database query.
            note = "\n\n图表发送未完成，以上为查询数据。"
            if code != "unknown":
                note += f"（企微返回码：{code}）"
            text += note
        # Finalize the text only once, also when image delivery failed.
        await self.reply(frame, stream_id, text)

    async def finish_result(self, frame, stream_id, result):
        text = format_result(result)
        if self.config.sales_access and self.config.return_images and result.get("image_base64"):
            encoded = result["image_base64"]
            if not isinstance(encoded, str) or len(encoded) > 14 * 1024 * 1024:
                raise ValueError("invalid_private_image_size")
            item = image_item(base64.b64decode(encoded, validate=True))
            await self.reply(frame, stream_id, text + "\n\n正在发送图表……", False)
            await self.send_image_result(frame, stream_id, text, item)
            return
        image_url = result.get("image_url") if self.config.return_images else None
        if not image_url:
            chart_type = (result.get("chart") or {}).get("type")
            if self.config.return_images and chart_type and chart_type != "table":
                text += "\n\n本次未生成图表图片，以上为查询数据。"
            await self.reply(frame, stream_id, text)
            return
        # Deliver the useful data before waiting for the optional attachment.
        await self.reply(frame, stream_id, text + "\n\n正在加载图表……", False)
        try:
            item = await fetch_image_item(image_url, self.config.mcp_url)
        except Exception as exc:
            LOG.warning("chart_download_failed reference=%s type=%s", stream_id, type(exc).__name__)
            await self.reply(frame, stream_id, text + "\n\n图表图片暂时不可用，以上查询数据不受影响。")
            return
        await self.send_image_result(frame, stream_id, text, item)

    async def handle(self, frame):
        stream_id = uuid.uuid4().hex
        key = None
        acquired = False
        query = None
        stage = "receive"
        try:
            body = frame.get("body") or {}
            user = (body.get("from") or {}).get("userid")
            kind = body.get("chattype")
            msgid = body.get("msgid")
            if (frame.get("cmd") != "aibot_msg_callback" or not msgid or not user
                    or not (frame.get("headers") or {}).get("req_id")
                    or body.get("aibotid") != self.config.bot_id
                    or kind not in ("single", "group")):
                return
            group = body.get("chatid") if kind == "group" else ""
            if kind == "group" and not group:
                return
            if not self.state.claim(msgid):
                return
            LOG.info("message_received reference=%s channel=%s", stream_id, kind)
            stage = "identity"
            try:
                user = await self.identity.resolve(user)
            except IdentityError as exc:
                LOG.warning("identity_failed reference=%s reason=%s errcode=%s hint=%s",
                            stream_id, exc.reason, exc.code, identity_hint(exc))
                await self.reply(frame, stream_id,
                    "成员身份核验未完成，本次没有查询数据。" + identity_hint(exc)
                    + (f"\n企微错误码：{exc.code}" if exc.code is not None else "")
                    + f"\n排查编号：{stream_id[:12]}")
                return
            LOG.info("identity_complete reference=%s", stream_id)
            stage = "command"
            question = ((body.get("text") or {}).get("content", "").strip()
                        if body.get("msgtype") == "text" else "")
            if question in ("我的ID", "我的id", "/whoami"):
                await self.reply(frame, stream_id, identity_text(user, group))
                return
            if not self.config.sales_access and user not in self.config.allowed_users:
                await self.reply(frame, stream_id,
                    "当前成员尚未加入机器人的测试名单。\n" + identity_text(user, group)
                    + "\n请管理员将此 userid 加入 WECOM_ALLOWED_USERS，重启机器人接入程序后再试。")
                return
            if self.config.sales_access and kind == "group":
                await self.reply(frame, stream_id, "组织权限模式请单聊机器人查询，避免将你的授权数据展示给其他群成员。")
                return
            if kind == "group" and group not in self.config.allowed_groups:
                await self.reply(frame, stream_id,
                    "你的成员账号已获准，但当前群聊尚未开放。请先单聊机器人测试。\n"
                    + identity_text(user, group))
                return
            key = (kind, group, user)
            if body.get("msgtype") != "text":
                await self.reply(frame, stream_id, "目前支持文字提问。" + HELP)
                return
            if not question or question in ("帮助", "/help"):
                await self.reply(frame, stream_id, HELP)
                return
            if question in ("测试图片", "/image-test"):
                if self.config.sales_access:
                    authorization = await self.sqlbot.check_sales_access(user)
                    if not isinstance(authorization, dict) or not authorization.get('authorized'):
                        raise SalesPermissionDenied('sales_access_denied')
                await self.reply(frame, stream_id, "正在上传测试图片……", False)
                raw = (Path(__file__).parent / "assets" / "chart-check.png").read_bytes()
                await self.send_image_result(frame, stream_id,
                    "图片发送测试：应显示一张包含“测试甲、测试乙、测试丙”的图表，使用虚构数据，不查询金蝶。",
                    image_item(raw))
                return
            if key in self.active:
                await self.reply(frame, stream_id, "上一条问题正在查询，请等结果返回后再提问。")
                return
            if question in ("新建对话", "重置会话", "/reset"):
                self.state.reset(key)
                await self.reply(frame, stream_id, "已新建对话，请发送新的问题。")
                return
            if len(question) > 2000:
                await self.reply(frame, stream_id, "问题过长，请精简到 2000 字以内。")
                return
            if len(self.active) >= self.config.max_concurrent:
                await self.reply(frame, stream_id, "当前查询较多，请稍后重新发送问题。")
                return
            self.active.add(key)
            acquired = True
            stage = "acknowledge"
            await self.reply(frame, stream_id, "已收到，正在查询数据……", False)
            stage = "mcp_query"
            LOG.info("query_started reference=%s chat_id=%s", stream_id, self.state.get_chat(key))
            query = asyncio.create_task(self.sqlbot.question(
                question, self.state.get_chat(key), lambda cid: self.state.set_chat(key, cid),
                **({"userid": user} if self.config.sales_access else {})))
            while True:
                done, _ = await asyncio.wait({query}, timeout=15)
                if done:
                    result = query.result()
                    break
                await self.reply(frame, stream_id, "正在查询数据，请稍候……", False)
            LOG.info("query_result_received reference=%s chat_id=%s", stream_id, self.state.get_chat(key))
            stage = "reply"
            await self.finish_result(frame, stream_id, result)
            LOG.info("query_complete reference=%s", stream_id)
        except SalesNotice as exc:
            if acquired and exc.code in ('sales_access_denied', 'sales_scope_changed'):
                self.state.reset(key)
            LOG.info('query_notice reference=%s code=%s', stream_id, exc.code)
            await self.reply(frame, stream_id, exc.text)
        except asyncio.CancelledError:
            if acquired:
                self.state.reset(key)
            raise
        except Exception as exc:
            if acquired:
                # An interrupted backend query may continue; don't reuse its context.
                self.state.reset(key)
            LOG.warning("request_failed reference=%s stage=%s type=%s", stream_id, stage, type(exc).__name__)
            try:
                await self.reply(frame, stream_id,
                    "这次查询暂未完成，可能是连接中断或服务暂时繁忙。请稍后重新发送问题。"
                    f"\n如果仍然失败，请将此编号提供给管理员：{stream_id[:12]}")
            except Exception:
                LOG.warning("reply_failed reference=%s", stream_id)
        finally:
            if query is not None and not query.done():
                query.cancel()
                await asyncio.gather(query, return_exceptions=True)
            if acquired:
                self.active.discard(key)
