import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta

from mcp import ClientSession
from mcp.client.sse import sse_client
from .sales import SalesPermissionDenied, SalesQueryNotice, signed_arguments


class MCPFailure(Exception):
    """Safe diagnostic code; never include server response text or credentials."""


def unpack(result):
    if result.isError:
        raise MCPFailure("tool_error")
    value = getattr(result, "structuredContent", None)
    if value is None:
        text = "\n".join(c.text for c in result.content if c.type == "text")
        try:
            value = json.loads(text)
        except (ValueError, TypeError):
            raise MCPFailure("invalid_json") from None
    if isinstance(value, dict) and "code" in value:
        if str(value["code"]) not in ("0", "200"):
            raise MCPFailure("api_error")
        value = value.get("data")
    return value


class SQLBot:
    def __init__(self, config):
        self.config = config

    @asynccontextmanager
    async def session(self):
        # Each question owns its SSE context in one task (AnyIO cancellation scope).
        async with sse_client(self.config.mcp_url, timeout=10,
                              sse_read_timeout=self.config.timeout + 15) as streams:
            async with ClientSession(*streams) as session:
                await session.initialize()
                yield session

    async def call(self, session, name, arguments):
        try:
            return unpack(await session.call_tool(name, arguments,
                          read_timeout_seconds=timedelta(seconds=self.config.timeout)))
        except MCPFailure as exc:
            exc.operation = name
            raise

    async def login(self, session):
        value = await self.call(session, "access_token", {
            "username": self.config.username, "password": self.config.password})
        if not isinstance(value, dict) or not value.get("access_token"):
            raise MCPFailure("missing_token")
        return value["access_token"]

    async def check(self):
        async with asyncio.timeout(30):
            async with self.session() as session:
                tools = {t.name for t in (await session.list_tools()).tools}
                required = {"access_token", "mcp_start", "mcp_question", "mcp_ws_list",
                            "mcp_datasource_list", "mcp_model_list"}
                if self.config.sales_access:
                    required |= {"mcp_wecom_scope", "mcp_wecom_question"}
                if not required <= tools:
                    raise MCPFailure("missing_tools")
                token = await self.login(session)
                workspaces = await self.call(session, "mcp_ws_list", {"token": token})
                sources = await self.call(session, "mcp_datasource_list",
                                          {"token": token, "oid": self.config.workspace})
                models = await self.call(session, "mcp_model_list", {"oid": self.config.workspace})
                for values, target, code in [(workspaces, self.config.workspace, "workspace"),
                                            (sources, self.config.datasource, "datasource"),
                                            (models, self.config.model, "model")]:
                    if not isinstance(values, list) or not any(str(v.get("id")) == str(target) for v in values):
                        raise MCPFailure("unavailable_" + code)
                return len(tools)

    async def check_sales_access(self, userid):
        async with asyncio.timeout(30):
            async with self.session() as session:
                token = await self.login(session)
                return await self.call(session, "mcp_wecom_scope",
                    signed_arguments(self.config, token, userid, "scope"))

    async def question(self, question, chat_id, on_chat, *, userid=None):
        if self.config.sales_access:
            # Interpret denials after closing the AnyIO SSE context; raising
            # inside it wraps the domain error in ExceptionGroup.
            result = await self._scoped_question(question, chat_id, userid)
            if isinstance(result, dict) and result.get('success') is not True:
                code = result.get('error')
                if code in ('sales_access_denied', 'sales_scope_changed', 'sales_org_denied',
                            'sales_employee_denied', 'sales_employee_ambiguous',
                            'sales_query_unsupported', 'sales_query_failed', 'sales_model_unavailable'):
                    if result.get('chat_id'):
                        on_chat(int(result['chat_id']))
                    error = SalesQueryNotice if code in ('sales_query_unsupported', 'sales_query_failed', 'sales_employee_ambiguous', 'sales_model_unavailable') else SalesPermissionDenied
                    raise error(code, result.get('notice'))
            if not isinstance(result, dict) or result.get("success") is not True or not result.get("chat_id"):
                raise MCPFailure("scoped_query_failed")
            on_chat(int(result["chat_id"]))
            return result
        # No automatic query retry: the backend may still be executing after timeout.
        async with asyncio.timeout(self.config.timeout):
            async with self.session() as session:
                token = await self.login(session)
                if chat_id is None:
                    started = await self.call(session, "mcp_start", {
                        "token": token, "oid": self.config.workspace})
                    if not isinstance(started, dict) or not started.get("chat_id"):
                        raise MCPFailure("missing_chat_id")
                    chat_id = int(started["chat_id"])
                    on_chat(chat_id)
                result = await self.call(session, "mcp_question", {
                    "token": token, "chat_id": chat_id, "question": question,
                    "datasource_id": self.config.datasource, "custom_model": self.config.model,
                    "stream": False, "return_img": self.config.return_images, "lang": "zh-CN"})
                if not isinstance(result, dict) or result.get("success") is not True:
                    raise MCPFailure("query_failed")
                on_chat(chat_id)
                return result

    async def _scoped_question(self, question, chat_id, userid):
        async with asyncio.timeout(self.config.timeout):
            async with self.session() as session:
                token = await self.login(session)
                return await self.call(session, "mcp_wecom_question",
                    signed_arguments(self.config, token, userid, "question", question=question, chat_id=chat_id))
