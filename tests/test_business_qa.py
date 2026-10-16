import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, MagicMock, AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
os.environ['LOG_FORMAT'] = '%(levelname)s %(message)s'
_cwd = Path.cwd()
os.chdir(Path(__file__).resolve().parents[1] / 'backend')
try:
    import main  # Match production import order of the upstream cyclic modules.
finally:
    os.chdir(_cwd)

from apps.datasource.qa_checks import CaseInput, evaluate


class ResultChecks(unittest.TestCase):
    def case(self, **kwargs):
        return CaseInput(name='case', question='question', required_columns=['number', 'amount'], **kwargs)

    def result(self, rows):
        return dict(fields=['number', 'amount'], data=rows)

    def test_columns_and_zero_rows_are_independent(self):
        out = evaluate(self.case(minimum_rows=1), self.result([]))
        self.assertEqual(out['status'], 'failed')
        self.assertTrue(out['checks'][0]['passed'])
        self.assertFalse(out['checks'][1]['passed'])

    def test_missing_column_is_not_silently_accepted(self):
        self.assertEqual(evaluate(self.case(), dict(fields=['number'], data=[]))['status'], 'failed')

    def test_exclusions_only_apply_to_configured_case(self):
        result = self.result([dict(number=' Steven.Gong ', amount=0)])
        self.assertEqual(evaluate(self.case(), result)['status'], 'passed')
        excluded = self.case(excluded_column='number', excluded_values=['steven.gong'])
        self.assertEqual(evaluate(excluded, result)['status'], 'failed')

    def test_name_separator_matching_is_explicit_and_configurable(self):
        result = self.result([dict(number='Steven Gong', amount=0)])
        case = self.case(excluded_column='number', excluded_values=['steven.gong'])
        self.assertEqual(evaluate(case, result)['status'], 'passed')
        case.ignore_name_separators = True
        self.assertEqual(evaluate(case, result)['status'], 'failed')

    def test_reference_ignores_order_and_numeric_representation(self):
        actual = self.result([dict(number='002', amount='2.00'), dict(number='001', amount='1.001')])
        expected = self.result([dict(number='001', amount=1), dict(number='002', amount=2)])
        self.assertEqual(evaluate(self.case(key_columns=['number']), actual, expected)['status'], 'passed')

    def test_reference_detects_missing_extra_and_wrong_amount(self):
        actual = self.result([dict(number='001', amount=2), dict(number='003', amount=0)])
        expected = self.result([dict(number='001', amount=1), dict(number='002', amount=0)])
        report = evaluate(self.case(key_columns=['number']), actual, expected)
        check = report['checks'][-1]
        self.assertEqual(report['status'], 'failed')
        self.assertEqual(check['missing_keys'], [['002']])
        self.assertEqual(check['extra_keys'], [['003']])
        self.assertEqual(check['differences'][0]['column'], 'amount')

    def test_duplicate_and_null_keys_are_errors(self):
        for rows in ([dict(number='001', amount=0)] * 2, [dict(number=None, amount=0)]):
            self.assertEqual(evaluate(self.case(key_columns=['number']), self.result(rows),
                self.result([]))['status'], 'failed')

    def test_null_is_not_zero_and_numeric_keys_keep_leading_zeroes(self):
        report = evaluate(self.case(key_columns=['number']), self.result([dict(number='01', amount=None)]),
            self.result([dict(number='01', amount=0)]))
        self.assertEqual(report['status'], 'failed')
        report = evaluate(self.case(key_columns=['number']), self.result([dict(number='01', amount=0)]),
            self.result([dict(number='1', amount=0)]))
        self.assertEqual(report['status'], 'failed')

    def test_truncation_cannot_pass_and_preview_is_bounded(self):
        for result in (dict(self.result([]), limit=1000), self.result([dict(number=i, amount=0) for i in range(1000)])):
            report = evaluate(self.case(), result)
            self.assertEqual(report['status'], 'inconclusive')
            self.assertLessEqual(len(report['sample']), 100)

    def test_configuration_rejects_vacuous_or_invalid_checks(self):
        for kwargs in ({}, {'reference_sql': 'SELECT 1'}, {'excluded_values': ['a']}, {'required_columns': [' ']},
                       {'required_columns': ['a'], 'tolerance': float('nan')}):
            with self.assertRaises(ValueError):
                CaseInput(name='test', question='test', **kwargs)


class ApiTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from sqlalchemy import create_engine, insert
        from sqlalchemy.dialects.postgresql import JSONB
        from sqlalchemy.ext.compiler import compiles
        from sqlalchemy.pool import StaticPool
        from sqlmodel import Session
        from apps.datasource.api.business_qa import router
        from apps.datasource.qa_tables import metadata
        from apps.datasource.models.datasource import CoreDatasource
        from apps.system.models.user import UserModel
        from common.core.deps import get_current_user, get_current_assistant
        from common.core.db import get_session
        @compiles(JSONB, 'sqlite')
        def json_type(element, compiler, **kwargs):
            return 'JSON'
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        metadata.create_all(self.engine)
        for model in (UserModel, CoreDatasource): model.__table__.create(self.engine)
        with self.engine.begin() as conn:
            conn.execute(insert(UserModel).values(id=1, account='admin', name='Admin', email='a@example.invalid', password='unused', oid=1, status=1))
            for ds_id in (1, 2):
                conn.execute(insert(CoreDatasource).values(id=ds_id, name='Test', type='sqlServer', configuration='unused', create_by=1, oid=ds_id, recommended_config=1))
        self.user = SimpleNamespace(id=1, oid=1)
        self.assistant = None
        app = FastAPI()
        app.include_router(router)
        def session_dep():
            with Session(self.engine) as session: yield session
        app.dependency_overrides[get_session] = session_dep
        app.dependency_overrides[get_current_user] = lambda: self.user
        app.dependency_overrides[get_current_assistant] = lambda: self.assistant
        self.client = TestClient(app)
        self.body = dict(name='Test', question='Question', required_columns=['number'])

    def tearDown(self):
        self.client.close()
        self.engine.dispose()

    def create(self):
        response = self.client.post('/business-qa/sources/1/cases', json=self.body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['id']

    def test_admin_only_and_workspace_isolation(self):
        case_id = self.create()
        self.assertEqual(self.client.get('/business-qa/sources/2/cases').status_code, 404)
        self.user.oid = 2
        self.assertEqual(self.client.post(f'/business-qa/cases/{case_id}/run').status_code, 404)
        self.user.id = 21
        self.assertEqual(self.client.get('/business-qa/sources/1/cases').status_code, 403)
        self.user.id, self.user.oid = 1, 1
        self.assistant = object()
        self.assertEqual(self.client.get('/business-qa/sources/1/cases').status_code, 403)
        self.assistant = None
        self.assertEqual(self.client.get('/business-qa/sources/1/cases', headers={'X-SQLBOT-ASK-TOKEN': 'test'}).status_code, 403)

    def test_validation_crud_and_error_run_persistence(self):
        case_id = self.create()
        self.assertEqual(self.client.put(f'/business-qa/cases/{case_id}', json={**self.body, 'name': 'Updated'}).status_code, 200)
        with patch('apps.datasource.qa_runner.run_case', side_effect=ValueError('test failure')):
            result = self.client.post(f'/business-qa/cases/{case_id}/run')
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()['status'], 'error')
        self.assertEqual(result.json()['config']['name'], 'Updated')
        with patch('apps.sales.policy.get_policy', return_value=SimpleNamespace(protects=lambda _: False)):
            history = self.client.get(f'/business-qa/cases/{case_id}/runs').json()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]['error'], 'test failure')
        self.assertEqual(self.client.delete(f'/business-qa/cases/{case_id}').status_code, 200)
        self.assertEqual(self.client.get('/business-qa/sources/1/cases').json(), [])

    def test_readonly_sql_and_concurrent_run_guard(self):
        from apps.datasource.api.business_qa import execution_slot
        with patch('apps.db.db.check_sql_read', return_value=(False, 'write statement')):
            response = self.client.post('/business-qa/sources/1/cases', json={**self.body,
                'reference_sql': 'DELETE FROM test', 'key_columns': ['number']})
        self.assertEqual(response.status_code, 422)
        case_id = self.create()
        with execution_slot:
            self.assertEqual(self.client.post(f'/business-qa/cases/{case_id}/run').status_code, 409)
        self.assertEqual(self.client.post('/business-qa/sources/1/cases', json=dict(name='x', question='x')).status_code, 422)


class PipelineTests(unittest.TestCase):
    def test_reuses_pipeline_current_metadata_and_scoped_reference_executor(self):
        from apps.datasource.qa_runner import run_case
        from apps.chat.models.chat_model import ChatFinishStep
        session = MagicMock()
        metadata_row = MagicMock()
        metadata_row.model_dump.return_value = dict(id=1, custom_comment='old rule')
        session.execute.return_value.scalars.return_value = [metadata_row]
        session.add.side_effect = lambda chat: setattr(chat, 'id', 70)
        service = MagicMock()
        service.record.id = 71
        service.run_task.return_value = [dict(success=True, sql='SELECT number, amount FROM t',
            data=dict(fields=['number', 'amount'], data=[dict(number='001', amount=10)]))]
        service.execute_sql.return_value = dict(fields=['number', 'amount'], data=[dict(number='001', amount=10)])
        ds = SimpleNamespace(id=1, type_name='SQL Server', table_relation=[])
        user = SimpleNamespace(id=1, oid=1)
        case = CaseInput(name='test', question='Question', reference_sql='SELECT number, amount FROM t', key_columns=['number'])
        with patch('apps.datasource.qa_runner.check_sql_read', return_value=(True, '')), \
             patch('apps.datasource.qa_runner.web_context', return_value=service.sales_context), \
             patch('apps.datasource.qa_runner.LLMService.create', new_callable=AsyncMock, return_value=service) as create:
            report = run_case(session, user, ds, case)
            self.assertEqual(report['status'], 'passed')
            self.assertEqual(session.add.call_args.args[0].chat_type, 'qa-test')
            service.run_task.assert_called_with(in_chat=False, stream=False, finish_step=ChatFinishStep.QUERY_DATA, return_img=False)
            service.execute_sql.assert_called_with(case.reference_sql)
            self.assertIs(create.call_args.args[2]._sales_context, service.sales_context)
            self.assertTrue(create.call_args.kwargs['embedding'])
            metadata_row.model_dump.return_value = dict(id=1, custom_comment='new rule')
            newer = run_case(session, user, ds, case)
            self.assertNotEqual(report['schema_fingerprint'], newer['schema_fingerprint'])
            self.assertEqual(session.add.call_count, 2)
            service.execute_sql.side_effect = ValueError('reference unavailable')
            failed = run_case(session, user, ds, case)
            self.assertEqual(failed['status'], 'error')
            self.assertEqual(failed['chat_id'], '70')
            self.assertTrue(failed['sql'])

    def test_rejected_reference_never_calls_model(self):
        from apps.datasource.qa_runner import run_case
        with patch('apps.datasource.qa_runner.check_sql_read', return_value=(False, 'write')), \
             patch('apps.datasource.qa_runner.LLMService.create', new_callable=AsyncMock) as create:
            with self.assertRaises(ValueError):
                run_case(MagicMock(), MagicMock(), MagicMock(), CaseInput(name='x', question='x',
                    reference_sql='DELETE FROM t', key_columns=['id']))
            create.assert_not_called()


if __name__ == '__main__':
    unittest.main()
