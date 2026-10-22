import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from apps.mcp.sales_access import SalesAccessDenied, SalesQueryRejected, SalesScope
from apps.mcp.sales_dataset import compile_scoped_sql
from apps.sales.notices import check_question_scope, sales_notice, failure_response


class SalesNoticeTests(unittest.TestCase):
    def setUp(self):
        self.scope = SalesScope('alice', 1, (100101, 100103))

    def test_explicit_unapproved_org_has_actionable_notice(self):
        with self.assertRaises(SalesAccessDenied) as caught:
            check_question_scope('南京机构今年的销售业绩', self.scope)
        notice = sales_notice(caught.exception)
        self.assertEqual(notice['code'], 'sales_org_denied')
        self.assertIn('青岛公司、济南公司', notice['message'])
        self.assertNotIn('traceback', notice)
        self.assertIn('联系管理员', notice['message'])

    def test_authorized_all_and_customer_city_are_not_misclassified(self):
        check_question_scope('济南机构今年的销售数据', self.scope)
        check_question_scope('南京客户的销售数据', self.scope)
        check_question_scope('南京公司销售业绩', SalesScope('all', 1, None))
        with self.assertRaises(SalesAccessDenied):
            check_question_scope('对比青岛公司与南京公司', self.scope)

    def test_unrecognized_wording_still_cannot_escape_sql_scope(self):
        check_question_scope('查询所有地区', self.scope)
        sql = compile_scoped_sql('SELECT * FROM T_HR_EMPINFO WHERE F_UIGP_ORGID=100156', self.scope)
        self.assertIn('r.F_UIGP_ORGID IN (100101, 100103)', sql)

    def test_rejected_sql_is_not_reported_as_missing_permission(self):
        with self.assertRaises(SalesQueryRejected) as caught:
            compile_scoped_sql('SELECT secret_function() FROM wecom_sales_split', self.scope)
        response = failure_response(caught.exception)
        self.assertEqual(response['error'], 'sales_query_unsupported')
        self.assertNotIn('secret_function', str(response))
        self.assertIn('不代表你的组织权限被取消', response['notice']['message'])

    def test_internal_exception_details_never_enter_public_notice(self):
        for code in ('sales_access_denied', 'sales_scope_changed', 'sales_query_failed', 'sales_model_unavailable', 'unknown'):
            notice = sales_notice(SalesAccessDenied('private host/password/SQL', code=code))
            self.assertNotIn('private', str(notice))
            self.assertEqual(notice['type'], 'sales-notice')

    def test_model_connection_failure_does_not_blame_question_or_expose_details(self):
        notice = sales_notice(code='sales_model_unavailable')
        self.assertIn('模型服务', notice['title'])
        self.assertIn('无需修改问题描述', notice['message'])


if __name__ == '__main__': unittest.main()
