"""Offline deployment checks: no Docker daemon, database or real credentials."""
import ast
import configparser
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import zipfile
import yaml

ROOT = Path(__file__).resolve().parents[1] / 'deploy/server'
sys.path.insert(0, str(ROOT))
import check_config
import restore
import backup_local


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_services_use_private_ports_and_explicit_bot_activation(self):
        compose = yaml.safe_load((ROOT / 'compose.yaml').read_text())
        services = compose['services']
        self.assertEqual(set(services), {'postgres', 'sqlbot', 'wecom'})
        self.assertNotIn('ports', services['postgres'])
        self.assertEqual(services['wecom']['network_mode'], 'service:sqlbot')
        self.assertEqual(services['wecom']['profiles'], ['bot'])
        self.assertEqual(services['wecom']['depends_on']['sqlbot']['condition'], 'service_healthy')
        self.assertEqual(services['sqlbot']['depends_on']['postgres']['condition'], 'service_healthy')
        self.assertIn('127.0.0.1', services['sqlbot']['ports'][0])
        for service in services.values():
            self.assertTrue(all(item['format'] == 'raw' for item in service['env_file']))
        parser = configparser.ConfigParser(interpolation=None)
        parser.read(ROOT / 'supervisord.conf')
        for name in ('web', 'mcp', 'charts'):
            self.assertTrue(parser.has_section('program:' + name))
        for path in ROOT.glob('*.py'):
            ast.parse(path.read_text(encoding='utf-8'))

    def test_configuration_preserves_dollar_and_rejects_mismatched_keys(self):
        (self.root / 'config').mkdir()
        for name in ('postgres', 'sqlbot', 'wecom'):
            shutil.copyfile(ROOT / f'{name}.env.example', self.root / f'{name}.env.example')
            values = check_config.read_env(ROOT / f'{name}.env.example')
            for key, value in values.items():
                if 'REPLACE_WITH' in value:
                    values[key] = '7' if key.endswith('_ID') else 'test-$literal-' + 'x' * 40
            (self.root / 'config' / f'{name}.env').write_text('\n'.join(f'{k}={v}' for k,v in values.items()))
        shutil.copyfile(ROOT / '.env.example', self.root / '.env')
        check_config.check(self.root, with_bot=True)
        path = self.root / 'config/wecom.env'
        self.assertIn('$literal', check_config.read_env(path)['WECOM_SCOPE_KEY'])
        path.write_text(path.read_text().replace('WECOM_SCOPE_KEY=test-', 'WECOM_SCOPE_KEY=other-'))
        # Web-only deployments deliberately do not validate the bot's key.
        check_config.check(self.root)
        with self.assertRaisesRegex(ValueError, 'differs'):
            check_config.check(self.root, with_bot=True)

    def make_backup(self, filename='data/file/example.txt'):
        backup = self.root / 'backup'
        backup.mkdir()
        (backup / 'sqlbot.dump').write_bytes(b'synthetic database fixture')
        with zipfile.ZipFile(backup / 'files.zip', 'w') as archive:
            archive.writestr(filename, 'synthetic file')
        (backup / 'manifest.json').write_text(json.dumps({'files': {
            name: check_config.checksum(backup / name) for name in ('sqlbot.dump','files.zip')}}))
        (self.root / 'config').mkdir()
        (self.root / 'config/postgres.env').write_text('POSTGRES_USER=test\nPOSTGRES_DB=test\n')
        return backup

    def run_restore(self, backup, count='0', running='postgres\n'):
        with patch.object(restore, 'ROOT', self.root), patch.object(sys, 'argv', ['restore.py', str(backup)]), \
                patch.object(restore.subprocess, 'check_output', side_effect=[running, count]), \
                patch.object(restore.subprocess, 'run') as execute:
            try:
                restore.main()
            finally:
                self.restore_execute = execute

    def test_restore_rejects_existing_database_before_writing(self):
        backup = self.make_backup()
        with self.assertRaisesRegex(SystemExit, 'already contains tables'):
            self.run_restore(backup, count='42')
        self.restore_execute.assert_not_called()

    def test_restore_rejects_path_traversal_before_database_write(self):
        backup = self.make_backup('../outside.txt')
        with self.assertRaisesRegex(SystemExit, 'Invalid backup archive path'):
            self.run_restore(backup)
        self.restore_execute.assert_not_called()
        self.assertFalse((self.root / 'outside.txt').exists())

    def test_restore_uses_transaction_and_places_files(self):
        backup = self.make_backup()
        self.run_restore(backup)
        self.assertIn('--single-transaction', self.restore_execute.call_args.args[0])
        self.assertIn('--exit-on-error', self.restore_execute.call_args.args[0])
        self.assertEqual((self.root / 'runtime/data/file/example.txt').read_text(), 'synthetic file')

    def test_backup_maps_bot_state_and_excludes_env_credentials(self):
        (self.root / '.env').write_text('POSTGRES_PASSWORD=test-not-a-real-password\n')
        (self.root / '.env.wecom').write_text('WECOM_BOT_SECRET=test-secret\n')
        data = self.root / 'data/wecom'
        data.mkdir(parents=True)
        (data / 'state.sqlite3').write_bytes(b'fixture')
        (data / 'server-scope.sqlite3').write_bytes(b'fixture')
        output = self.root / 'backup'
        def dump(command, **kwargs):
            self.assertNotIn('test-not-a-real-password', str(command))
            self.assertEqual(kwargs['env']['PGPASSWORD'], 'test-not-a-real-password')
            Path(command[-1]).write_bytes(b'fake pg_dump')
            return Mock(returncode=0)
        with patch.object(backup_local, 'ROOT', self.root), \
                patch.object(sys, 'argv', ['backup_local.py', '--quiesced', '--output', str(output)]), \
                patch.object(backup_local.subprocess, 'run', side_effect=dump), \
                patch.object(backup_local.subprocess, 'check_output', side_effect=['abc123\n', '']):
            backup_local.main()
        with zipfile.ZipFile(output / 'files.zip') as archive:
            self.assertEqual(set(archive.namelist()), {'bot/state.sqlite3', 'data/wecom/server-scope.sqlite3'})
        self.assertNotIn('test-secret', (output / 'manifest.json').read_text())


if __name__ == '__main__':
    unittest.main()
