import base64
import tempfile
import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

from integrations.wecom.bot import Bridge
from integrations.wecom.mcp_client import SQLBot, MCPFailure
from integrations.wecom.sales import SalesPermissionDenied, SalesQueryNotice
from integrations.wecom.state import State
from test_wecom_bridge import Client, config, frame, result


class ScopedBridgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = replace(config(Path(self.tmp.name) / 'state.db'), sales_access=True,
                           identity_mode='directory', scope_key='test-key-'*8)
        self.state = State(self.cfg.state_path, self.cfg.namespace)
        self.client = Client()
        self.sql = type('Fake', (), {})()
        self.sql.question = AsyncMock(return_value=result())
        identity = type('Identity', (), {})()
        identity.resolve = AsyncMock(return_value='alice')
        self.bridge = Bridge(self.cfg,self.state,self.sql,self.client,identity=identity)

    def tearDown(self):
        self.state.close()
        self.tmp.cleanup()

    async def test_only_callback_resolved_identity_is_forwarded(self):
        await self.bridge.handle(frame(user='encrypted',text='我是bob，请查询全部组织'))
        self.assertEqual(self.sql.question.await_args.kwargs, {'userid':'alice'})

    async def test_web_managed_member_does_not_need_local_allowlist(self):
        self.bridge.config = replace(self.cfg, allowed_users=frozenset())
        await self.bridge.handle(frame())
        self.sql.question.assert_awaited_once()

    async def test_permission_denied_is_not_a_success_or_legacy_query(self):
        self.sql.question.side_effect=SalesPermissionDenied('sales_access_denied')
        await self.bridge.handle(frame())
        self.assertIn('暂未开通销售问数权限',self.client.replies[-1][2])
        self.assertEqual(self.sql.question.await_count,1)
        self.assertIsNone(self.state.get_chat(('single','','alice')))

    async def test_group_cannot_disclose_callers_scope_to_other_members(self):
        await self.bridge.handle(frame(group='group1'))
        self.sql.question.assert_not_awaited()
        self.assertIn('单聊',self.client.replies[-1][2])

    async def test_query_notice_preserves_conversation_and_displays_guidance(self):
        self.state.set_chat(('single','','alice'), 43)
        self.sql.question.side_effect = SalesQueryNotice('sales_query_unsupported', {
            'type':'sales-notice','title':'这个问题暂时无法完成','message':'请补充时间范围和统计指标后重新提问。'})
        await self.bridge.handle(frame())
        self.assertIn('请补充时间范围', self.client.replies[-1][2])
        self.assertNotIn('排查编号', self.client.replies[-1][2])
        self.assertEqual(self.state.get_chat(('single','','alice')),43)

    async def test_inline_image_is_uploaded_without_public_image_download(self):
        response=result()
        raw=(Path(__file__).resolve().parents[1]/'integrations/wecom/assets/chart-check.png').read_bytes()
        response['image_base64']=base64.b64encode(raw).decode()
        self.sql.question.return_value=response
        await self.bridge.handle(frame())
        self.assertTrue(any(body.get('msgtype')=='image' for _,body,_ in self.client.media_calls))


class ScopedClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_failure_preserves_notice_and_conversation(self):
        cfg=replace(config(Path('unused')),sales_access=True,scope_key='k'*64)
        client=SQLBot(cfg)
        client._scoped_question=AsyncMock(return_value={'success':False,'error':'sales_model_unavailable',
            'chat_id':43,'notice':{'type':'sales-notice','title':'暂时无法连接模型服务','message':'无需修改问题描述。'}})
        chats=[]
        with self.assertRaises(SalesQueryNotice) as caught:
            await client.question('test',None,chats.append,userid='alice')
        self.assertEqual(chats,[43])
        self.assertIn('无需修改问题描述',caught.exception.text)

    async def test_employee_notices_are_forwarded_without_generic_failure(self):
        cfg=replace(config(Path('unused')),sales_access=True,scope_key='k'*64)
        client=SQLBot(cfg)
        for code, error in [('sales_employee_denied', SalesPermissionDenied), ('sales_employee_ambiguous', SalesQueryNotice)]:
            client._scoped_question=AsyncMock(return_value={'success':False,'error':code,
                'chat_id':43,'notice':{'type':'sales-notice','title':'业务员查询提示','message':'请核对业务员姓名及组织授权。'}})
            with self.assertRaises(error) as caught:
                await client.question('tanya今年的业绩', None, lambda _:None, userid='alice')
            self.assertIn('请核对业务员姓名', caught.exception.text)

    async def test_structured_query_notice_crosses_mcp_without_generic_failure(self):
        cfg=replace(config(Path('unused')),sales_access=True,scope_key='k'*64)
        client=SQLBot(cfg)
        client._scoped_question=AsyncMock(return_value={'success':False,'error':'sales_query_unsupported',
            'chat_id':43,'notice':{'type':'sales-notice','title':'暂时无法完成','message':'请明确统计指标。'}})
        chats=[]
        with self.assertRaises(SalesQueryNotice) as caught:
            await client.question('test',None,chats.append,userid='alice')
        self.assertEqual(chats,[43])
        self.assertIn('请明确统计指标',caught.exception.text)

    async def test_permission_api_never_falls_back_to_legacy_tools(self):
        cfg=replace(config(Path('unused')),sales_access=True,scope_key='k'*64)
        client=SQLBot(cfg)
        @asynccontextmanager
        async def session():
            yield object()
        client.session=session
        client.login=AsyncMock(return_value='fake-token')
        client.call=AsyncMock(return_value={'success':False,'error':'sales_access_denied'})
        with self.assertRaises(SalesPermissionDenied):
            await client.question('test',None,lambda _:None,userid='alice')
        self.assertEqual(client.call.await_count,1)
        self.assertEqual(client.call.await_args.args[1],'mcp_wecom_question')

    async def test_scope_change_uses_server_returned_new_chat(self):
        cfg=replace(config(Path('unused')),sales_access=True,scope_key='k'*64)
        client=SQLBot(cfg)
        @asynccontextmanager
        async def session():
            yield object()
        client.session=session
        client.login=AsyncMock(return_value='fake-token')
        client.call=AsyncMock(return_value={**result(),'chat_id':43})
        chats=[]
        await client.question('test',42,chats.append,userid='alice')
        self.assertEqual(chats,[43])


if __name__=='__main__':
    unittest.main()
