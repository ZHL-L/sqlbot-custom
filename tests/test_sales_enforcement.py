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
from apps.mcp.sales_dataset import compile_scoped_sql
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
        self.assertEqual(self.query("""WITH s AS (
            SELECT FID,F_ND_SPLITEMPID,F_ND_SPLITAMTLC,F_ND_SPLITRATE,
              SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS total_rate FROM ND_T_OrderSplitEntry)
            SELECT e.F_SHXI_TEXT_QTR,1.0*s.F_ND_SPLITRATE/s.total_rate,s.F_ND_SPLITAMTLC,
              1.0*s.F_ND_SPLITRATE/s.total_rate*h.F_UIGP_DECIMAL_83G
            FROM s JOIN T_HR_EMPINFO e ON e.FID=s.F_ND_SPLITEMPID JOIN T_SAL_ORDER h ON h.FID=s.FID"""),
                         [("Allowed", 0.6, 600, 120)])
        self.assertEqual(self.query("SELECT FBILLNO FROM T_SAL_ORDER WHERE 1=1"), [("SHARED",)])
        self.assertEqual(self.query("SELECT FID FROM T_HR_EMPINFO WHERE F_UIGP_ORGID=100153 OR 1=1"), [(101,)])
        self.assertEqual(self.query("SELECT FID FROM T_HR_EMPINFO WHERE F_UIGP_ORGID=100153"), [])

    def test_all_grant_and_multiple_orgs(self):
        for scope in (SalesScope("test.all", 1, None), SalesScope("test.two", 1, (100101,100153))):
            self.assertEqual(self.query("SELECT SUM(F_ND_SPLITAMTLC) FROM ND_T_OrderSplitEntry", scope),
                             [(1900,)])

    def test_subquery_alias_cannot_escape_but_outer_correlation_is_valid(self):
        sql = '''SELECT pr.F_ND_CONFIRMDATE FROM T_SAL_ORDER so
            WHERE EXISTS (SELECT 1 FROM T_PUR_REQUISITION pr WHERE pr.F_ND_CASEID=so.F_ND_CASEID)'''
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql(sql, self.scope)
        valid = '''SELECT so.FID FROM T_SAL_ORDER so WHERE EXISTS
            (SELECT 1 FROM T_PUR_REQUISITION pr WHERE pr.F_ND_CASEID=so.F_ND_CASEID)'''
        self.assertEqual(self.query(valid), [(1,)])

    def test_sibling_cte_alias_is_not_a_visible_source(self):
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('WITH pr AS (SELECT F_ND_CONFIRMDATE FROM T_PUR_REQUISITION) '
                               'SELECT pr.F_ND_CONFIRMDATE FROM T_SAL_ORDER so', self.scope)

    def test_month_series_without_recursion_preserves_empty_months_and_scope(self):
        self.db.create_function('MONTH', 1, lambda date: int(date[5:7]) if date else None)
        months = ' UNION ALL '.join(f'SELECT {month} AS month_num' for month in range(1, 10))
        rows = self.query(f'''WITH months AS ({months})
            SELECT m.month_num, COUNT(o.FID)
            FROM months m LEFT JOIN T_SAL_ORDER o ON MONTH(o.FDATE)=m.month_num
                AND o.FDATE >= '2026-01-01' AND o.FDATE < '2026-10-01'
            GROUP BY m.month_num ORDER BY m.month_num''')
        self.assertEqual(rows, [(1, 1)] + [(month, 0) for month in range(2, 10)])
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('SELECT FID FROM T_SAL_ORDER OPTION (MAXRECURSION 100)', self.scope)

    def related_catalog(self):
        from apps.sales.schema import QueryCatalog
        self.db.executescript('''
          ALTER TABLE dbo.T_SAL_ORDER ADD COLUMN FBILLTYPEID;
          UPDATE dbo.T_SAL_ORDER SET FBILLTYPEID=FID;
          CREATE TABLE dbo.T_BAS_BILLTYPE_L(FBILLTYPEID,FNAME);
          INSERT INTO dbo.T_BAS_BILLTYPE_L VALUES(1,'Allowed type'),(2,'Other type');
          CREATE TABLE dbo.T_SAL_ORDERENTRY(FID,FMATERIALID);
          INSERT INTO dbo.T_SAL_ORDERENTRY VALUES(1,11),(1,11),(2,22);
          CREATE TABLE dbo.T_BD_MATERIAL_L(FMATERIALID,FNAME);
          INSERT INTO dbo.T_BD_MATERIAL_L VALUES(11,'Allowed product'),(22,'Other product');
          CREATE TABLE dbo.Unconnected(FID);
          INSERT INTO dbo.Unconnected VALUES(99);
        ''')
        definitions = [
            ('T_SAL_ORDER', ['FID', 'FBILLTYPEID']),
            ('T_BAS_BILLTYPE_L', ['FBILLTYPEID', 'FNAME']),
            ('T_SAL_ORDERENTRY', ['FID', 'FMATERIALID']),
            ('T_BD_MATERIAL_L', ['FMATERIALID', 'FNAME']),
            ('Unconnected', ['FID'])]
        objects = [SimpleNamespace(table=SimpleNamespace(id=i, table_name=name),
            fields=[SimpleNamespace(id=f'{i}_{j}', field_name=field)
                    for j, field in enumerate(fields)])
            for i, (name, fields) in enumerate(definitions)]
        def edge(a, af, b, bf):
            return dict(shape='edge', source=dict(cell=str(a), port=f'{a}_{af}'),
                        target=dict(cell=str(b), port=f'{b}_{bf}'))
        edges = [edge(0, 1, 1, 0), edge(0, 0, 2, 0), edge(2, 1, 3, 0)]
        return QueryCatalog(objects, edges), objects, edges

    def test_saved_relations_scope_dictionary_and_multihop_product_without_duplicates(self):
        catalog, _, _ = self.related_catalog()
        def query(sql):
            secured = compile_scoped_sql(sql, self.scope, catalog=catalog)
            return self.db.execute(sqlglot.transpile(secured, read='tsql', write='sqlite')[0]).fetchall()
        self.assertEqual(query('SELECT FNAME FROM T_BAS_BILLTYPE_L'), [('Allowed type',)])
        self.assertEqual(query('SELECT FNAME FROM T_BD_MATERIAL_L'), [('Allowed product',)])
        self.assertEqual(query('SELECT COUNT(*) FROM T_SAL_ORDER h JOIN T_BAS_BILLTYPE_L b '
                               'ON h.FBILLTYPEID=b.FBILLTYPEID'), [(1,)])
        self.assertEqual(query('SELECT COUNT(*) FROM T_SAL_ORDER h WHERE EXISTS '
                               '(SELECT 1 FROM T_SAL_ORDERENTRY d JOIN T_BD_MATERIAL_L m '
                               'ON d.FMATERIALID=m.FMATERIALID WHERE d.FID=h.FID)'), [(1,)])
        self.assertEqual(query('WITH p AS (SELECT FNAME FROM T_BD_MATERIAL_L) SELECT * FROM p '
                               'UNION ALL SELECT FNAME FROM T_BAS_BILLTYPE_L'),
                         [('Allowed product',), ('Allowed type',)])
        self.assertEqual(query('SELECT FNAME FROM T_BD_MATERIAL_L WHERE FMATERIALID=22 OR 1=1'),
                         [('Allowed product',)])

    def test_missing_disabled_or_untrusted_relations_never_open_member_data(self):
        from apps.sales.schema import QueryCatalog
        catalog, objects, edges = self.related_catalog()
        for candidate, sql in [
            (catalog, 'SELECT * FROM Unconnected'),
            (dict(catalog), 'SELECT * FROM T_BD_MATERIAL_L'),
            (QueryCatalog(objects[:2] + objects[3:], edges), 'SELECT * FROM T_BD_MATERIAL_L'),
            (catalog, 'SELECT * FROM other.dbo.T_BD_MATERIAL_L')]:
            with self.subTest(sql=sql), self.assertRaises(SalesAccessDenied):
                compile_scoped_sql(sql, self.scope, catalog=candidate)
        all_scope = SalesScope('all', 1, None)
        secured = compile_scoped_sql('SELECT * FROM Unconnected', all_scope, catalog=catalog)
        self.assertEqual(self.db.execute(sqlglot.transpile(secured, read='tsql', write='sqlite')[0]).fetchall(), [(99,)])

    def test_relation_graph_handles_cycles_and_preserves_identifier_case(self):
        from apps.sales.schema import QueryCatalog
        catalog, objects, edges = self.related_catalog()
        edges.append(dict(shape='edge', source=dict(cell='1', port='1_0'),
                          target=dict(cell='3', port='3_0')))
        secured = compile_scoped_sql('SELECT FNAME FROM T_BD_MATERIAL_L', self.scope,
                                    catalog=QueryCatalog(objects, edges))
        self.assertIn('[T_SAL_ORDERENTRY]', secured)
        # Both two-hop paths remain scoped, and unused rows are not exposed.
        self.assertEqual(self.db.execute(sqlglot.transpile(secured, read='tsql', write='sqlite')[0]).fetchall(),
                         [('Allowed product',)])

    def test_registration_address_labels_follow_authorized_orders(self):
        self.db.executescript('''
          ALTER TABLE dbo.T_SAL_ORDER ADD COLUMN F_ND_REGEISTADDRESS;
          UPDATE dbo.T_SAL_ORDER SET F_ND_REGEISTADDRESS=CASE FID WHEN 1 THEN 71 ELSE 72 END;
          CREATE TABLE dbo.T_BAS_ASSISTANTDATAENTRY_L(FENTRYID, FDATAVALUE, FLOCALEID);
          INSERT INTO dbo.T_BAS_ASSISTANTDATAENTRY_L VALUES
            (71,'Allowed address',2052),(72,'Other address',2052),(73,'Unused address',2052);
        ''')
        self.assertEqual(self.query('SELECT FDATAVALUE FROM T_BAS_ASSISTANTDATAENTRY_L'),
                         [('Allowed address',)])
        self.assertEqual(self.query('''SELECT a.FDATAVALUE, COUNT(*) FROM T_SAL_ORDER h
          JOIN T_BAS_ASSISTANTDATAENTRY_L a ON a.FENTRYID=h.F_ND_REGEISTADDRESS
          GROUP BY a.FDATAVALUE'''), [('Allowed address', 1)])
        self.assertEqual(self.query('SELECT FDATAVALUE FROM T_BAS_ASSISTANTDATAENTRY_L WHERE FENTRYID=72'), [])
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('SELECT FDATAVALUE FROM T_BAS_ASSISTANTDATAENTRY_L',
                               self.scope, catalog={'T_SAL_ORDER': ['FID']})

    def test_monthly_date_functions_keep_organization_filter(self):
        # SQLGlot normalizes DATEFROMPARTS and DATEDIFF datetime arguments to
        # DATE_FROM_PARTS and TIME_STR_TO_TIME; both appeared in real bot queries.
        expressions = [
            "DATEFROMPARTS(YEAR(FAPPROVEDATE), MONTH(FAPPROVEDATE), 1)",
            "DATEADD(month, DATEDIFF(month, '1900-01-01', FAPPROVEDATE), '1900-01-01')",
        ]
        for expression in expressions:
            with self.subTest(expression=expression):
                secured = compile_scoped_sql(
                    f"SELECT {expression} AS month_start, COUNT(*) AS amount "
                    f"FROM T_PUR_REQUISITION GROUP BY {expression}", self.scope)
                self.assertIn('e.F_UIGP_ORGID IN (100101)', secured)
                parsed = sqlglot.parse_one(secured, read='tsql')
                self.assertFalse(any(t.name == 'wecom_sales_split'
                    for t in parsed.find_all(sqlglot.exp.Table)))
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql("SELECT DATEFROMPARTS(2026, 1, "
                "(SELECT MAX(FID) FROM other.dbo.T_SAL_ORDER)) FROM T_PUR_REQUISITION", self.scope)

    def test_ctes_union_subqueries_and_aliases_are_scoped(self):
        statements = [
            "WITH x AS (SELECT * FROM ND_T_OrderSplitEntry) SELECT SUM(F_ND_SPLITAMTLC) FROM x",
            "SELECT SUM(s.F_ND_SPLITAMTLC) FROM dbo.ND_T_OrderSplitEntry s",
            "SELECT SUM(F_ND_SPLITAMTLC) FROM (SELECT * FROM ND_T_OrderSplitEntry) x",
            "SELECT SUM(F_ND_SPLITAMTLC) FROM ND_T_OrderSplitEntry UNION ALL SELECT SUM(F_ND_SPLITAMTLC) FROM ND_T_OrderSplitEntry",
            "WITH T_HR_EMPINFO AS (SELECT 0 AS FID) SELECT SUM(F_ND_SPLITAMTLC) FROM ND_T_OrderSplitEntry",
        ]
        for sql in statements:
            with self.subTest(sql=sql):
                rows = self.query(sql)
                self.assertTrue(rows)
                self.assertTrue(all(row == (600,) for row in rows))

    def test_cannot_access_physical_tables_or_execute_other_statements(self):
        for sql in [
            "SELECT * FROM UnmappedTable", "SELECT * FROM dbo.wecom_sales_split",
            "SELECT * FROM other.dbo.wecom_sales_split", "SELECT * FROM wecom_sales_split; DELETE FROM x",
            "SELECT * INTO stolen FROM wecom_sales_split", "DELETE FROM wecom_sales_split",
            "SELECT * FROM wecom_sales_split UNION ALL SELECT * FROM T_HR_EMPINFO",
            "WITH x AS (SELECT * FROM UnknownTable) SELECT * FROM x",
            "SELECT (SELECT COUNT(*) FROM T_HR_EMPINFO) FROM wecom_sales_split",
            "SELECT @@VERSION FROM wecom_sales_split", "SELECT dbo.secret_fn() FROM wecom_sales_split",
            "SELECT OBJECT_DEFINITION(1) FROM wecom_sales_split", "SELECT * FROM OPENQUERY(remote,'SELECT 1')",
            "SELECT NEXT VALUE FOR secret_sequence FROM wecom_sales_split",
            "SELECT * FROM wecom_sales_split WITH (NOLOCK)", "EXEC secret_proc",
        ]:
            with self.subTest(sql=sql), self.assertRaises(SalesAccessDenied):
                compile_scoped_sql(sql, self.scope)


    def test_full_order_group_preserves_denominator_without_exposing_other_orders(self):
        self.assertEqual(self.query('SELECT FID,SUM(F_ND_SPLITRATE) AS total_rate '
                                    'FROM ND_T_OrderSplitEntry GROUP BY FID'), [(1,100)])
        self.assertEqual(self.query("""WITH rates AS (
            SELECT FID,SUM(F_ND_SPLITRATE) AS total_rate FROM ND_T_OrderSplitEntry GROUP BY FID)
            SELECT s.F_ND_SPLITAMTLC,1.0*s.F_ND_SPLITRATE/r.total_rate
            FROM ND_T_OrderSplitEntry s JOIN rates r ON r.FID=s.FID"""), [(600,0.6)])
        sql = ('WITH unused AS (SELECT FID FROM T_HR_EMPINFO) '
               'SELECT FID,F_ND_SPLITEMPID,SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS total '
               'FROM ND_T_OrderSplitEntry')
        self.assertEqual(self.query(sql), [(1,101,100)])
        compiled = sqlglot.parse_one(compile_scoped_sql(sql, self.scope), read='tsql')
        self.assertIsNotNone(compiled.args.get('with_'))

    def test_rate_context_cannot_leak_amounts_or_employee_keys(self):
        for sql in [
            'SELECT FID,SUM(F_ND_SPLITRATE),SUM(F_ND_SPLITAMTLC) FROM ND_T_OrderSplitEntry GROUP BY FID',
            'SELECT FID,SUM(F_ND_SPLITRATE*F_ND_SPLITEMPID) FROM ND_T_OrderSplitEntry GROUP BY FID',
            'SELECT FID,SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS rate, '
              'MAX(F_ND_SPLITAMTLC) OVER(PARTITION BY FID) AS amount FROM ND_T_OrderSplitEntry',
            'SELECT FID,SUM(F_ND_SPLITRATE) OVER() AS rate FROM ND_T_OrderSplitEntry',
            'SELECT FID,SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID ORDER BY F_ND_SPLITEMPID) AS rate FROM ND_T_OrderSplitEntry',
            'SELECT FID,SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS rate FROM ND_T_OrderSplitEntry WHERE F_ND_SPLITEMPID=102',
        ]:
            with self.subTest(sql=sql), self.assertRaises(SalesAccessDenied):
                compile_scoped_sql(sql, self.scope)

    def test_catalog_masks_columns_and_blocks_unselected_tables(self):
        catalog = {'T_HR_EMPINFO': ['FID', 'F_SHXI_TEXT_QTR']}
        secured = compile_scoped_sql('SELECT * FROM T_HR_EMPINFO', self.scope, catalog=catalog)
        rows = self.db.execute(sqlglot.transpile(secured, read='tsql', write='sqlite')[0]).fetchall()
        self.assertEqual(rows, [(101,'Allowed')])
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('SELECT * FROM T_SAL_ORDER', self.scope, catalog=catalog)
        with self.assertRaises(SalesAccessDenied):
            compile_scoped_sql('SELECT F_ND_SPLITEMPID,SUM(F_ND_SPLITRATE) OVER(PARTITION BY FID) AS rate '
                'FROM ND_T_OrderSplitEntry', self.scope,
                catalog={'ND_T_OrderSplitEntry': ['FID','F_ND_SPLITRATE']})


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
