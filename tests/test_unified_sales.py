"""Authorization invariants shared by the web and robot entry points."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from sqlalchemy import create_engine, insert, select
from apps.sales.tables import metadata, config, audit
from apps.sales.policy import SalesPolicy, PolicyConflict, UnifiedSalesContext
from apps.mcp.sales_access import SalesAccessDenied
from apps.mcp.sales_dataset import compile_scoped_sql


class UnifiedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        metadata.create_all(self.engine)
        with self.engine.begin() as db:
            db.execute(insert(config).values(id=1, datasource_id=1, workspace_id=1))
        self.policy = SalesPolicy(self.engine)
        self.values = dict(name='Alice', web_user_id=21, enabled=True, web_enabled=True,
                           wecom_enabled=True, organizations=[100101, 100103])
        self.policy.save('alice', self.values, 0, 1)

    def tearDown(self):
        self.engine.dispose()

    def web(self):
        return self.policy.authorize(1, web_user_id=21, channel='web')

    def robot(self):
        return self.policy.authorize(1, userid='alice', channel='wecom')

    def test_same_person_same_scope_and_compiled_sql(self):
        self.assertEqual(self.web(), self.robot())
        sql = 'SELECT org_id, SUM(split_amount) FROM wecom_sales_split GROUP BY org_id'
        self.assertEqual(compile_scoped_sql(sql, self.web()), compile_scoped_sql(sql, self.robot()))
        self.assertIn('100101, 100103', compile_scoped_sql(sql, self.web()))

    def test_absent_or_unbound_or_wrong_source_denied(self):
        for kwargs in [dict(userid='unknown', channel='wecom'), dict(web_user_id=1, channel='web'),
                       dict(web_user_id=None, channel='web')]:
            with self.assertRaises(SalesAccessDenied):
                self.policy.authorize(1, **kwargs)
        with self.assertRaises(SalesAccessDenied):
            self.policy.authorize(2, userid='alice', channel='wecom')

    def test_disable_and_empty_scope_deny_both_channels(self):
        self.policy.save('alice', dict(self.values, enabled=False), 1, 1)
        for action in [self.web, self.robot]:
            with self.assertRaises(SalesAccessDenied): action()
        self.policy.save('alice', dict(self.values, organizations=[]), 2, 1)
        for action in [self.web, self.robot]:
            with self.assertRaises(SalesAccessDenied): action()

    def test_entry_switches_are_independent_without_different_scopes(self):
        self.policy.save('alice', dict(self.values, web_enabled=False), 1, 1)
        self.robot()
        with self.assertRaises(SalesAccessDenied): self.web()
        self.policy.save('alice', dict(self.values, wecom_enabled=False), 2, 1)
        self.web()
        with self.assertRaises(SalesAccessDenied): self.robot()

    def test_web_binding_unique_and_atomic_audit(self):
        with self.assertRaises(PolicyConflict):
            self.policy.save('bob', self.values, 0, 1)
        with self.engine.connect() as db:
            self.assertEqual(len(db.execute(select(audit)).all()), 1)
        self.assertEqual(len(self.policy.list_members()), 1)

    def test_stale_admin_edit_does_not_overwrite(self):
        self.policy.save('alice', dict(self.values, organizations=[100153]), 1, 1)
        with self.assertRaises(PolicyConflict):
            self.policy.save('alice', self.values, 1, 1)
        self.assertEqual(self.web().org_ids, (100153,))

    def test_unchanged_form_does_not_revoke_conversation(self):
        scope = self.web()
        self.policy.bind(70, 21, scope, 'web')
        saved = self.policy.save('alice', self.values, 1, 1)
        self.assertEqual(saved['revision'], 1)
        UnifiedSalesContext(scope, 21, 70, 'web', self.policy).validate()

    def test_scope_revision_rejects_old_history_even_after_regrant(self):
        scope = self.web()
        self.policy.bind(70, 21, scope, 'web')
        ctx = UnifiedSalesContext(scope, 21, 70, 'web', self.policy)
        ctx.validate(1)
        self.policy.save('alice', dict(self.values, organizations=[100153]), 1, 1)
        with self.assertRaises(SalesAccessDenied): ctx.validate()
        self.policy.save('alice', self.values, 2, 1)
        with self.assertRaises(SalesAccessDenied): ctx.validate()

    def test_conversation_cannot_cross_person_but_can_cross_own_channels(self):
        self.policy.bind(70, 21, self.web(), 'web')
        self.assertTrue(self.policy.reusable(70, 21, self.robot(), 'wecom'))
        with self.assertRaises(SalesAccessDenied):
            self.policy.reusable(70, 1, self.robot(), 'wecom')
        self.policy.save('bob', dict(self.values, web_user_id=22), 0, 1)
        bob = self.policy.authorize(1, web_user_id=22, channel='web')
        with self.assertRaises(SalesAccessDenied):
            self.policy.reusable(70, 22, bob, 'web')

    def test_unbound_robot_history_never_becomes_service_account_web_history(self):
        self.policy.save('alice', dict(self.values, web_user_id=None, web_enabled=False), 1, 1)
        scope = self.robot()
        self.assertEqual(self.policy.wecom_owner(scope), 1)
        self.policy.bind(70, 1, scope, 'wecom')
        with self.assertRaises(SalesAccessDenied): self.policy.reusable(70, 1, scope, 'web')

    def test_all_preserves_explicit_all_meaning(self):
        self.policy.save('alice', dict(self.values, organizations='all'), 1, 1)
        self.assertIsNone(self.web().org_ids)
        self.assertEqual(self.web(), self.robot())

    def test_invalid_orgs_and_missing_identity_binding(self):
        for orgs in [[264956], [True], ['100101'], ['*']]:
            with self.assertRaises(ValueError):
                self.policy.save('alice', dict(self.values, organizations=orgs), 1, 1)
        with self.assertRaises(ValueError):
            self.policy.save('alice', dict(self.values, web_user_id=None), 1, 1)

    def test_legacy_conversation_not_reused(self):
        self.assertFalse(self.policy.reusable(999, 1, self.robot(), 'wecom'))

    def test_raw_query_guard_rejects_protected_source(self):
        from apps.sales.guards import deny_raw_sales
        with patch('apps.sales.guards.get_policy', return_value=self.policy):
            with self.assertRaises(SalesAccessDenied): deny_raw_sales(1)
            deny_raw_sales(2)


if __name__ == '__main__':
    unittest.main()
