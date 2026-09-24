"""Bound SQL Server health checks even when the native driver stops responding."""

import json
import pickle
import subprocess
import sys


_PROBE_CODE = """
import json
import sys
import pymssql

try:
    with pymssql.connect(**json.load(sys.stdin)) as connection:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
except Exception:
    sys.exit(1)
"""

_QUERY_CODE = """
import pickle
import sys
import pymssql

connect_kwargs, sql = pickle.load(sys.stdin.buffer)
try:
    with pymssql.connect(**connect_kwargs) as connection:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            rows = cursor.fetchall()
            description = cursor.description
    pickle.dump((True, description, rows), sys.stdout.buffer, protocol=pickle.HIGHEST_PROTOCOL)
except Exception as exc:
    pickle.dump((False, str(exc)), sys.stdout.buffer, protocol=pickle.HIGHEST_PROTOCOL)
"""


def check_sqlserver_connection(connect_kwargs: dict, timeout: float = 10) -> None:
    # A thread timeout cannot stop a blocked FreeTDS call. A short-lived process
    # also keeps health checks away from the driver's process-wide state.
    kwargs = dict(connect_kwargs)
    kwargs.update(login_timeout=timeout, timeout=timeout)
    try:
        result = subprocess.run(
            [sys.executable, '-c', _PROBE_CODE],
            input=json.dumps(kwargs),
            text=True,
            capture_output=True,
            timeout=timeout + 2,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired:
        # subprocess.run kills and reaps the child before raising. Never include
        # the input or driver output, which may contain connection credentials.
        raise TimeoutError('SQL Server connection check timed out') from None
    if result.returncode != 0:
        raise ConnectionError('SQL Server connection check failed; verify the server and credentials')


def execute_sqlserver_query(connect_kwargs: dict, sql: str, timeout: float = 30):
    """Execute a query outside the API process so a native-driver hang is killable."""
    kwargs = dict(connect_kwargs)
    kwargs.update(login_timeout=timeout, timeout=timeout)
    try:
        result = subprocess.run(
            [sys.executable, '-c', _QUERY_CODE],
            input=pickle.dumps((kwargs, sql), protocol=pickle.HIGHEST_PROTOCOL),
            capture_output=True,
            timeout=timeout + 2,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired:
        raise TimeoutError(f'SQL Server query exceeded the {timeout:g}-second timeout') from None
    if result.returncode != 0:
        raise ConnectionError('SQL Server query worker failed')
    try:
        payload = pickle.loads(result.stdout)
    except Exception:
        raise ConnectionError('SQL Server query worker returned an invalid response') from None
    if not payload[0]:
        message = str(payload[1])
        password = str(kwargs.get('password') or '')
        if password:
            message = message.replace(password, '***')
        raise RuntimeError(message[:2000])
    return payload[1], payload[2]
