"""Create local preview secrets once. No external credentials or network access."""
from base64 import urlsafe_b64encode
from pathlib import Path
import secrets


def configure(root):
    root.mkdir(exist_ok=True, mode=0o700)
    files = {'db.env', 'backend.env', 'analytics.env', 'adapter.env', 'connection.key', 'login.txt'}
    existing = {p.name for p in root.iterdir()} & files
    if existing == files:
        return
    if existing:
        raise SystemExit('Incomplete preview configuration. Restore deploy/preview/private from backup.')

    def save(name, value):
        with (root / name).open('x', encoding='utf8', newline='\n') as stream:
            stream.write(value + '\n')
        (root / name).chmod(0o600)

    password, adapter, analytics = [secrets.token_hex(32) for _ in range(3)]
    save('db.env', f'POSTGRES_PASSWORD={secrets.token_hex(32)}\nAPP_PASSWORD={password}')
    save('backend.env', f'POSTGRES_PASSWORD={password}\nDJANGO_SECRET_KEY={secrets.token_hex(40)}\n'
         f'ENERGY_ADAPTER_TOKEN={adapter}\nANALYTICS_SERVICE_TOKEN={analytics}')
    save('analytics.env', f'ANALYTICS_POSTGRES_PASSWORD={password}\nANALYTICS_INTERNAL_TOKEN={analytics}')
    save('adapter.env', f'ENERGY_ADAPTER_TOKEN={adapter}\n'
         f'ENERGY_AGG_TARGET_DSN=host=db dbname=student user=energy password={password}')
    save('connection.key', urlsafe_b64encode(secrets.token_bytes(32)).decode())
    save('login.txt', 'operator@preview.local\n' + secrets.token_urlsafe(18))


if __name__ == '__main__':
    configure(Path(__file__).resolve().parent / 'private')
