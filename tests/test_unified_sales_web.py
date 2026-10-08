"""Real routes and SQL execution boundary against an isolated SQLite fixture."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock

os.environ['LOG_FORMAT'] = '%(levelname)s %(message)s'
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
# Load the application's normal import order (the upstream modules are cyclic).
_test_cwd = Path.cwd()
os.chdir(Path(__file__).resolve().parents[1] / 'backend')
try:
    import main
finally:
    os.chdir(_test_cwd)
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, insert, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool
from sqlmodel import Session
from apps.sales import api, guards
from apps.sales.tables import metadata, config
from apps.sales.policy import SalesPolicy
from apps.mcp.sales_access import SalesAccessDenied
from apps.chat.api.chat import router as chat_router
from apps.chat.models.chat_model import Chat, ChatRecord, ChatLog
from apps.system.models.user import UserModel
from apps.system.models.system_model import UserWsModel
from apps.datasource.models.datasource import CoreDatasource
from common.core.deps import get_current_user, get_current_assistant
from common.core.db import get_session
from apps.db.db import exec_sql
from apps.sales.conversations import WecomSalesContext, account_user, migrate_bound_wecom_history


@compiles(JSONB, 'sqlite')
def sqlite_json(element, compiler, **kw):
    return 'JSON'


class UnifiedWebTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        metadata.create_all(self.engine)
        for model in (UserModel, UserWsModel, Chat, ChatRecord, ChatLog, CoreDatasource):
            model.__table__.create(self.engine)
        with self.engine.begin() as db:
            db.execute(insert(config).values(id=1, datasource_id=1, workspace_id=1))
            db.execute(insert(UserModel).values(id=21, account='alice.web', name='Alice', email='test@example.invalid',
                password='unused', oid=1, status=1))
            db.execute(insert(UserModel).values(id=1, account='admin', name='Administrator', email='admin@example.invalid',
                password='unused', oid=1, status=1))
            db.execute(insert(UserWsModel).values(id=1, uid=21, oid=1, weight=0))
            db.execute(insert(Chat).values(id=70, create_by=21, oid=1, datasource=1, engine_type='SQL Server', brief='test'))
            db.execute(insert(ChatRecord).values(id=71, chat_id=70, datasource=1, create_by=21,
                first_chat=True, data='{"fields":["org_id"],"data":[{"org_id":100153}]}'))
        self.policy = SalesPolicy(self.engine)
        self.values = dict(name='Alice', web_user_id=21, enabled=True, web_enabled=True,
            wecom_enabled=True, organizations=[100153])
        self.policy.save('alice', self.values, 0, 1)
        self.user = SimpleNamespace(id=21, oid=1, language='zh-CN')
        self.assistant = None
        self.patches = [patch('common.core.db.engine', self.engine),
            patch('apps.sales.guards.get_policy', return_value=self.policy),
            patch('apps.sales.api.get_policy', return_value=self.policy),
            patch('apps.chat.curd.chat.get_policy', return_value=self.policy)]
        for p in self.patches: p.start()
        self.app = FastAPI()
        self.app.include_router(api.router)
        self.app.include_router(chat_router)
        def session_dep():
            with Session(self.engine) as session: yield session
        self.app.dependency_overrides[get_session] = session_dep
        self.app.dependency_overrides[get_current_user] = lambda: self.user
        self.app.dependency_overrides[get_current_assistant] = lambda: self.assistant
        @self.app.exception_handler(SalesAccessDenied)
        async def denied(request: Request, exc):
            return JSONResponse({'detail': str(exc)}, status_code=403)
        self.client = TestClient(self.app)

    def tearDown(self):
        self.client.close()
        for p in reversed(self.patches): p.stop()
        self.engine.dispose()

    def context(self):
        with Session(self.engine) as s:
            return guards.web_context(s, self.user, s.get(Chat, 70), allow_bind=True)

    def test_management_requires_admin_including_direct_api_calls(self):
        self.assertEqual(self.client.get('/sales-access').status_code, 403)
        self.assertEqual(self.client.put('/sales-access', json={}).status_code, 403)
        self.assertEqual(self.client.get('/sales-access/audit').status_code, 403)
        self.user = SimpleNamespace(id=1, oid=1)
        self.assistant = SimpleNamespace(id=5)
        self.assertEqual(self.client.get('/sales-access').status_code, 403)

    def test_admin_can_read_and_edit_but_not_duplicate_bind(self):
        self.user = SimpleNamespace(id=1, oid=1)
        r = self.client.get('/sales-access')
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(r.json()['organizations']), 11)
        self.assertEqual({a['id'] for a in r.json()['accounts']}, {'1', '21'})
        payload = dict(self.values, userid='alice', revision=1, organizations=[100101])
        r = self.client.put('/sales-access', json=payload)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.client.put('/sales-access', json=payload).status_code, 409)
        payload.update(userid='bob', revision=0)
        self.assertEqual(self.client.put('/sales-access', json=payload).status_code, 409)
        payload.update(web_user_id=9999)
        self.assertEqual(self.client.put('/sales-access', json=payload).status_code, 422)

    def test_fresh_web_chat_binds_and_scoped_sql_executes(self):
        ctx = self.context()
        ctx.validate(1)
        ds = SimpleNamespace(id=1)
        with patch('apps.db.db._exec_sql_impl', return_value={'data': []}) as driver:
            exec_sql(ds, 'SELECT org_id, split_amount FROM wecom_sales_split', sales_context=ctx)
            self.assertIn('e.F_UIGP_ORGID IN (100153)', driver.call_args.args[1])
            with self.assertRaises(SalesAccessDenied): exec_sql(ds, 'SELECT * FROM dbo.T_SAL_ORDER')
            with self.assertRaises(SalesAccessDenied):
                exec_sql(ds, 'SELECT * FROM dbo.T_SAL_ORDER', sales_context=ctx)
            self.assertEqual(driver.call_count, 1)

    def test_stored_record_access_checked_and_revoked(self):
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)
        self.context()
        r = self.client.get('/chat/record/71/data')
        self.assertEqual(r.status_code, 200, r.text)
        self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
        for path in ('/chat/70', '/chat/70/with_data', '/chat/record/71/data',
                     '/chat/record/71/data_live', '/chat/record/71/predict_data',
                     '/chat/record/71/log', '/chat/record/71/usage'):
            self.assertEqual(self.client.get(path).status_code, 403, path)
        self.assertEqual(self.client.get('/chat/list').json(), [])

    def test_account_disabled_or_workspace_removed_denies_existing_context(self):
        ctx = self.context()
        with self.engine.begin() as db:
            db.execute(update(UserModel).where(UserModel.id == 21).values(status=0))
        with self.assertRaises(SalesAccessDenied): ctx.validate()

    def test_admin_still_needs_explicit_grant_but_not_workspace_membership_row(self):
        self.user = SimpleNamespace(id=1, oid=1)
        with Session(self.engine) as session:
            with self.assertRaises(SalesAccessDenied): guards.web_scope(session, self.user, 1)
        payload = dict(self.values, userid='admin.test', name='Administrator', web_user_id='1', revision=0)
        self.assertEqual(self.client.put('/sales-access', json=payload).status_code, 200)
        with Session(self.engine) as session:
            scope = guards.web_scope(session, self.user, 1)
            self.assertEqual(scope.org_ids, (100153,))

    def test_legacy_history_cannot_be_adopted_into_smaller_scope(self):
        with self.engine.begin() as db:
            db.execute(update(ChatRecord).where(ChatRecord.id == 71).values(first_chat=False))
        with self.assertRaises(SalesAccessDenied): self.context()

    def test_wecom_conversation_not_readable_by_service_account(self):
        with self.engine.begin() as db:
            db.execute(update(Chat).where(Chat.id == 70).values(create_by=1))
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.policy.bind(70, 1, scope, 'wecom')
        self.user = SimpleNamespace(id=1, oid=1)
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)

    def test_bound_wecom_history_visible_to_owner_and_web_continuation(self):
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.assertEqual(self.policy.wecom_owner(scope), 21)
        self.policy.bind(70, 21, scope, 'wecom')
        WecomSalesContext(scope, 21, 70, 'wecom', self.policy).validate()
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 200)
        self.assertEqual(len(self.client.get('/chat/list').json()), 1)
        self.context().validate()  # The web entry can continue this same conversation.
        self.user = SimpleNamespace(id=1, oid=1)
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)
        self.assertEqual(self.client.get('/chat/list').json(), [])
        self.user = SimpleNamespace(id=99, oid=1)
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)

    def test_shared_history_revocation_and_disabled_web_entry(self):
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.policy.bind(70, 21, scope, 'wecom')
        ctx = WecomSalesContext(scope, 21, 70, 'wecom', self.policy)
        self.policy.save('alice', dict(self.values, web_enabled=False), 1, 1)
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)
        with self.assertRaises(SalesAccessDenied): ctx.validate()
        self.assertEqual(self.policy.wecom_owner(self.policy.authorize(1, userid='alice', channel='wecom')), 21)

    def test_wecom_owner_rechecks_disabled_account_and_rebinding(self):
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.policy.bind(70, 21, scope, 'wecom')
        ctx = WecomSalesContext(scope, 21, 70, 'wecom', self.policy)
        with Session(self.engine) as s:
            self.assertEqual(account_user(s, self.policy.wecom_owner(scope), 1).id, 21)
        with self.engine.begin() as db:
            db.execute(update(UserModel).where(UserModel.id == 21).values(status=0))
        with self.assertRaises(SalesAccessDenied): ctx.validate()
        self.policy.save('alice', dict(self.values, web_user_id=None, web_enabled=False), 1, 1)
        with self.assertRaises(SalesAccessDenied): self.policy.wecom_owner(scope)

    def test_migration_moves_only_verified_current_history_and_is_idempotent(self):
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.policy.bind(70, 1, scope, 'wecom')
        with self.engine.begin() as db:
            db.execute(update(Chat).where(Chat.id == 70).values(create_by=1, origin=1))
            db.execute(update(ChatRecord).where(ChatRecord.id == 71).values(create_by=1))
            db.execute(insert(Chat).values(id=80, create_by=1, oid=1, datasource=1, origin=1, engine_type='SQL Server'))
        self.assertEqual(migrate_bound_wecom_history(self.policy), [70])
        self.assertEqual(migrate_bound_wecom_history(self.policy), [])
        with Session(self.engine) as s:
            self.assertEqual(s.get(Chat, 70).create_by, 21)
            self.assertEqual(s.get(ChatRecord, 71).create_by, 21)
            self.assertEqual(s.get(Chat, 80).create_by, 1)  # No verified identity: never adopt.
        self.assertEqual(self.policy.binding(70)['sqlbot_user'], 21)
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 200)

    def test_migration_does_not_restore_revoked_history(self):
        scope = self.policy.authorize(1, userid='alice', channel='wecom')
        self.policy.bind(70, 1, scope, 'wecom')
        with self.engine.begin() as db:
            db.execute(update(Chat).where(Chat.id == 70).values(create_by=1, origin=1))
            db.execute(update(ChatRecord).where(ChatRecord.id == 71).values(create_by=1))
        self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
        self.assertEqual(migrate_bound_wecom_history(self.policy), [])
        self.assertEqual(self.client.get('/chat/record/71/data').status_code, 403)

    def test_unauthorized_org_is_saved_as_notice_before_generation(self):
        from apps.chat.task.llm import LLMService
        service = LLMService.__new__(LLMService)
        service.sales_context = SimpleNamespace(scope=self.policy.authorize(1, userid='alice', channel='wecom'))
        service.chat_question = SimpleNamespace(question='南京机构今年的销售业绩')
        service.finish = Mock()
        service.save_error = Mock()
        with patch('apps.chat.task.llm.session_maker'):
            result = list(service.run_task(in_chat=False, stream=False))[-1]
        self.assertFalse(result['success'])
        self.assertEqual(result['error'], 'sales_org_denied')
        self.assertIn('上海公司', result['notice']['message'])
        self.assertIn('sales-notice', service.save_error.call_args.kwargs['message'])

    def test_sql_rejection_keeps_notice_type_at_execution_boundary(self):
        from apps.chat.task.llm import LLMService
        from apps.mcp.sales_access import SalesQueryRejected
        service = LLMService.__new__(LLMService)
        service.sales_context = self.context()
        service.ds = SimpleNamespace(id=1)
        with patch('apps.chat.task.llm.exec_sql', side_effect=SalesQueryRejected('internal')):
            with self.assertRaises(SalesQueryRejected): service.execute_sql('SELECT 1')

    def test_employee_denial_precedes_generation_in_web_and_mcp(self):
        from apps.chat.task.llm import LLMService
        rows = [dict(employee_id=1, employee_name='Tanya Chen', org_id=100156)]
        for web in (False, True):
            service = LLMService.__new__(LLMService)
            service.sales_context = self.context()
            service.ds = SimpleNamespace(id=1)
            service.chat_question = SimpleNamespace(question='tanya今年的业绩')
            service.finish, service.save_error = Mock(), Mock()
            with patch('apps.chat.task.llm.session_maker'), patch('apps.sales.employees.load_directory', return_value=rows):
                result = list(service.run_task(in_chat=web, stream=web))
            self.assertIn('sales_employee_denied', str(result))
            self.assertNotIn('image_base64', str(result))
            self.assertIn('sales_employee_denied', service.save_error.call_args.kwargs['message'])

    def test_employee_denial_blocks_zero_filled_sql_at_shared_execution_boundary(self):
        rows = [dict(employee_id=1, employee_name='Tanya Chen', org_id=100156)]
        with patch('apps.sales.employees.load_directory', return_value=rows), patch('apps.db.db._exec_sql_impl') as execute:
            with self.assertRaises(SalesAccessDenied) as caught:
                exec_sql(SimpleNamespace(id=1), "SELECT COALESCE(SUM(split_amount),0) FROM wecom_sales_split WHERE employee_name='Tanya Chen'", sales_context=self.context())
            self.assertEqual(caught.exception.code, 'sales_employee_denied')
            execute.assert_not_called()


if __name__ == '__main__': unittest.main()
