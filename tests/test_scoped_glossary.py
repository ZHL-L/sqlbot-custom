"""No model calls or live business data; test glossary selection and prompt assembly."""
import ast
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from sqlalchemy import select, text
from sqlalchemy.dialects import postgresql
from apps.terminology.models.terminology_model import Terminology

source = Path(__file__).resolve().parents[1] / 'backend/apps/terminology/curd/terminology.py'
tree = ast.parse(source.read_text(encoding='utf-8'))
functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and
             n.name in ('scoped_glossary', 'get_terminology_template')]
# Keep the real functions, without loading model providers or app startup.
ns = dict(select=select, text=text, Terminology=Terminology)
exec(compile('from __future__ import annotations\n' + '\n'.join(ast.unparse(n) for n in functions),
             str(source), 'exec'), ns)


class GlossaryTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.session.execute.return_value.all.return_value = [
            SimpleNamespace(word='公司注册数量', description='按确认日期筛选，整单比例分摊')]

    def test_paraphrased_question_receives_scoped_metric(self):
        lookup = Mock(return_value=[])
        ns.update(select_terminology_by_word=lookup, to_xml_string=str,
                  get_base_terminology_template=lambda: '{terminologies}')
        prompt, items = ns['get_terminology_template'](
            self.session, '7月份每个注册地注册的公司数量,注册地,公司数量,机构分类', 1, 1)
        self.assertIn('整单比例分摊', prompt)
        self.assertEqual(items[0]['words'], ['公司注册数量'])

    def test_datasource_scope_is_enforced_in_database_query(self):
        ns['scoped_glossary'](self.session, 7, 9)
        stmt, params = self.session.execute.call_args.args
        compiled = stmt.compile(dialect=postgresql.dialect())
        sql = str(compiled)
        self.assertIn('terminology.oid =', sql)
        self.assertIn('terminology.enabled = true', sql)
        self.assertIn('terminology.pid IS NULL', sql)
        self.assertIn('terminology.advanced_application IS NULL', sql)
        self.assertIn('terminology.specific_ds = true', sql)
        self.assertEqual(params, {'glossary_ds': 9})
        self.assertIn(7, compiled.params.values())

    def test_application_scope_does_not_fall_back_to_datasource(self):
        ns['scoped_glossary'](self.session, 7, 9, 12)
        stmt, params = self.session.execute.call_args.args
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.assertIn('terminology.advanced_application =', str(compiled))
        self.assertIn(12, compiled.params.values())
        self.assertEqual(params, {})

    def test_large_glossary_uses_existing_retrieval_without_truncation(self):
        row = SimpleNamespace(word='x', description='test')
        self.session.execute.return_value.all.return_value = [row] * 21
        self.assertEqual(ns['scoped_glossary'](self.session, 1, 1), [])
        self.session.execute.return_value.all.return_value = [
            SimpleNamespace(word='x', description='x' * 12001)]
        self.assertEqual(ns['scoped_glossary'](self.session, 1, 1), [])

    def test_no_unscoped_load_and_no_duplicate_metric(self):
        self.assertEqual(ns['scoped_glossary'](self.session, 1, None), [])
        self.session.execute.assert_not_called()
        ns.update(select_terminology_by_word=Mock(return_value=[
            {'words': ['公司注册数量'], 'description': '按确认日期筛选，整单比例分摊'}]),
            to_xml_string=str, get_base_terminology_template=lambda: '{terminologies}')
        _, items = ns['get_terminology_template'](self.session, '公司注册数量', 1, 1)
        self.assertEqual(len(items), 1)


if __name__ == '__main__':
    unittest.main()
