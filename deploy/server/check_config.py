"""Offline checks only; never print credential values."""
from pathlib import Path
import hashlib
import sys

ROOT = Path(__file__).resolve().parent


def checksum(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def read_env(path):
    result = {}
    for line in path.read_text(encoding='utf-8-sig').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        key, sep, value = line.partition('=')
        if not sep or key.strip() in result:
            raise ValueError(f'{path.name}: invalid or duplicate key')
        if value.startswith(('"', "'")):
            raise ValueError(f'{path.name}: {key}: raw env must not use outer quotes')
        result[key.strip()] = value
    return result


def check(root=ROOT, *, with_bot=False):
    configs = {}
    for name in (('postgres', 'sqlbot', 'wecom') if with_bot else ('postgres', 'sqlbot')):
        path = root / 'config' / f'{name}.env'
        values = read_env(path)
        required = read_env(root / f'{name}.env.example')
        for key in required:
            if not values.get(key) or 'REPLACE_WITH' in values[key]:
                raise ValueError(f'{path.name}: fill {key}')
        configs[name] = values
    app = configs['sqlbot']
    if len(app['SECRET_KEY']) < 32 or len(app['WECOM_SCOPE_KEY']) < 32:
        raise ValueError('Signing keys must have at least 32 characters')
    if with_bot:
        bot = configs['wecom']
        if app['WECOM_SCOPE_KEY'] != bot['WECOM_SCOPE_KEY']:
            raise ValueError('WECOM_SCOPE_KEY differs between app and bot')
        for key in ('SQLBOT_MCP_WORKSPACE_ID', 'SQLBOT_MCP_DATASOURCE_ID', 'SQLBOT_MCP_MODEL_ID'):
            if int(bot[key]) <= 0:
                raise ValueError(f'Invalid {key}')
    read_env(root / '.env')
    print('Configuration fields checked; no connections made and no credentials displayed.')


if __name__ == '__main__':
    try:
        check(with_bot='--with-bot' in sys.argv[1:])
    except (ValueError, FileNotFoundError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
