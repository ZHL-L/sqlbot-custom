"""Run with the project's Conda Python AFTER stopping local app/bot writers.

Leaves PostgreSQL running. Uses pg_dump custom format, never copies live PGDATA.
Credentials are passed only in the subprocess environment, not its arguments.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import zipfile
from dotenv import dotenv_values
from check_config import checksum

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--pg-bin', type=Path, default=Path('D:/pgsql/bin'))
    parser.add_argument('--quiesced', action='store_true', help='Confirm web/MCP/bot have stopped writing')
    args = parser.parse_args()
    if not args.quiesced:
        parser.error('Stop web/MCP/bot first, leave PostgreSQL running, then pass --quiesced')
    values = dotenv_values(ROOT / '.env', interpolate=False)
    if values.get('SQLBOT_DB_URL'):
        parser.error('Custom SQLBOT_DB_URL: use a reviewed pg_dump connection configuration instead')
    bot = dotenv_values(ROOT / '.env.wecom', interpolate=False)
    if bot.get('WECOM_STATE_PATH') and Path(bot['WECOM_STATE_PATH']).as_posix() not in (
            'data/wecom/state.sqlite3', (ROOT / 'data/wecom/state.sqlite3').as_posix()):
        parser.error('Custom WECOM_STATE_PATH: add its migration mapping before taking this backup')
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    env = dict(os.environ)
    for target, source, default in [('PGHOST','POSTGRES_SERVER','localhost'), ('PGPORT','POSTGRES_PORT','5432'),
            ('PGUSER','POSTGRES_USER','root'), ('PGDATABASE','POSTGRES_DB','sqlbot'), ('PGPASSWORD','POSTGRES_PASSWORD','')]:
        env[target] = str(values.get(source) or default)
    if not env['PGPASSWORD']:
        raise SystemExit('POSTGRES_PASSWORD missing from local .env; backup not completed')
    dump = output / 'sqlbot.dump'
    result = subprocess.run([str(args.pg_bin / 'pg_dump.exe'), '--format=custom', '--no-owner', '--no-acl',
                             '--file', str(dump)], env=env, capture_output=True)
    if result.returncode:
        raise SystemExit('pg_dump failed; incomplete backup must not be used (credentials/output suppressed)')
    # All of these directories are private runtime data, not code or env files.
    with zipfile.ZipFile(output / 'files.zip', 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for name in ('excel', 'file', 'images', 'wecom'):
            folder = ROOT / 'data' / name
            for path in folder.rglob('*') if folder.exists() else ():
                if path.is_file() and not path.is_symlink() and path.suffix != '.lock':
                    relative = path.relative_to(folder)
                    if name == 'images':
                        target = Path('images') / relative
                    elif name == 'wecom' and path.name.startswith('state.sqlite3'):
                        target = Path('bot') / relative
                    else:
                        target = Path('data') / name / relative
                    archive.write(path, target.as_posix())
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(['git', 'status', '--porcelain'], cwd=ROOT, text=True).strip())
    manifest = {'source_revision': revision, 'working_tree_dirty': dirty, 'files': {}}
    for path in (dump, output / 'files.zip'):
        manifest['files'][path.name] = checksum(path)
    (output / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print('Backup completed:', output)
    print('Contains private database/files. Transfer securely; never commit it. Env credentials are NOT included.')


if __name__ == '__main__':
    main()
