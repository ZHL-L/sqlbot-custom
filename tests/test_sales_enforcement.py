import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import sqlglot

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from apps.mcp.sales_access import SalesScope, SalesAccessDenied, authorize_sales_member
from apps.mcp.sales_dataset import compile_scoped_sql, relation_sql
from apps.mcp.sales_gateway import ScopeStore, SalesContext, verify_delegation, may_reuse_chat
from integrations.wecom.sales import signed_arguments


class DatasetTests(unittest.TestCase):
    def setUp(self):
        self.scope = SalesScope("test.alice", 1, (100101,))
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("ATTACH ':memory:' AS dbo")
        self.db.executescript("""
          CREATE TABLE dbo.ND_T_OrderSplitEntry(FID, FEntryID, F_ND_SPLITEMPID, F_ND_SPLITAMTLC, F_ND_SPLITRATE);
          INSERT INTO dbo.ND_T_OrderSplitEntry VALUES(1,10,101,600,60),(1,11,102,400,40),(2,12,102,900,100);
          CREATE TABLE dbo.T_SAL_ORDER(FID,FBILLNO,FDATE,F_UIGP_DECIMAL_83G,F_UIGP_CHECKBOX_QTR,F_ND_CASEID,F_ND_COMPANYNAME);
          INSERT INTO dbo.T_SAL_ORDER VALUES(1,'SHARED','2026-01-01',200,'1',5,'test'),(2,'OTHER','2026-01-01',0,'0',6,'other');
          CREATE TABLE dbo.T_HR_EMPINFO(FID,F_SHXI_TEXT_QTR,F_UIGP_ORGID,FFORBIDSTATUS,F_UIGP_CHECKBOX_83G);
          INSERT INTO dbo.T_HR_EMPINFO VALUES(101,'Allowed',100101,'A',1),(102,'Other',100153,'A',1);
          CREATE TABLE dbo.T_ORG_ORGANIZATIONS_L(FORGID,FNAME,FLOCALEID);
          INSERT INTO dbo.T_ORG_ORGANIZATIONS_L VALUES(100101,'Qingdao',2052),(100153,'Shanghai',2052);
          CREATE TABLE dbo.T_PUR_REQUISITION(F_ND_CASEID,FAPPROVEDATE,F_ND_FINISHSTATUS,F_ND_CONFIRMDATE);
          INSERT INTO dbo.T_PUR_REQUISITION VALUES(5,'2026-01-01','C','2026-03-01'),(6,'2026-01-01','C','2026-03-01');
        """)

    def query(self, sql, scope=None):
        secured = compile_scoped_sql(sql, scope or self.scope)
        return self.db.execute(sqlglot.transpile(secured, read="tsql", write="sqlite")[0]).fetchall()

    def test_filter_after_normalization_preserves_shared_order_share(self):
        self.assertEqual(self.query("SELECT employee_name,split_weight,split_amount,refund_share FROM wecom_sales_split"),
                         [("Allowed", 0.6, 600, 120)])
        self.assertEqual(self.query("SELECT order_no FROM wecom_sales_split WHERE org_id=100153 OR 1=1"), [("SHARED",)])
        self.assertEqual(self.query("SELECT SUM(split_amount) FROM wecom_sales_split WHERE org_id=100153"), [(None,)])

    def test_all_grant_and_multiple_orgs(self):
        for scope in (SalesScope("test.all", 1, None), SalesScope("test.two", 1, (100101,100153))):
            self.assertEqual(self.query("SELECT SUM(split_amount),SUM(split_weight) FROM wecom_sales_split", scope),
                             [(1900, 2.0)])

    def test_monthly_date_functions_keep_organization_filter(self):
        # SQLGlot normalizes DATEFROMPARTS and DATEDIFF datetime arguments to
        # DATE_FROM_PARTS and TIME_STR_TO_TIME; both appeared in real bot queries.
        expressions = [
            "DATEFROMPARTS(YEAR(approval_date), MONTH(approval_date), 1)",
            "DATEADD(month, DATEDIFF(month, '1900-01-01', approval_date), '1900-01-01')",
        ]
        for expression in expressions:
            with self.subTest(expression=expression):
                secured = compile_scoped_sql(
                    f"SELECT {expression} AS month_start, SUM(split_amount) AS amount "
                    f"FROM wecom_sales_split GROUP BY {expression}", self.scope)
                self.assertIn('e.F_UIGP_ORGID IN (100101)', secured)
                parsed = sqlglot.parse_one(secured, read='tsql')
                self.assertFalse(any(t.name == 'wecom_sales_split'
                    for t in parsed.find_all(sqlglot.exp.Table)))
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql("SELECT DATEFROMPARTS(2026, 1, "
                "(SELECT MAX(FID) FROM T_SAL_ORDER)) FROM wecom_sales_split", self.scope)

    def test_ctes_union_subqueries_and_aliases_are_scoped(self):
        statements = [
            "WITH x AS (SELECT * FROM wecom_sales_split) SELECT SUM(split_amount) FROM x",
            "SELECT SUM(s.split_amount) FROM wecom_sales_split s",
            "SELECT SUM(split_amount) FROM (SELECT * FROM wecom_sales_split) x",
            "SELECT SUM(split_amount) FROM wecom_sales_split UNION ALL SELECT SUM(split_amount) FROM wecom_sales_split",
            "WITH T_HR_EMPINFO AS (SELECT 0 AS FID) SELECT SUM(split_amount) FROM wecom_sales_split",
        ]
        for sql in statements:
            with self.subTest(sql=sql):
                rows = self.query(sql)
                self.assertTrue(rows)
                self.assertTrue(all(row == (600,) for row in rows))

    def test_cannot_access_physical_tables_or_execute_other_statements(self):
        for sql in [
            "SELECT * FROM T_SAL_ORDER", "SELECT * FROM dbo.wecom_sales_split",
            "SELECT * FROM other.dbo.wecom_sales_split", "SELECT * FROM wecom_sales_split; DELETE FROM x",
            "SELECT * INTO stolen FROM wecom_sales_split", "DELETE FROM wecom_sales_split",
            "SELECT * FROM wecom_sales_split UNION ALL SELECT * FROM T_HR_EMPINFO",
            "WITH x AS (SELECT * FROM T_HR_EMPINFO) SELECT * FROM x",
            "SELECT (SELECT COUNT(*) FROM T_HR_EMPINFO) FROM wecom_sales_split",
            "SELECT @@VERSION FROM wecom_sales_split", "SELECT dbo.secret_fn() FROM wecom_sales_split",
            "SELECT OBJECT_DEFINITION(1) FROM wecom_sales_split", "SELECT * FROM OPENQUERY(remote,'SELECT 1')",
            "SELECT NEXT VALUE FOR secret_sequence FROM wecom_sales_split",
            "SELECT * FROM wecom_sales_split WITH (NOLOCK)", "EXEC secret_proc",
        ]:
            with self.subTest(sql=sql), self.assertRaises(SalesAccessDenied):
                compile_scoped_sql(sql, self.scope)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name)
        self.store = ScopeStore(self.path / "state.db")
        self.policy = self.path / "access.json"
        self.policy.write_text(json.dumps({"version":1,"datasource_id":1,"users":{"test.alice":[100101]}}))
        self.scope = authorize_sales_member(self.policy, "test.alice", 1)
        self.config = SimpleNamespace(scope_key="k"*64, workspace="1", datasource=1, model="2", return_images=True)

    def signed(self):
        args = signed_arguments(self.config, "fake-token", "test.alice", "question", question="test")
        signature = args.pop("signature")
        return args, signature

    def test_gateway_signature_binds_identity_question_datasource_and_action(self):
        for field, value in [("userid","test.bob"),("datasource_id",2),("question","other"),("token","other")]:
            data, signature = self.signed()
            data[field] = value
            with self.assertRaises(SalesAccessDenied):
                verify_delegation(self.config.scope_key,"question",data,signature,self.store)
        data, signature = self.signed()
        with self.assertRaises(SalesAccessDenied):
            verify_delegation(self.config.scope_key,"scope",data,signature,self.store)
        verify_delegation(self.config.scope_key,"question",data,signature,self.store)
        with self.assertRaises(SalesAccessDenied):
            verify_delegation(self.config.scope_key,"question",data,signature,self.store)

    def test_expired_and_unconfigured_delegation_denied(self):
        data, signature = self.signed()
        data["timestamp"] = int(time.time()) - 100
        with self.assertRaises(SalesAccessDenied):
            verify_delegation(self.config.scope_key,"question",data,signature,self.store)
        data, signature = self.signed()
        with self.assertRaises(SalesAccessDenied):
            verify_delegation("","question",data,signature,self.store)

    def test_chat_binding_revocation_and_no_cross_member_history(self):
        self.store.bind(10, 1, self.scope)
        ctx = SalesContext(self.scope,self.policy,self.store.path,1,10)
        ctx.validate(1)
        self.assertTrue(may_reuse_chat(self.store,10,1,self.scope))
        changed = SalesScope("test.alice",1,(100153,))
        self.assertFalse(may_reuse_chat(self.store,10,1,changed))
        for scope in (SalesScope("test.bob",1,(100101,)),):
            with self.assertRaises(SalesAccessDenied):
                may_reuse_chat(self.store,10,1,scope)
        with self.assertRaises(SalesAccessDenied):
            may_reuse_chat(self.store,99,1,self.scope)
        self.policy.write_text(json.dumps({"version":1,"datasource_id":1,"users":{"test.alice":[]}}))
        with self.assertRaises(SalesAccessDenied):
            ctx.validate(1)


if __name__ == '__main__':
    unittest.main()
