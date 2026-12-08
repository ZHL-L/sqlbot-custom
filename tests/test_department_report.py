import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from apps.mcp.sales_access import SalesQueryRejected
from apps.sales.department_report import (REPORT_COLUMNS, annual_order_source, is_department_report, report_table,
                                         uses_department_grain, validate_department_sql)


class DepartmentReportTests(unittest.TestCase):
    def test_two_summary_questions_use_the_full_table(self):
        for question in ('今年各产品部门的指标完成情况', '1至5月各产品部门业绩汇总',
                         '1~5月份指标完成情况及业绩汇总', '今年指标完成情况', '业绩汇总',
                         '深圳机构内各产品部门的业绩汇总', '公司事务部业绩汇总'):
            self.assertTrue(is_department_report(question))
        for question in ('按员工的业绩汇总', '深圳公司各业务员业绩', '各机构业绩',
                         '按销售组织统计业绩汇总', '订单数量'):
            self.assertFalse(is_department_report(question))
        self.assertFalse(is_department_report('各产品部门业绩汇总，只看收入'))
        self.assertTrue(uses_department_grain('1~5月业绩汇总，只看收入'))

    def test_named_company_uses_datasource_notes_for_implicit_grain(self):
        for question in ('深圳公司1~5月份指标完成情况及业绩汇总', '深圳机构的业绩', '深圳分公司的指标'):
            self.assertFalse(uses_department_grain(question), question)
        self.assertTrue(is_department_report('深圳公司各产品部门的业绩汇总'))

    def test_department_dimension_follows_sql_through_ctes(self):
        sql = ('WITH base AS (SELECT p.FName dept, s.FSALEORGID org_id '
               'FROM T_SAL_ORDER s JOIN ND_V_ProductDepartment p ON s.F_ND_PRODUCTDEPTID=p.FENTRYID) '
               'SELECT dept AS product_dept_name, COUNT(*) AS qty FROM base GROUP BY dept')
        validate_department_sql(sql, False)
        for wrong in (sql.replace('ND_V_ProductDepartment', 'T_ORG_ORGANIZATIONS_L'),
                      sql.replace('BY dept', 'BY dept, org_id'),
                      sql.replace('SELECT dept AS', 'SELECT MAX(dept) AS').replace('BY dept', 'BY org_id')):
            with self.assertRaises(SalesQueryRejected):
                validate_department_sql(wrong, False)

    def test_table_contains_all_metrics_in_order_and_preserves_month(self):
        table = report_table(['月份', *reversed(REPORT_COLUMNS)], '汇总')
        self.assertEqual([c['name'] for c in table['columns']],
                         ['产品部门', '数量', '收入', '成本', '特别奖励', '毛利润', '毛利润率', '月份'])

    def test_sql_server_brackets_preserve_department_and_organization_lineage(self):
        metrics = ', '.join('COUNT(*) AS [' + field + ']' for field in list(REPORT_COLUMNS)[1:])
        sql = ('WITH [OrderBase] AS (SELECT [so].[F_ND_PRODUCTDEPTID], [so].[FSALEORGID] '
               'FROM [dbo].[T_SAL_ORDER] [so]) '
               f'SELECT TOP 1000 [p.d].[FName] AS [product_dept_name], {metrics} '
               'FROM [OrderBase] [ob] JOIN [dbo].[ND_V_ProductDepartment] [p.d] '
               'ON [ob].[F_ND_PRODUCTDEPTID] = [p.d].[FENTRYID] GROUP BY [p.d].[FName]')
        validate_department_sql(sql, True)
        for wrong in (sql.replace('ND_V_ProductDepartment', 'T_ORG_ORGANIZATIONS_L'),
                      sql + ', [ob].[FSALEORGID]'):
            with self.assertRaises(SalesQueryRejected):
                validate_department_sql(wrong, True)

    def test_partial_projection_requires_sql_repair(self):
        with self.assertRaisesRegex(SalesQueryRejected, '数量'):
            report_table(['product_dept_name', 'gross_profit'], '汇总')

    def test_annual_source_accepts_equivalent_aliases_and_filters(self):
        source = annual_order_source('青岛公司本年指标完成情况', 2026)
        aliased = source.replace('o.FID, o.F_ND_CASEID, o.F_ND_PRODUCTDEPTID',
            '[o].[FID] AS [FID], [o].[F_ND_CASEID] AS [F_ND_CASEID], '
            '[o].[F_ND_PRODUCTDEPTID] AS [F_ND_PRODUCTDEPTID]')
        query = ('WITH report_orders AS ({}) SELECT p.FName AS product_dept_name '
                 'FROM report_orders r JOIN ND_V_ProductDepartment p '
                 'ON r.F_ND_PRODUCTDEPTID=p.FENTRYID GROUP BY p.FName')
        for equivalent in (aliased, aliased.replace('pr.', 'req.').replace(' AS pr', ' AS req')
                           .replace('o.FSALEORGID IN (100101)', 'o.FSALEORGID = 100101')):
            validate_department_sql(query.format(equivalent), False, annual_source=source)
        for incorrect in (aliased.replace('pr.F_ND_CASEID = o.F_ND_CASEID', 'pr.F_ND_CASEID = pr.F_ND_CASEID'),
                          aliased.replace('2026-01-01', '2025-01-01'), aliased.replace('100101', '100155')):
            with self.assertRaises(SalesQueryRejected):
                validate_department_sql(query.format(incorrect), False, annual_source=source)

    def test_named_annual_orders_are_scoped_by_approval_date_and_organization(self):
        for question, org, year in [('广州公司今年的指标完成情况', 264946, 2026),
                                    ('深圳机构去年的业绩汇总', 100155, 2025),
                                    ('青岛公司2024年指标完成情况', 100101, 2024)]:
            source = annual_order_source(question, 2026)
            self.assertIn(f'o.FSALEORGID IN ({org})', source)
            self.assertIn(f"MIN(pr.FAPPROVEDATE) >= '{year}-01-01'", source)
            self.assertIn(f"MAX(pr.FAPPROVEDATE) < '{year+1}-01-01'", source)
            sql = (f'WITH report_orders AS ({source}) SELECT p.FName AS product_dept_name '
                   'FROM report_orders AS o JOIN ND_V_ProductDepartment AS p '
                   'ON o.F_ND_PRODUCTDEPTID=p.FENTRYID GROUP BY p.FName')
            validate_department_sql(sql, False, annual_source=source)
            for wrong in (sql.replace('pr.FAPPROVEDATE', 'o.FDATE'),
                          sql.replace(f'IN ({org})', 'IN (1)'),
                          sql.replace('FROM report_orders AS o', 'FROM T_SAL_ORDER AS o')):
                with self.assertRaises(SalesQueryRejected):
                    validate_department_sql(wrong, False, annual_source=source)
        for question in ('广州公司指标完成情况', '广州公司今年1至5月业绩', '广州公司今年同比去年业绩'):
            self.assertIsNone(annual_order_source(question, 2026))
