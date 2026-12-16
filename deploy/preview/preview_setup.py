"""One-shot setup for the private, initially empty preview database only."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import psycopg
from psycopg import sql

from adapter.model import HOURLY_COLUMNS, DAILY_COLUMNS, Settings
from adapter.schema import upgrade_aggregates
from adapter.store import Store


def certificate():
    path = Path('/home/adapter/state')
    crt = path / 'nginx.crt'
    key = path / 'nginx.key'
    now = datetime.now(timezone.utc)
    if crt.exists() and key.exists() and x509.load_pem_x509_certificate(crt.read_bytes()).not_valid_after_utc > now:
        return
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'localhost')])
    cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
            .public_key(private.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName('localhost'), x509.IPAddress(ip_address('127.0.0.1'))]), critical=False)
            .sign(private, hashes.SHA256()))
    key.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    key.chmod(0o600)
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def prepare():
    dsn = os.environ['ENERGY_AGG_TARGET_DSN']
    with psycopg.connect(dsn) as conn:
        if (conn.info.host, conn.info.dbname, conn.info.user) != ('db', 'student', 'energy'):
            raise RuntimeError('Expected private preview database')
        for table, columns, bucket in (
            ('electricity_sensor_readings_hourly', HOURLY_COLUMNS, 'timestamptz'),
            ('electricity_sensor_readings_daily', DAILY_COLUMNS, 'date'),
        ):
            definitions = []
            for column in columns:
                kind = {'bucket_start': bucket, 'sensor_name': 'text'}.get(
                    column, 'bigint' if column.endswith('_count') else 'numeric')
                definitions.append(sql.SQL('{} {}').format(sql.Identifier(column), sql.SQL(kind)))
            conn.execute(sql.SQL('CREATE TABLE IF NOT EXISTS student_schema.{} '
                                 '({}, PRIMARY KEY(bucket_start,sensor_name))').format(
                sql.Identifier(table), sql.SQL(',').join(definitions)))
    upgrade_aggregates(Settings('', dsn))
    store = Store(dsn)
    store.install()
    store.install_directory()
    certificate()


if __name__ == '__main__':
    prepare()
