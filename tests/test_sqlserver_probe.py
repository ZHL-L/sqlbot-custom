"""SQL Server probes must release request threads even if FreeTDS hangs."""

import json
import pickle
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))
from common.utils import sqlserver_probe


class SqlServerProbeTest(unittest.TestCase):
    def test_credentials_use_stdin_and_timeouts_are_bounded(self):
        options = {'server': 'example', 'password': 'secret', 'tds_version': '7.0', 'timeout': 0}
        with patch.object(sqlserver_probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0)) as run:
            sqlserver_probe.check_sqlserver_connection(options)
        args, kwargs = run.call_args
        self.assertNotIn('secret', repr(args))
        payload = json.loads(kwargs['input'])
        self.assertEqual(payload['login_timeout'], 10)
        self.assertEqual(payload['timeout'], 10)
        self.assertEqual(payload['tds_version'], '7.0')
        self.assertEqual(options['timeout'], 0)
        self.assertEqual(kwargs['timeout'], 12)

    def test_hung_child_is_terminated_and_next_probe_still_works(self):
        started = time.monotonic()
        with patch.object(sqlserver_probe, '_PROBE_CODE', 'import time; time.sleep(60)'):
            with self.assertRaisesRegex(TimeoutError, 'timed out'):
                sqlserver_probe.check_sqlserver_connection({}, timeout=0.1)
        self.assertLess(time.monotonic() - started, 8)
        with patch.object(sqlserver_probe, '_PROBE_CODE', 'pass'):
            sqlserver_probe.check_sqlserver_connection({})

    def test_driver_error_does_not_expose_credentials(self):
        result = subprocess.CompletedProcess([], 1, '', 'password=secret')
        with patch.object(sqlserver_probe.subprocess, 'run', return_value=result):
            with self.assertRaises(ConnectionError) as error:
                sqlserver_probe.check_sqlserver_connection({'password': 'secret'})
        self.assertNotIn('secret', str(error.exception))

    def test_query_result_is_returned_from_worker(self):
        payload = pickle.dumps((True, [('amount', 5)], [(12,)]))
        result = subprocess.CompletedProcess([], 0, payload, b'')
        with patch.object(sqlserver_probe.subprocess, 'run', return_value=result) as run:
            description, rows = sqlserver_probe.execute_sqlserver_query(
                {'password': 'secret'}, 'SELECT 12', timeout=7
            )
        self.assertEqual(description[0][0], 'amount')
        self.assertEqual(rows, [(12,)])
        self.assertEqual(run.call_args.kwargs['timeout'], 9)
        self.assertNotIn(b'secret', repr(run.call_args.args).encode())

    def test_query_timeout_has_clear_error(self):
        with patch.object(sqlserver_probe.subprocess, 'run', side_effect=subprocess.TimeoutExpired([], 4)):
            with self.assertRaisesRegex(TimeoutError, '3-second timeout'):
                sqlserver_probe.execute_sqlserver_query({}, 'SELECT 1', timeout=3)


if __name__ == '__main__':
    unittest.main()
