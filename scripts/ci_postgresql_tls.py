"""Enable verified TLS on this job's disposable PostgreSQL service only.

The CLI requires ``CI=true``, a numeric ``CI_JOB_ID`` and the postgres service on port 5432.
The database and user are dezk_ci with the disposable password dezk-ci-only.
The verified TLS tests read .ci-postgresql/ca.crt through DEZK_TEST_POSTGRESQL_CA.
This is fixture setup, not deployment tooling or an isolation boundary.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402
import os
import shlex
from pathlib import Path
import time
from datetime import datetime, timedelta, UTC
from ipaddress import ip_address
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID

import psycopg
from psycopg import sql


def fixture_certificates(host):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    authority_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    authority_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'CI PostgreSQL fixture CA')])
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    try:
        alternative = x509.IPAddress(ip_address(host))
    except ValueError:
        alternative = x509.DNSName(host)
    # Protected root-service fixtures connect through a loopback TCP bridge.
    alternatives = [alternative]
    loopback = x509.IPAddress(ip_address('127.0.0.1'))
    if loopback not in alternatives:
        alternatives.append(loopback)
    now = datetime.now(UTC)
    authority = (x509.CertificateBuilder().subject_name(authority_name).issuer_name(authority_name)
        .public_key(authority_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(authority_key, hashes.SHA256()))
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(authority_name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(authority_key, hashes.SHA256()))
    pem = [cert.public_bytes(serialization.Encoding.PEM).decode(), key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()]
    return authority.public_bytes(serialization.Encoding.PEM), pem


def configure_service(parameters, host, directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    certificate = directory / 'ca.crt'
    authority, pem = fixture_certificates(host)
    certificate.write_bytes(authority)
    with psycopg.connect(**parameters, autocommit=True) as db:
        data = Path(db.execute('SHOW data_directory').fetchone()[0])
        token = 'ci-schema-' + uuid4().hex
        server_files = [data / (token + suffix) for suffix in ('.crt', '.key')]
        for content, target in zip(pem, server_files, strict=True):
            # install keeps synthetic server-side private keys mode 0600.
            program = 'install -m 600 /dev/stdin ' + shlex.quote(str(target))
            db.execute(sql.SQL('COPY (SELECT unnest({}::text[])) TO PROGRAM {}').format(
                sql.Literal(content.splitlines()), sql.Literal(program)))
        for setting, value in (('ssl_cert_file', str(server_files[0])), ('ssl_key_file', str(server_files[1]))):
            db.execute(sql.SQL('ALTER SYSTEM SET {}={}').format(sql.Identifier(setting), sql.Literal(value)))
        db.execute('ALTER SYSTEM SET ssl=on')
        if not db.execute('SELECT pg_reload_conf()').fetchone()[0]:
            raise RuntimeError('CI PostgreSQL did not reload its test certificate.')
    verified = dict(parameters, sslmode='verify-full', sslrootcert=str(certificate),
                    require_auth='scram-sha-256', connect_timeout=2)
    deadline = time.monotonic() + 10
    while True:
        try:
            with psycopg.connect(**verified, autocommit=True) as db:
                if db.execute('SELECT ssl FROM pg_stat_ssl WHERE pid=pg_backend_pid()').fetchone() != (True,):
                    raise RuntimeError('CI PostgreSQL did not negotiate TLS.')
            return certificate
        except psycopg.Error:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def main():
    names = [dezk_env.get(name) for name in ('DEZK_DB_NAME', 'DEZK_DB_USER', 'DEZK_DB_PASSWORD')]
    if (os.environ.get('CI') != 'true' or not os.environ.get('CI_JOB_ID', '').isdigit()
            or dezk_env.get('DEZK_DB_HOST') != 'postgres' or dezk_env.get('DEZK_DB_PORT', '5432') != '5432'
            or names != ['dezk_ci', 'dezk_ci', 'dezk-ci-only']):
        raise SystemExit('This command configures only the disposable PostgreSQL service of a CI job.')
    if any(key.startswith('PG') for key in os.environ):
        raise SystemExit('Remove ambient PostgreSQL settings before configuring the CI fixture.')
    root = Path(__file__).resolve().parents[1]
    parameters = dict(host='postgres', port=5432, dbname=names[0], user=names[1], password=names[2], connect_timeout=5)
    configure_service(parameters, 'postgres', root / '.ci-postgresql')
    print('Disposable CI PostgreSQL verified TLS and SCRAM are ready.')


if __name__ == '__main__':
    dezk_env.migrate()
    main()
