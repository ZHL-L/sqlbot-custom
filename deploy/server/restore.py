"""First migration only: refuse an existing application DB or runtime files."""
import argparse
import json
from pathlib import Path
import subprocess
import zipfile
from check_config import ROOT, read_env, checksum


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('backup', type=Path)
    args = parser.parse_args()
    backup = args.backup.resolve()
    manifest = json.loads((backup / 'manifest.json').read_text(encoding='utf-8'))
    for name in ('sqlbot.dump', 'files.zip'):
        if checksum(backup / name) != manifest['files'][name]:
            raise SystemExit('Backup checksum mismatch')
    compose = ['docker', 'compose', '--env-file', str(ROOT / '.env'), '-f', str(ROOT / 'compose.yaml')]
    running = subprocess.check_output(compose + ['ps', '--services', '--status', 'running'], text=True).splitlines()
    if 'postgres' not in running or any(s in running for s in ('sqlbot', 'wecom')):
        raise SystemExit('Start only postgres and stop sqlbot/wecom before restore')
    cfg = read_env(ROOT / 'config/postgres.env')
    db_args = ['-U', cfg['POSTGRES_USER'], '-d', cfg['POSTGRES_DB']]
    count = subprocess.check_output(compose + ['exec', '-T', 'postgres', 'psql', *db_args, '-Atc',
        "SELECT count(*) FROM pg_tables WHERE schemaname='public'"], text=True).strip()
    if count != '0':
        raise SystemExit('Database already contains tables; refusing overwrite')
    runtime = ROOT / 'runtime'
    if runtime.exists() and any(p.is_file() for p in runtime.rglob('*')):
        raise SystemExit('Runtime already contains files; refusing overwrite')
    with zipfile.ZipFile(backup / 'files.zip') as archive:
        for info in archive.infolist():
            target = (runtime / info.filename).resolve()
            if not target.is_relative_to(runtime.resolve()) or Path(info.filename).parts[0] not in ('data','images','bot'):
                raise SystemExit('Invalid backup archive path')
        # All validation precedes the first database write.
        with (backup / 'sqlbot.dump').open('rb') as stream:
            subprocess.run(compose + ['exec', '-T', 'postgres', 'pg_restore', *db_args,
                '--no-owner', '--no-acl', '--exit-on-error', '--single-transaction'], stdin=stream, check=True)
        runtime.mkdir(parents=True, exist_ok=True)
        archive.extractall(runtime)
    print('Initial restore complete. Start SQLBot, verify web permissions, then explicitly enable the bot.')


if __name__ == '__main__':
    main()
