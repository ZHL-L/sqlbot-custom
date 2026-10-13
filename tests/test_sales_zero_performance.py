"""Execute compiled employee-complete performance SQL on an isolated fixture."""
import sqlite3
import sys
import unittest
from pathlib import Path

import sqlglot

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from apps.mcp.sales_access import SalesScope, SalesAccessDenied
from apps.mcp.sales_dataset import compile_scoped_sql


MONTHLY_SQL = """
WITH normalized AS (
  SELECT FID,F_ND_SPLITEMPID,F_ND_SPLITAMTLC,F_ND_SPLITRATE,
    SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS total_rate
  FROM ND_T_OrderSplitEntry
), business_rows AS (
  SELECT e.FID AS employee_id, s.F_ND_SPLITAMTLC AS split_amount,
    1.0*s.F_ND_SPLITRATE/NULLIF(s.total_rate,0)*COALESCE(h.F_UIGP_DECIMAL_83G,0) AS refund_share,
    h.F_UIGP_CHECKBOX_QTR AS has_refund,p.FAPPROVEDATE AS approval_date,
    p.F_ND_CONFIRMDATE AS confirm_date,p.F_ND_FINISHSTATUS AS finish_status
  FROM normalized s JOIN T_HR_EMPINFO e ON e.FID=s.F_ND_SPLITEMPID
  JOIN T_SAL_ORDER h ON h.FID=s.FID LEFT JOIN T_PUR_REQUISITION p ON p.F_ND_CASEID=h.F_ND_CASEID
  WHERE e.FFORBIDSTATUS='A' AND e.F_UIGP_CHECKBOX_83G=1
), events AS (
  SELECT employee_id, approval_date AS event_date,
    CASE WHEN has_refund='1' THEN split_amount-refund_share ELSE split_amount END AS amount
  FROM business_rows
  UNION ALL
  SELECT employee_id, confirm_date AS event_date, refund_share AS amount
  FROM business_rows WHERE has_refund='1' AND finish_status='C'
), monthly AS (
  SELECT employee_id, SUM(amount) AS amount FROM events
  WHERE event_date >= '2026-07-01' AND event_date < '2026-08-01'
  GROUP BY employee_id
)
SELECT e.FID, COALESCE(m.amount,0) AS performance_amount
FROM T_HR_EMPINFO e LEFT JOIN monthly m ON m.employee_id=e.FID
WHERE e.FFORBIDSTATUS='A' AND e.F_UIGP_CHECKBOX_83G=1
"""


class ZeroPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.scope = SalesScope('alice', 1, (10,))
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.execute("ATTACH ':memory:' AS dbo")
        self.db.executescript("""
          CREATE TABLE dbo.T_HR_EMPINFO(FID,F_SHXI_TEXT_QTR,F_UIGP_ORGID,FFORBIDSTATUS,F_UIGP_CHECKBOX_83G);
          INSERT INTO dbo.T_HR_EMPINFO VALUES
            (1,'Never sold',10,'A',1),(2,'Prior month',10,'A',1),
            (3,'Net zero',10,'A',1),(4,'Positive',10,'A',1),(5,'Negative',10,'A',1),
            (6,'Disabled B',10,'B',1),(7,'Disabled b',10,'b',1),(8,'Unknown',10,NULL,1),
            (9,'Other status',10,'X',1),(10,'Opt out',10,'A',0),(11,'Unknown flag',10,'A',NULL),
            (12,'Hidden zero',20,'A',1),(13,'Refund only',10,'A',1),(14,'August only',10,'A',1);
          CREATE TABLE dbo.T_ORG_ORGANIZATIONS_L(FORGID,FNAME,FLOCALEID);
          INSERT INTO dbo.T_ORG_ORGANIZATIONS_L VALUES(10,'Visible',2052),(20,'Hidden',2052);
          CREATE TABLE dbo.ND_T_OrderSplitEntry(FID,FEntryID,F_ND_SPLITEMPID,F_ND_SPLITAMTLC,F_ND_SPLITRATE);
          INSERT INTO dbo.ND_T_OrderSplitEntry VALUES
            (1,1,2,100,100),(2,2,3,100,100),(3,3,3,-100,100),(4,4,4,60,60),
            (4,5,6,40,40),(5,6,5,-50,100),(6,7,13,100,100),(7,8,14,100,100);
          CREATE TABLE dbo.T_SAL_ORDER(FID,FBILLNO,FDATE,F_UIGP_DECIMAL_83G,F_UIGP_CHECKBOX_QTR,F_ND_CASEID,F_ND_COMPANYNAME);
          INSERT INTO dbo.T_SAL_ORDER VALUES
            (1,'PRIOR','2026-06-01',0,'0',1,'test'),(2,'PLUS','2026-07-01',0,'0',2,'test'),
            (3,'MINUS','2026-07-31',0,'0',3,'test'),(4,'SHARED','2026-07-01',20,'1',4,'test'),
            (5,'NEGATIVE','2026-07-01',0,'0',5,'test'),(6,'REFUND','2026-06-01',20,'1',6,'test'),
            (7,'AUGUST','2026-08-01',0,'0',7,'test');
          CREATE TABLE dbo.T_PUR_REQUISITION(F_ND_CASEID,FAPPROVEDATE,F_ND_FINISHSTATUS,F_ND_CONFIRMDATE);
          INSERT INTO dbo.T_PUR_REQUISITION VALUES
            (1,'2026-06-01','C','2026-06-02'),(2,'2026-07-01','C','2026-07-02'),
            (3,'2026-07-31','C','2026-08-01'),(4,'2026-07-01','C','2026-08-01'),
            (5,'2026-07-01','C','2026-07-02'),(6,'2026-06-01','C','2026-07-15'),
            (7,'2026-08-01','C','2026-08-02');
        """)

    def query(self, sql, scope=None):
        secured = compile_scoped_sql(sql, scope or self.scope)
        return self.db.execute(sqlglot.transpile(secured, read='tsql', write='sqlite')[0]).fetchall()

    def test_zero_includes_never_sold_no_july_events_and_cancellation(self):
        sql = MONTHLY_SQL + ' AND COALESCE(m.amount,0)=0 ORDER BY e.FID'
        self.assertEqual(self.query(sql), [(1,0),(2,0),(3,0),(14,0)])
        self.assertEqual(self.query(sql, SalesScope('all', 1, None)),
                         [(1,0),(2,0),(3,0),(12,0),(14,0)])

    def test_full_employee_totals_keep_negative_and_separate_refund_dates(self):
        self.assertEqual(self.query(MONTHLY_SQL + ' ORDER BY e.FID'),
                         [(1,0),(2,0),(3,0),(4,48),(5,-50),(13,20),(14,0)])

    def test_business_eligibility_can_change_without_changing_permission_code(self):
        self.assertEqual(self.query("SELECT FID FROM T_HR_EMPINFO WHERE FFORBIDSTATUS='B'"), [(6,)])
        self.assertEqual(self.query("SELECT FID FROM T_HR_EMPINFO WHERE F_UIGP_CHECKBOX_83G=0"), [(10,)])
        # SQL supplied by the model can change business eligibility; org isolation remains.
        changed = MONTHLY_SQL.replace("e.FFORBIDSTATUS='A'", "e.FFORBIDSTATUS='B'")
        self.assertEqual(self.query(changed + ' ORDER BY e.FID'), [(6,32)])
        for status, enabled in [('B',1),('b',1),(None,1),('X',1),('A',0),('A',None),('A',2)]:
            with self.subTest(status=status, enabled=enabled):
                self.db.execute('UPDATE dbo.T_HR_EMPINFO SET FFORBIDSTATUS=?, F_UIGP_CHECKBOX_83G=? WHERE FID=6',
                                (status, enabled))
                self.assertEqual(dict(self.query(MONTHLY_SQL + ' ORDER BY e.FID'))[4], 48)

    def test_directory_does_not_depend_on_order_or_organization_translation(self):
        self.db.execute('DELETE FROM dbo.T_ORG_ORGANIZATIONS_L WHERE FORGID=10')
        self.assertEqual(self.query('SELECT e.FID,o.FNAME FROM T_HR_EMPINFO e LEFT JOIN '
                                   'T_ORG_ORGANIZATIONS_L o ON o.FORGID=e.F_UIGP_ORGID WHERE e.FID=1'),
                         [(1,None)])
        self.assertEqual(dict(self.query(MONTHLY_SQL + ' ORDER BY e.FID'))[4], 48)

    def test_employee_table_is_scoped_and_physical_access_remains_denied(self):
        self.assertEqual(self.query('SELECT FID FROM T_HR_EMPINFO WHERE F_UIGP_ORGID=20'), [])
        for sql in ['SELECT * FROM dbo.wecom_sales_employees',
                    'SELECT * FROM wecom_sales_employees UNION ALL SELECT * FROM dbo.T_HR_EMPINFO',
                    'SELECT * FROM wecom_sales_employees WHERE EXISTS (SELECT 1 FROM dbo.T_SAL_ORDER)']:
            with self.subTest(sql=sql), self.assertRaises(SalesAccessDenied):
                compile_scoped_sql(sql, self.scope)
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('SELECT * FROM wecom_sales_employees', SalesScope('empty',1,()))


if __name__ == '__main__':
    unittest.main()
