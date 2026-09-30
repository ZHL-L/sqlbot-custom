import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

MODULE_PATH = Path(__file__).resolve().parents[1] / "backend/apps/mcp/sales_access.py"
spec = importlib.util.spec_from_file_location("sales_access_test_module", MODULE_PATH)
access = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = access
spec.loader.exec_module(access)


class SalesAccessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "access.json"
        self.policy = {"version": 1, "datasource_id": 1,
                       "users": {"test.alice": [100101, 100153], "test.bob": [100101]}}
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.policy), encoding="utf-8")

    def grant(self, user="test.alice", datasource=1):
        return access.authorize_sales_member(self.path, user, datasource)

    def test_multiple_orgs_exact_identity_and_datasource(self):
        self.assertEqual(self.grant().org_ids, (100101, 100153))
        self.assertEqual(self.grant("test.bob").org_ids, (100101,))
        for user, ds in [("Test.alice", 1), ("test.alice ", 1), ("outsider", 1),
                         ("test.alice", 2), ("test.alice", True), (None, 1)]:
            with self.assertRaises(access.SalesAccessDenied):
                self.grant(user, ds)

    def test_all_requires_an_explicit_grant(self):
        self.policy['users']['test.all'] = 'all'
        self.save()
        self.assertIsNone(self.grant('test.all').org_ids)
        with self.assertRaises(access.SalesAccessDenied):
            self.grant('unknown')

    def test_removal_and_empty_grant_deny_on_next_load(self):
        self.grant()
        self.policy["users"]["test.alice"] = []
        self.save()
        with self.assertRaises(access.SalesAccessDenied):
            self.grant()
        del self.policy["users"]["test.bob"]
        self.save()
        with self.assertRaises(access.SalesAccessDenied):
            self.grant("test.bob")

    def test_scope_fingerprint_changes_on_permission_or_identity_change(self):
        initial = self.grant().fingerprint
        self.policy["users"]["test.alice"] = [100153, 100101, 100101]
        self.save()
        self.assertEqual(initial, self.grant().fingerprint)
        self.policy["users"]["test.alice"] = [100101]
        self.save()
        self.assertNotEqual(initial, self.grant().fingerprint)
        self.assertNotEqual(self.grant().fingerprint, self.grant("test.bob").fingerprint)

    def test_invalid_policy_never_falls_back_to_unrestricted(self):
        invalid = [None, [], {}, {**self.policy, "version": True},
                   {**self.policy, "version": 2}, {**self.policy, "datasource_id": "1"},
                   {**self.policy, "unexpected": True}, {**self.policy, "users": []}]
        for data in invalid:
            self.path.write_text(json.dumps(data))
            with self.assertRaises(access.SalesAccessDenied):
                self.grant()
        self.path.unlink()
        with self.assertRaises(access.SalesAccessDenied):
            self.grant()
        self.path.write_bytes(b'{invalid json')
        with self.assertRaises(access.SalesAccessDenied):
            self.grant()

    def test_no_wildcards_names_injection_or_boolean_org_ids(self):
        for user, orgs in [("*", [1]), ("test.alice", ["青岛公司"]),
                           ("test.alice", ["1) OR 1=1 --"]), ("test.alice", [True]),
                           ("test.alice", [-1]), ("test.alice", [0]),
                           ("test.alice", [2147483648]), ("test.alice", "*"),
                           (" test.alice", [1])]:
            self.policy["users"] = {user: orgs}
            self.save()
            with self.assertRaises(access.SalesAccessDenied):
                self.grant()

    def test_duplicate_json_keys_rejected(self):
        for raw in ['{"version":1,"version":1,"datasource_id":1,"users":{}}',
                    '{"version":1,"datasource_id":1,"users":{"a":[1],"a":[2]}}']:
            self.path.write_text(raw)
            with self.assertRaises(access.SalesAccessDenied):
                self.grant()


if __name__ == "__main__":
    unittest.main()
