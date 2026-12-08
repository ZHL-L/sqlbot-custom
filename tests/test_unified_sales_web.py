"""Real routes and SQL execution boundary against an isolated SQLite fixture."""
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock, AsyncMock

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
from apps.datasource.api.business_metadata import router as business_metadata_router
from apps.chat.models.chat_model import Chat, ChatRecord, ChatLog
from apps.system.models.user import UserModel
from apps.system.models.system_model import UserWsModel
from apps.datasource.models.datasource import CoreDatasource
from common.core.deps import get_current_user, get_current_assistant
from common.core.db import get_session
from apps.db.db import exec_sql
from apps.sales.schema import load_query_catalog as actual_query_catalog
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
            patch('apps.chat.curd.chat.get_policy', return_value=self.policy),
            patch('apps.sales.schema.load_query_catalog', return_value=({
                'T_HR_EMPINFO': ['FID', 'F_SHXI_TEXT_QTR', 'F_UIGP_ORGID'],
                'ND_T_OrderSplitEntry': ['FID', 'F_ND_SPLITEMPID', 'F_ND_SPLITAMTLC'],
                'T_SAL_ORDER': ['FID']}, 'dbo'))]
        for p in self.patches: p.start()
        self.app = FastAPI()
        self.app.include_router(api.router)
        self.app.include_router(chat_router)
        self.app.include_router(business_metadata_router)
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

    def test_permission_transfer_roundtrip_and_stale_preview(self):
        self.user.id = 1
        exported = self.client.get('/sales-access/export').json()
        self.assertEqual(exported['members'][0]['web_account'], 'alice.web')
        self.assertNotIn('web_user_id', exported['members'][0])
        self.assertNotIn('revision', exported['members'][0])
        exported['members'][0]['organizations'] = [100101]
        preview = self.client.post('/sales-access/import/preview', json=exported)
        self.assertEqual(preview.status_code, 200)
        body = dict(exported, preview_key=preview.json()['preview_key'])
        self.assertEqual(self.client.post('/sales-access/import', json=body).status_code, 200)
        self.assertEqual(self.policy.authorize(1, web_user_id=21, channel='web').org_ids, (100101,))
        self.assertEqual(self.client.post('/sales-access/import', json=body).status_code, 409)
        exported['members'][0]['web_account'] = 'missing.account'
        self.assertEqual(self.client.post('/sales-access/import/preview', json=exported).status_code, 422)
        self.user.id = 21
        self.assertEqual(self.client.get('/sales-access/export').status_code, 403)
        self.assertEqual(self.client.post('/sales-access/import', json=body).status_code, 403)

    def test_permission_import_rolls_back_on_save_failure(self):
        self.user.id = 1
        body = self.client.get('/sales-access/export').json()
        body['members'][0]['name'] = 'Changed'
        body['members'].append(dict(body['members'][0], userid='new.person', web_account=None, web_enabled=False))
        preview = self.client.post('/sales-access/import/preview', json=body).json()
        original = self.policy.save
        def save(userid, *args, **kwargs):
            if userid == 'new.person':
                raise ValueError('fixture failure')
            return original(userid, *args, **kwargs)
        with patch.object(self.policy, 'save', side_effect=save):
            response = self.client.post('/sales-access/import', json=dict(body, preview_key=preview['preview_key']))
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.policy.list_members()[0]['name'], 'Alice')
        self.assertEqual(len(self.policy.list_members()), 1)

    def test_stale_question_prepares_clean_chat_under_current_scope(self):
        from datetime import datetime
        self.context()
        self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
        def fresh(session, user, body):
            self.assertEqual(body.datasource, 1)
            session.add(Chat(id=72, create_by=21, oid=1, datasource=1, engine_type='SQL Server', create_time=datetime.now(), brief='new'))
            session.commit()
            return SimpleNamespace(id=72)
        with patch('apps.chat.api.chat.create_chat', side_effect=fresh):
            response = self.client.post('/chat/70/prepare-question')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'chat_id': '72', 'renewed': True})
        self.assertEqual(self.client.get('/chat/70').status_code, 403)
        with Session(self.engine) as session:
            ctx = guards.web_context(session, self.user, session.get(Chat, 72))
            self.assertEqual(ctx.scope.org_ids, (100101,))
            self.assertEqual(session.query(ChatRecord).filter(ChatRecord.chat_id == 72).count(), 0)
        self.assertFalse(self.client.post('/chat/72/prepare-question').json()['renewed'])
        self.user.id = 1
        self.assertEqual(self.client.post('/chat/72/prepare-question').status_code, 403)

    def test_model_fields_keep_business_notes_relations_and_note_references_only(self):
        from apps.sales.schema import prompt_fields
        fields = [SimpleNamespace(id=i, field_name=name, custom_comment=note) for i,name,note in (
            (1,'FID',''), (2,'AMOUNT','业绩金额'), (3,'JOIN_ID',''),
            (4,'UNUSED',''), (5,'ORIGINAL_ONLY',''))]
        obj = SimpleNamespace(table=SimpleNamespace(id=10, custom_comment='按 FID 分组'), fields=fields)
        selected = prompt_fields([obj], [{'shape':'edge', 'source':{'cell':10,'port':3}, 'target':{'cell':20,'port':6}}])
        self.assertEqual([f.field_name for f in selected['10']], ['FID','AMOUNT','JOIN_ID'])
        self.assertEqual(len(obj.fields), 5)
        selected = prompt_fields([obj], [], '查 UNUSED 的值')
        self.assertEqual([f.field_name for f in selected['10']], ['FID', 'AMOUNT', 'UNUSED'])

    def test_kingdee_schema_and_samples_use_the_same_fields(self):
        from apps.datasource.crud.datasource import get_table_schema, get_tables_sample_data
        fields = [SimpleNamespace(id=i, field_name=name, custom_comment=note,
                  field_type='int', field_comment='') for i, name, note in
                  [(1, 'FID', '订单主键'), (2, 'FCREATORID', '')]]
        table = SimpleNamespace(id=10, table_name='T_SAL_ORDER', table_comment='',
                                custom_comment='', embedding=None)
        obj = SimpleNamespace(schema='dbo', table=table, fields=fields)
        ds = SimpleNamespace(type='sqlServer', table_relation=[])
        with patch('apps.datasource.crud.datasource.get_table_obj_by_ds', return_value=[obj]), \
                patch('apps.datasource.crud.datasource.get_table_sample_data', return_value='[]') as sample:
            schema, tables = get_table_schema(Mock(), self.user, ds, '订单业绩', embedding=False)
            self.assertIn('FID:int', schema)
            self.assertNotIn('FCREATORID', schema)
            get_tables_sample_data(Mock(), self.user, ds, tables, '订单业绩')
            self.assertEqual(sample.call_args.args[2], [fields[0]])

    def test_prompt_field_reduction_does_not_remove_authorized_tables(self):
        from apps.sales.schema import build_schema
        def obj(tid, name, note):
            return SimpleNamespace(schema='dbo', table=SimpleNamespace(id=tid,
                table_name=name, custom_comment='', table_comment=''), fields=[
                SimpleNamespace(id=tid, field_name='FENTRYID', field_type='int',
                                custom_comment=note, field_comment='')])
        objects = [obj(10, 'T_SAL_ORDER', '订单'),
                   obj(20, 'T_BAS_ASSISTANTDATAENTRY_L', ''), obj(30, 'UNMAPPED', 'other')]
        session = Mock()
        session.get.return_value = SimpleNamespace(id=1, table_relation=[])
        with patch('apps.datasource.crud.datasource.get_table_obj_by_ds', return_value=objects):
            schema, tables = build_schema(session, self.user, SimpleNamespace(id=1),
                                          SimpleNamespace(org_ids=(100101,)))
        self.assertIn('T_BAS_ASSISTANTDATAENTRY_L', tables)
        self.assertIn('UNMAPPED', tables)
        self.assertIn('# Table: dbo.T_BAS_ASSISTANTDATAENTRY_L', schema)
        self.assertEqual(schema.count('(FENTRYID:int'), 2)
        with patch('apps.datasource.crud.datasource.get_table_obj_by_ds', return_value=objects):
            _, all_tables = build_schema(session, self.user, SimpleNamespace(id=1),
                                         SimpleNamespace(org_ids=None))
        self.assertEqual(tables, all_tables)

    def test_notice_receipt_persists_without_granting_history_access(self):
        self.policy.bind(70, 21, self.policy.authorize(1, web_user_id=21, channel='web'), 'web')
        changed = dict(self.values, organizations=[100101])
        self.policy.save('alice', changed, 1, 1)
        status = self.client.get('/chat/list-with-status').json()
        key = status['history_notice_key']
        self.assertTrue(status['has_restricted_history'])
        self.assertFalse(status['history_notice_acknowledged'])
        self.assertEqual(self.client.post('/chat/history-notice/acknowledge', json={'key': key}).status_code, 200)
        self.assertTrue(self.client.get('/chat/list-with-status').json()['history_notice_acknowledged'])
        self.assertTrue(SalesPolicy(self.engine).notice_acknowledged(21, 1, key))
        self.assertFalse(self.policy.notice_acknowledged(1, 1, key))
        self.assertEqual(self.client.get('/chat/70').status_code, 403)
        self.policy.save('alice', dict(changed, organizations=[100153]), 2, 1)
        self.assertFalse(self.client.get('/chat/list-with-status').json()['history_notice_acknowledged'])
        self.assertEqual(self.client.post('/chat/history-notice/acknowledge', json={'key': key}).status_code, 409)

    def test_name_change_preserves_scope_history_and_notice_key(self):
        before = self.policy.authorize(1, web_user_id=21, channel='web')
        key = self.policy.history_notice_key(21, 1)
        self.policy.bind(70, 21, before, 'web')
        updated = self.policy.save('alice', dict(self.values, name='New display name'), 1, 1)
        self.assertEqual(updated['revision'], 2)
        self.assertEqual(self.policy.authorize(1, web_user_id=21, channel='web'), before)
        self.assertEqual(self.policy.history_notice_key(21, 1), key)
        with Session(self.engine) as session:
            self.assertIsNotNone(guards.web_context(session, self.user, session.get(Chat, 70)))

    def test_fresh_install_setup_and_authorization(self):
        from sqlalchemy import delete
        from apps.sales.tables import members
        from apps.sales.bootstrap import initialize_sales_access
        with self.engine.begin() as db:
            db.execute(delete(config))
            db.execute(delete(members))
        with patch('apps.sales.bootstrap.DEFAULT_POLICY', Path('missing-test-policy.json')), \
             patch('common.core.config.settings.WECOM_SALES_ACCESS_FILE', ''):
            initialize_sales_access()
        self.assertIsNone(self.policy.configuration(required=False))
        self.assertEqual(migrate_bound_wecom_history(self.policy), [])
        with self.assertRaises(SalesAccessDenied):
            self.policy.protects(1)
        self.assertEqual(self.client.post('/sales-access/initialize', json={'datasource_id': 1}).status_code, 403)
        self.user.id = 1
        self.assertIsNone(self.client.get('/sales-access').json()['config'])
        self.assertEqual(self.client.post('/sales-access/initialize', json={'datasource_id': 1}).status_code, 422)
        self.preview_fixture()
        self.assertEqual(self.client.get('/sales-access').json()['datasources'], [{'id': '1', 'name': 'Sales'}])
        self.assertEqual(self.client.post('/sales-access/initialize', json={'datasource_id': 1}).status_code, 200)
        self.assertEqual(self.policy.list_members(), [])
        with self.assertRaises(SalesAccessDenied):
            self.policy.authorize(1, web_user_id=21, channel='web')
        self.policy.save('alice', self.values, 0, 1)
        self.assertEqual(self.policy.authorize(1, web_user_id=21, channel='web').datasource_id, 1)
        self.assertEqual(self.client.post('/sales-access/initialize', json={'datasource_id': 1}).status_code, 409)

    def test_first_setup_rejects_other_workspace_and_wrong_engine(self):
        from sqlalchemy import delete
        with self.engine.begin() as db:
            db.execute(delete(config))
        self.preview_fixture()
        self.user.id = 1
        for values in ({'oid': 2}, {'oid': 1, 'type': 'mysql'}):
            with self.engine.begin() as db:
                db.execute(update(CoreDatasource).values(**values))
            self.assertEqual(self.client.post('/sales-access/initialize', json={'datasource_id': 1}).status_code, 422)
        self.assertIsNone(self.policy.configuration(required=False))

    def test_legacy_file_without_datasource_does_not_block_startup(self):
        from sqlalchemy import delete
        from apps.sales.bootstrap import initialize_sales_access
        with self.engine.begin() as db:
            db.execute(delete(config))
        with patch('apps.sales.bootstrap.Path.exists', return_value=True), \
             patch('apps.sales.bootstrap.SalesAccessPolicy.load', return_value=SimpleNamespace(datasource_id=999)):
            initialize_sales_access()
        self.assertIsNone(self.policy.configuration(required=False))

    def test_sales_model_uses_current_web_schema_on_each_question(self):
        from apps.chat.task.llm import LLMService
        service = LLMService.__new__(LLMService)
        service.sales_context = Mock()
        service.ds = SimpleNamespace(id=1)
        service.current_user = self.user
        service.chat_question = SimpleNamespace(db_schema='', sample_data='old', question='深圳公司指标')
        session = Mock()
        with patch('apps.chat.task.llm.build_sales_schema', side_effect=[
                ("员工表备注：仅A参与", ['T_HR_EMPINFO']),
                ("员工表备注：统计禁用员工历史业绩", ['T_HR_EMPINFO'])]) as schema:
            self.assertEqual(service.choose_table_schema(session), ['T_HR_EMPINFO'])
            self.assertIn('仅A参与', service.chat_question.db_schema)
            service.choose_table_schema(session)
            self.assertIn('禁用员工历史业绩', service.chat_question.db_schema)
            self.assertEqual(schema.call_count, 2)
        self.assertEqual(service.chat_question.sample_data, '')
        self.assertEqual(service.sales_context.validate.call_count, 2)

    def preview_fixture(self):
        from apps.datasource.models.datasource import CoreTable, CoreField, TableObj
        CoreTable.__table__.create(self.engine)
        CoreField.__table__.create(self.engine)
        with Session(self.engine) as session:
            session.add(CoreDatasource(id=1, name='Sales', type='sqlServer', configuration='fixture',
                                       create_by=1, oid=1, recommended_config=1))
            session.add(CoreTable(id=10, ds_id=1, table_name='T_SAL_ORDER',
                                 table_comment='', custom_comment=''))
            session.add(CoreField(id=11, ds_id=1, table_id=10, field_name='FID',
                                 field_comment='', custom_comment='', field_index=0))
            session.commit()
        # Client-provided names must not become the executed SQL.
        return TableObj(table=CoreTable(id=10, ds_id=1, table_name='OTHER_TABLE'))

    def test_saved_table_field_notes_and_relations_are_read_without_restart(self):
        from apps.sales.schema import build_schema
        from apps.datasource.models.datasource import CoreTable, CoreField
        from apps.datasource.crud.datasource import updateTable, updateField
        from sqlbot_xpack.permissions.models.ds_rules import DsRules
        self.preview_fixture()
        DsRules.__table__.create(self.engine)
        with Session(self.engine) as session, \
                patch('apps.datasource.crud.datasource.aes_decrypt', return_value='{"dbSchema":"dbo"}'), \
                patch('apps.datasource.crud.datasource.run_save_table_embeddings'), \
                patch('apps.datasource.crud.datasource.run_save_ds_embeddings'):
            employee = CoreTable(id=20, ds_id=1, table_name='T_HR_EMPINFO',
                                 table_comment='原始备注', custom_comment='只统计未禁用员工')
            field = CoreField(id=21, ds_id=1, table_id=20, field_name='FFORBIDSTATUS',
                              field_type='char', field_comment='原字段说明',
                              custom_comment="业务条件为A", field_index=0)
            session.add(employee)
            session.add(field)
            session.commit()
            ds = session.get(CoreDatasource, 1)
            ds.table_relation = [dict(shape='edge', source=dict(cell='10',port='11'),
                                      target=dict(cell='20',port='21'))]
            session.commit()
            detached = CoreDatasource(id=1)
            user = SimpleNamespace(id=1, oid=1)
            scope = self.policy.authorize(1, userid='alice', channel='wecom')
            before, tables = build_schema(session, user, detached, scope)
            self.assertEqual(set(tables), {'T_HR_EMPINFO','T_SAL_ORDER'})
            self.assertIn('只统计未禁用员工', before)
            self.assertIn('业务条件为A', before)
            self.assertIn('T_SAL_ORDER.FID=T_HR_EMPINFO.FFORBIDSTATUS', before)
            employee.custom_comment = '改为统计禁用员工历史数据'
            field.custom_comment = '本次业务条件为B'
            updateTable(session, employee)
            updateField(session, field)
            ds.table_relation = []
            session.commit()
            after, _ = build_schema(session, user, detached, scope)
            self.assertIn('改为统计禁用员工历史数据', after)
            self.assertIn('本次业务条件为B', after)
            self.assertNotIn('业务条件为A', after)
            self.assertNotIn('T_SAL_ORDER.FID=T_HR_EMPINFO.FFORBIDSTATUS', after)
            self.assertNotIn('wecom_sales_split', after)
            employee.checked = False
            updateTable(session, employee)
            from apps.mcp.sales_access import SalesQueryRejected
            _, remaining_tables = build_schema(session, user, detached, scope)
            self.assertEqual(remaining_tables, ['T_SAL_ORDER'])
            catalog, schema_name = actual_query_catalog(detached, SimpleNamespace(sqlbot_user=1, scope=scope))
            self.assertEqual(catalog, {'T_SAL_ORDER': ['FID']})
            self.assertEqual(schema_name, 'dbo')

    def test_business_metadata_lists_only_workspace_metadata_without_credentials(self):
        self.preview_fixture()
        self.user = SimpleNamespace(id=1, oid=1)
        with self.engine.begin() as db:
            db.execute(insert(CoreDatasource).values(id=2, name='Other workspace', type='sqlServer',
                configuration='private connection', create_by=1, oid=2, recommended_config=1))
        self.assertEqual(self.client.get('/business-metadata').json(), [{'id': '1', 'name': 'Sales'}])
        result = self.client.get('/business-metadata/1')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['tables'][0]['id'], '10')
        self.assertEqual(result.json()['fields'][0]['id'], '11')
        self.assertNotIn('configuration', result.text)
        self.assertEqual(self.client.get('/business-metadata/2').status_code, 404)

    def test_business_metadata_edits_are_read_by_query_schema_without_restart(self):
        from apps.sales.schema import build_schema
        from sqlbot_xpack.permissions.models.ds_rules import DsRules
        self.preview_fixture()
        DsRules.__table__.create(self.engine)
        self.user = SimpleNamespace(id=1, oid=1)
        with patch('apps.datasource.crud.datasource.run_save_table_embeddings') as table_embeddings, \
                patch('apps.datasource.crud.datasource.run_save_ds_embeddings') as ds_embeddings:
            for kind, item_id, text in [('table', 10, '默认业绩按金额统计'), ('field', 11, '仅用于内部关联')]:
                response = self.client.put(f'/business-metadata/1/{kind}/{item_id}',
                    json={'custom_comment': text, 'expected_comment': ''})
                self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(table_embeddings.call_count, 2)
            ds_embeddings.assert_called_with([1])
        with Session(self.engine) as session, \
                patch('apps.datasource.crud.datasource.aes_decrypt', return_value='{"dbSchema":"dbo"}'):
            schema, _ = build_schema(session, self.user, CoreDatasource(id=1),
                self.policy.authorize(1, userid='alice', channel='wecom'))
            self.assertIn('默认业绩按金额统计', schema)
            self.assertIn('仅用于内部关联', schema)
        data = self.client.get('/business-metadata/1').json()
        self.assertTrue(data['tables'][0]['checked'])
        self.assertTrue(data['fields'][0]['checked'])

    def test_business_metadata_conflicts_and_wrong_source_do_not_overwrite(self):
        from apps.datasource.models.datasource import CoreTable
        self.preview_fixture()
        self.user = SimpleNamespace(id=1, oid=1)
        with self.engine.begin() as db:
            db.execute(insert(CoreDatasource).values(id=2, name='Same workspace', type='sqlServer',
                configuration='private', create_by=1, oid=1, recommended_config=1))
            db.execute(update(CoreTable).where(CoreTable.id == 10).values(custom_comment='其他页面的新备注', checked=False))
        with patch('apps.datasource.crud.datasource.run_save_table_embeddings') as embeddings:
            payload = {'custom_comment': '旧页面的编辑', 'expected_comment': ''}
            self.assertEqual(self.client.put('/business-metadata/1/table/10', json=payload).status_code, 409)
            self.assertEqual(self.client.put('/business-metadata/2/table/10', json=payload).status_code, 404)
            self.assertEqual(self.client.put('/business-metadata/1/field/999', json=payload).status_code, 404)
            self.assertEqual(self.client.put('/business-metadata/1/table/10', json={**payload, 'checked': True}).status_code, 422)
            embeddings.assert_not_called()
        with Session(self.engine) as session:
            table = session.get(CoreTable, 10)
            self.assertEqual(table.custom_comment, '其他页面的新备注')
            self.assertFalse(table.checked)

    def test_business_metadata_rejects_members_assistants_and_disabled_admin(self):
        self.preview_fixture()
        payload = {'custom_comment': 'unauthorized', 'expected_comment': ''}
        for url in ('/business-metadata', '/business-metadata/1'):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.put('/business-metadata/1/table/10', json=payload).status_code, 403)
        self.user = SimpleNamespace(id=1, oid=1)
        self.assistant = SimpleNamespace(id=99)
        self.assertEqual(self.client.get('/business-metadata').status_code, 403)
        self.assistant = None
        self.assertEqual(self.client.get('/business-metadata', headers={'X-SQLBOT-ASK-TOKEN': 'test'}).status_code, 403)
        with self.engine.begin() as db:
            db.execute(update(UserModel).where(UserModel.id == 1).values(status=0))
        self.assertEqual(self.client.get('/business-metadata').status_code, 403)

    def test_admin_management_preview_allowed_but_raw_query_still_denied(self):
        from apps.datasource.crud.datasource import preview
        data = self.preview_fixture()
        admin = SimpleNamespace(id=1, oid=1)
        with Session(self.engine) as session, \
                patch('apps.datasource.crud.datasource.aes_decrypt', return_value='{"dbSchema":"dbo"}'), \
                patch('apps.db.db._exec_sql_impl', return_value={'fields':['FID'], 'data':[{'FID':1}]}) as execute:
            result = preview(session, admin, 1, data)
            self.assertEqual(result['data'], [{'FID':1}])
            sql = execute.call_args.args[1]
            self.assertIn('TOP 100', sql)
            self.assertIn('[dbo].[T_SAL_ORDER]', sql)
            self.assertNotIn('OTHER_TABLE', sql)
            execute.reset_mock()
            with self.assertRaises(SalesAccessDenied):
                exec_sql(SimpleNamespace(id=1), 'SELECT * FROM T_SAL_ORDER')
            execute.assert_not_called()

    def test_preview_rejects_nonadmin_disabled_admin_and_foreign_table(self):
        from fastapi import HTTPException
        from apps.datasource.crud.datasource import preview
        from apps.datasource.models.datasource import CoreTable
        data = self.preview_fixture()
        with Session(self.engine) as session, patch('apps.db.db._exec_sql_impl') as execute:
            with self.assertRaises(SalesAccessDenied):
                preview(session, SimpleNamespace(id=21, oid=1, isAdmin=True), 1, data)
            session.exec(update(CoreTable).where(CoreTable.id == 10).values(ds_id=2))
            session.commit()
            with self.assertRaises(HTTPException) as error:
                preview(session, SimpleNamespace(id=1, oid=1), 1, data)
            self.assertEqual(error.exception.status_code, 404)
            session.exec(update(UserModel).where(UserModel.id == 1).values(status=0))
            session.commit()
            with self.assertRaises(HTTPException) as error:
                preview(session, SimpleNamespace(id=1, oid=1), 1, data)
            self.assertEqual(error.exception.status_code, 403)
            execute.assert_not_called()

    def test_preview_route_reports_denial_as_403_without_connection_probe(self):
        import asyncio
        from fastapi import HTTPException
        from apps.datasource.api.datasource import preview_data
        with patch('apps.datasource.api.datasource.preview', side_effect=SalesAccessDenied('denied')), \
                patch('apps.datasource.api.datasource.check_status') as probe:
            with self.assertRaises(HTTPException) as error:
                asyncio.run(preview_data.__wrapped__(session=Mock(), trans=Mock(),
                    current_user=self.user, data=Mock(), id=1))
            self.assertEqual(error.exception.status_code, 403)
            self.assertEqual(error.exception.detail, 'denied')
            probe.assert_not_called()

    def test_generated_sql_repairs_invalid_alias_once_before_execution(self):
        from apps.chat.task.llm import LLMService, OperationEnum
        from apps.mcp.sales_access import SalesScope, SalesQueryRejected
        service = LLMService.__new__(LLMService)
        service.sales_context = SimpleNamespace(scope=SalesScope('alice', 1, (100101,)), validate=Mock())
        service.chat_question = SimpleNamespace(question='查询销售订单')
        service.ds = SimpleNamespace(id=1)
        service.sql_message = []
        service.current_logs = {OperationEnum.GENERATE_SQL: Mock()}
        service.execute_sql = Mock()
        bad = 'SELECT pr.F_ND_CONFIRMDATE FROM T_SAL_ORDER so'
        good = 'SELECT so.FID FROM T_SAL_ORDER so'
        for answers, rejected in [([bad, good], False), ([bad, bad], True)]:
            service.generate_sql = Mock(side_effect=[[{'content': value}] for value in answers])
            service.check_sql = Mock(side_effect=[(value, []) for value in answers])
            with patch('apps.sales.schema.load_query_catalog', return_value=({'T_SAL_ORDER': ['FID']}, 'dbo')), \
                 patch('apps.chat.task.llm.trigger_log_error'):
                if rejected:
                    with self.assertRaises(SalesQueryRejected):
                        list(service.generate_checked_sql(Mock()))
                else:
                    self.assertEqual(list(service.generate_checked_sql(Mock())), [{'content': good}])
            self.assertEqual(service.generate_sql.call_count, 2)
            service.execute_sql.assert_not_called()
        service.generate_sql = Mock(return_value=iter([{'content': good}]))
        service.check_sql = Mock(return_value=(good, []))
        service.sales_context.validate.side_effect = SalesAccessDenied()
        with self.assertRaises(SalesAccessDenied):
            list(service.generate_checked_sql(Mock()))
        self.assertEqual(service.generate_sql.call_count, 1)

    def test_default_summary_repairs_organization_sql_on_kingdee_source(self):
        from apps.chat.task.llm import LLMService, OperationEnum
        from apps.sales.department_report import REPORT_COLUMNS
        service = LLMService.__new__(LLMService)
        service.sales_context = None
        service.chat_question = SimpleNamespace(question='1~5月份指标完成情况及业绩汇总')
        service.ds = SimpleNamespace(type='sqlServer')
        service.table_name_list = ['T_SAL_ORDER', 'ND_V_ProductDepartment']
        service.current_logs = {OperationEnum.GENERATE_SQL: Mock()}
        service.sql_message = []
        metrics = ', '.join('SUM(s.amount) AS ' + field for field in list(REPORT_COLUMNS)[1:])
        correct = (f'SELECT p.FName AS product_dept_name, {metrics} FROM T_SAL_ORDER s '
                   'JOIN ND_V_ProductDepartment p ON s.F_ND_PRODUCTDEPTID=p.FENTRYID GROUP BY p.FName')
        wrong = correct.replace('ND_V_ProductDepartment', 'T_ORG_ORGANIZATIONS_L').replace(
            's.F_ND_PRODUCTDEPTID=p.FENTRYID', 's.FSALEORGID=p.FORGID')
        service.generate_sql = Mock(side_effect=[[{'content': wrong}], [{'content': correct}]])
        service.check_sql = Mock(side_effect=[(wrong, []), (correct, [])])
        with patch('apps.chat.task.llm.trigger_log_error'):
            self.assertEqual(list(service.generate_checked_sql(Mock())), [{'content': correct}])
        self.assertTrue(service.sql_message[0].sqlbot_system)

    def context(self):
        with Session(self.engine) as s:
            return guards.web_context(s, self.user, s.get(Chat, 70), allow_bind=True)

    def test_qingdao_metrics_repair_two_columns_and_render_configured_table(self):
        import json
        from apps.chat.task.llm import LLMService, OperationEnum
        from apps.datasource.models.datasource import CoreTable
        from apps.sales.department_report import REPORT_COLUMNS

        self.preview_fixture()
        service = LLMService.__new__(LLMService)
        service.current_user = self.user
        service.chat_question = SimpleNamespace(question='青岛公司指标完成情况', expanded_keywords='', ai_modal_id=1,
                                               chart_user_question=lambda *_: '展示结果')
        service.sales_context = None
        service.current_logs, service.sql_message, service.chart_message = {}, [], []
        service.chat_question.ai_modal_name = 'fixture'
        service.record = SimpleNamespace(id=71)
        with Session(self.engine) as session, patch('apps.chat.task.llm.start_log'), \
                patch('apps.chat.task.llm.end_log'), patch('apps.chat.task.llm.get_tables_sample_data'), \
                patch('apps.chat.task.llm.get_table_schema', return_value=('', ['T_SAL_ORDER'])) as schema:
            service.ds = session.get(CoreDatasource, 1)
            order = session.get(CoreTable, 10)
            order.custom_comment = ('问指定公司或机构的业绩、指标时，每个产品部门一行。'
                                    '分别列出各产品部门的数量、收入、成本、特别奖励、毛利润、毛利润率。')
            session.commit()
            service.table_name_list = service.choose_table_schema(session)
            self.assertFalse(schema.call_args.kwargs['embedding'])
            self.assertEqual(service.org_report_columns, REPORT_COLUMNS)
            bad = 'SELECT org AS 机构名称, SUM(amount) AS 业绩金额 FROM sales GROUP BY org'
            metrics = ', '.join(f'SUM(s.{key}) AS {key}' for key in list(REPORT_COLUMNS)[1:])
            good = (f'SELECT p.FName AS product_dept_name, {metrics} FROM T_SAL_ORDER s '
                    'JOIN ND_V_ProductDepartment p ON p.FENTRYID=s.F_ND_PRODUCTDEPTID '
                    'WHERE s.FSALEORGID=100101 GROUP BY p.FName')
            service.generate_sql = Mock(side_effect=[[{'content': bad}], [{'content': good}]])
            service.check_sql = Mock(side_effect=[(bad, []), (good, [])])
            service.current_logs[OperationEnum.GENERATE_SQL] = Mock()
            with patch('apps.chat.task.llm.trigger_log_error'), patch('apps.chat.task.llm.save_chart_answer'):
                self.assertEqual(list(service.generate_checked_sql(session)), [{'content': good}])
                self.assertIn('100101', service.sql_message[0].content)
                self.assertIn('数量', service.sql_message[-1].content)
                chart, = service.generate_chart(session, fields=list(REPORT_COLUMNS))
                columns = json.loads(chart['content'])['columns']
                self.assertEqual([c['name'] for c in columns], list(REPORT_COLUMNS.values()))

            order.custom_comment = order.custom_comment.replace('数量、收入、成本、特别奖励、毛利润、毛利润率', '收入')
            session.commit()
            service.choose_table_schema(session)
            self.assertEqual(list(service.org_report_columns.values()), ['产品部门', '收入'])

    def test_history_status_explains_revocation_without_exposing_hidden_records(self):
        self.context()
        response = self.client.get('/chat/list-with-status')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['has_restricted_history'])
        self.assertEqual(len(response.json()['items']), 1)
        self.policy.save('alice', dict(self.values, organizations=[100156]), 1, 1)
        key = self.policy.history_notice_key(21, 1)
        self.assertEqual(self.client.get('/chat/list-with-status').json(),
                         {'items': [], 'has_restricted_history': True, 'history_notice_key': key, 'history_notice_acknowledged': False})
        self.policy.save('alice', dict(self.values, organizations=[100156]), 2, 1)
        self.assertEqual(self.policy.history_notice_key(21, 1), key)
        self.policy.save('alice', dict(self.values, organizations=[100101]), 2, 1)
        self.assertNotEqual(self.client.get('/chat/list-with-status').json()['history_notice_key'], key)
        self.assertNotEqual(self.policy.history_notice_key(21, 2), key)
        self.assertEqual(self.client.get('/chat/list').json(), [])
        self.assertEqual(self.client.get('/chat/70').status_code, 403)
        with Session(self.engine) as session:
            self.assertIsNotNone(session.get(Chat, 70))
            self.assertIsNotNone(session.get(ChatRecord, 71))
        self.user = SimpleNamespace(id=1, oid=1, language='zh-CN')
        self.assertEqual(self.client.get('/chat/list-with-status').json(),
                         {'items': [], 'has_restricted_history': False, 'history_notice_key': None, 'history_notice_acknowledged': False})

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
            exec_sql(ds, 'SELECT F_ND_SPLITAMTLC FROM ND_T_OrderSplitEntry', sales_context=ctx)
            self.assertIn('e.F_UIGP_ORGID IN (100153)', driver.call_args.args[1])
            with self.assertRaises(SalesAccessDenied): exec_sql(ds, 'SELECT * FROM dbo.T_SAL_ORDER')
            with self.assertRaises(SalesAccessDenied):
                exec_sql(ds, 'SELECT * FROM other.dbo.T_SAL_ORDER', sales_context=ctx)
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

    def test_usage_returns_stage_timings_without_prompt_content(self):
        from datetime import datetime, timedelta
        from apps.chat.models.chat_model import OperationEnum
        self.context()
        start = datetime(2026, 10, 13)
        with Session(self.engine) as session:
            session.add(ChatLog(id=900, pid=71, operate=OperationEnum.GENERATE_SQL,
                                start_time=start, finish_time=start + timedelta(seconds=12),
                                messages=[{'content': 'private prompt'}], token_usage={'total_tokens': 20}))
            session.add(ChatLog(id=901, pid=71, operate=OperationEnum.EXECUTE_SQL,
                                start_time=start + timedelta(seconds=12),
                                finish_time=start + timedelta(seconds=12.394)))
            session.commit()
        response = self.client.get('/chat/record/71/usage')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['stage_durations'], {'sql': 12, 'query': 0.39})
        self.assertEqual(response.json()['steps'], [])
        self.assertNotIn('private prompt', response.text)

    def test_analysis_predict_allowed_with_current_scope_and_saved_result(self):
        self.context()
        with self.engine.begin() as db:
            db.execute(update(ChatRecord).where(ChatRecord.id == 71).values(
                chart='{"type":"table"}', question='本机构销售业绩'))
        for action in ('analysis', 'predict'):
            service = Mock()
            service.await_result.return_value = iter(['data:{"type":"' + action + '_finish"}\n\n'])
            with patch('apps.chat.api.chat.LLMService.create', new=AsyncMock(return_value=service)) as create:
                response = self.client.post(f'/chat/record/71/{action}')
            self.assertIn(action + '_finish', response.text)
            context = create.call_args.args[2]._sales_context
            self.assertEqual(context.chat_id, 70)
            self.assertEqual(context.scope.org_ids, (100153,))
            base = service.run_analysis_or_predict_task_async.call_args.args[2]
            self.assertEqual(base.id, 71)
            self.assertEqual(base.data, '{"fields":["org_id"],"data":[{"org_id":100153}]}')

    def test_analysis_predict_denied_before_model_when_scope_changes(self):
        self.context()
        self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
        with patch('apps.chat.api.chat.LLMService.create', new=AsyncMock()) as create:
            for action in ('analysis', 'predict'):
                response = self.client.post(f'/chat/record/71/{action}')
                self.assertIn('"type":"error"', response.text)
            create.assert_not_called()

    def test_analysis_predict_rejects_unbound_foreign_and_wrong_datasource_records(self):
        with patch('apps.chat.api.chat.LLMService.create', new=AsyncMock()) as create:
            for action in ('analysis', 'predict'):
                self.assertIn('"type":"error"', self.client.post(f'/chat/record/71/{action}').text)
            self.context()
            with self.engine.begin() as db:
                db.execute(update(ChatRecord).where(ChatRecord.id == 71).values(datasource=2))
            self.assertIn('"type":"error"', self.client.post('/chat/record/71/analysis').text)
            with self.engine.begin() as db:
                db.execute(update(Chat).where(Chat.id == 70).values(create_by=1))
            self.assertIn('"type":"error"', self.client.post('/chat/record/71/predict').text)
            create.assert_not_called()

    def test_analysis_predict_worker_checks_scope_before_reading_data(self):
        from apps.chat.task.llm import LLMService
        service = LLMService.__new__(LLMService)
        service.sales_context = self.context()
        service.record = SimpleNamespace(datasource=1)
        service.save_error = Mock()
        self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
        with patch('apps.chat.task.llm.get_chat_chart_data') as data:
            for generate in (service.generate_analysis, service.generate_predict):
                with self.assertRaises(SalesAccessDenied): list(generate(Mock()))
            data.assert_not_called()

    def test_analysis_predict_delivery_rechecks_revoked_scope(self):
        from apps.chat.task.llm import LLMService
        service = LLMService.__new__(LLMService)
        service.sales_context = self.context()
        service.ds = SimpleNamespace(id=1)
        service.is_running = Mock(return_value=False)
        for action in ('analysis', 'predict'):
            service.chunk_list = ['data:{"type":"' + action + '-result","content":"private result"}\n\n']
            if action == 'analysis':
                self.policy.save('alice', dict(self.values, organizations=[100101]), 1, 1)
            result = ''.join(service.await_result())
            self.assertNotIn('private result', result)
            self.assertIn('sales_scope_changed', result)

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
                exec_sql(SimpleNamespace(id=1), "SELECT COUNT(*) FROM T_HR_EMPINFO WHERE F_SHXI_TEXT_QTR='Tanya Chen'", sales_context=self.context())
            self.assertEqual(caught.exception.code, 'sales_employee_denied')
            execute.assert_not_called()


if __name__ == '__main__': unittest.main()
