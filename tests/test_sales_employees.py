import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from apps.mcp.sales_access import SalesScope, SalesAccessDenied
from apps.sales.employees import check_employee_question, check_employee_sql
from apps.sales.notices import sales_notice


class EmployeeScopeTests(unittest.TestCase):
    def setUp(self):
        self.scope = SalesScope('alice', 1, (100101, 100103))
        self.rows = [dict(employee_id=1, employee_name='Tanya Chen', org_id=100156),
                     dict(employee_id=2, employee_name='Emily Yu', org_id=100101)]
        self.loader = patch('apps.sales.employees.load_directory', return_value=self.rows)
        self.loader.start()
        self.addCleanup(self.loader.stop)

    def assert_denied(self, action):
        with self.assertRaises(SalesAccessDenied) as caught:
            action()
        notice = sales_notice(caught.exception)
        self.assertEqual(notice['code'], 'sales_employee_denied')
        self.assertIn('不表示该业务员的业绩为 0', notice['message'])
        self.assertIn('青岛公司、济南公司', notice['message'])
        self.assertNotIn('南京', notice['message'])

    def test_names_aliases_case_and_comparisons(self):
        for question in ('tanya今年的业绩', 'TANYA CHEN的业绩', 'tanya.chen业绩',
                         '对比Emily Yu与Tanya Chen今年业绩'):
            with self.subTest(question=question):
                self.assert_denied(lambda: check_employee_question(question, self.scope, None))

    def test_allowed_zero_unknown_and_substrings_are_not_permission_errors(self):
        for question in ('emily今年的业绩', 'Unknown今年业绩', 'tanyaaaa的业绩', '今年业绩'):
            check_employee_question(question, self.scope, None)
        check_employee_question('tanya业绩', SalesScope('all', 1, None), None)

    def test_ambiguous_first_name_requests_clarification_without_disclosing_directory(self):
        self.rows.append(dict(employee_id=3, employee_name='Tanya Wang', org_id=100101))
        with self.assertRaises(SalesAccessDenied) as caught:
            check_employee_question('tanya业绩', self.scope, None)
        self.assertEqual(caught.exception.code, 'sales_employee_ambiguous')
        self.assertNotIn('Wang', str(sales_notice(caught.exception)))
        check_employee_question('Tanya Wang业绩', self.scope, None)
        self.assert_denied(lambda: check_employee_question('Tanya Chen业绩', self.scope, None))

    def test_sql_zero_filling_ctes_case_and_ids_are_checked_before_execution(self):
        for condition in ("employee_name=N'Tanya Chen'", "LOWER(employee_name) LIKE '%tanya%'",
                          "employee_name IN ('Emily Yu', 'Tanya Chen')", 'employee_id=1',
                          "'Tanya Chen'=employee_name"):
            sql = ("WITH monthly AS (SELECT SUM(CASE WHEN " + condition +
                   " THEN split_amount ELSE 0 END) AS total FROM wecom_sales_split) "
                   "SELECT COALESCE(total,0) FROM monthly")
            self.assert_denied(lambda: check_employee_sql(sql, self.scope, None))

    def test_exclusions_and_actual_zero_results_are_not_overridden(self):
        for sql in ("SELECT * FROM wecom_sales_split WHERE employee_name <> 'Tanya Chen'",
                    "SELECT * FROM wecom_sales_split WHERE employee_name NOT IN ('Tanya Chen')",
                    "SELECT * FROM wecom_sales_split WHERE employee_name NOT LIKE '%tanya%'",
                    "SELECT COALESCE(SUM(split_amount),0) FROM wecom_sales_split WHERE employee_name='Emily Yu'"):
            check_employee_sql(sql, self.scope, None)

    def test_real_employee_columns_and_split_ids_are_checked(self):
        for sql in ("SELECT * FROM T_HR_EMPINFO e WHERE e.F_SHXI_TEXT_QTR=N'Tanya Chen'",
                    "SELECT * FROM T_HR_EMPINFO e WHERE e.FID=1",
                    "SELECT * FROM ND_T_OrderSplitEntry s WHERE s.F_ND_SPLITEMPID=1"):
            self.assert_denied(lambda: check_employee_sql(sql, self.scope, None))
        check_employee_sql('SELECT * FROM T_SAL_ORDER h WHERE h.FID=1', self.scope, None)


if __name__ == '__main__': unittest.main()
