"""ADR 0166 trusted database profile seam.

The host reads operator material and supplies a private profile to each trusted
control-plane process. Profile selection does not create a tenant principal.
"""
from dataclasses import dataclass, field
import json
import os
import fcntl
from pathlib import Path
import re
import stat
from uuid import UUID

from django.core.exceptions import ImproperlyConfigured
from control_plane import dezk_env


FIELDS = {'schema', 'database', 'user', 'password', 'host', 'port', 'sslrootcert', 'database_identity'}
PROFILE_ENV = 'DEZK_DB_PROFILE'
PROFILE_FD_ENV = 'DEZK_DB_PROFILE_FD'
DISPOSABLE_ENV = 'DEZK_DISPOSABLE_DATABASE'
LEGACY_ENV = {prefix + name for prefix in dezk_env.prefixes('DEZK_DB_') for name in ('ENGINE', 'PATH', 'NAME', 'USER', 'PASSWORD', 'HOST', 'PORT')}
REFUSAL = 'The configured control-plane database profile is unavailable or invalid.'


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError
        result[key] = value
    return result


# The database client labels of the open services (each process's ``application_name``).
CLIENTS = ('control-plane', 'launcher', 'web', 'operator', 'publisher', 'connector-authority', 'connector-registry',
           'model-selection-registry', 'model-key-registry')


def added_clients():
    """docs/editions.md: the client labels of the services of an extension (its ``database_clients``
    part); the open tree has none. Read only for a label that is not open, so an open service never loads an
    extension. The tree decides, not the edition setting of the process."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return ()
    from workspaces.extensions import provided
    return tuple(provided('database_clients', {'DEZK_EDITION': COMMERCIAL}))


@dataclass(frozen=True)
class DatabaseProfile:
    database: str
    user: str
    password: str = field(repr=False)
    host: str
    port: int
    sslrootcert: str
    database_identity: UUID

    def django(self, *, client='control-plane'):
        if client not in CLIENTS and client not in added_clients():
            raise ImproperlyConfigured('The database client label is invalid.')
        return {'ENGINE': 'django.db.backends.postgresql', 'NAME': self.database, 'USER': self.user,
                'PASSWORD': self.password, 'HOST': self.host, 'PORT': str(self.port),
                'CONN_MAX_AGE': 0, 'CONN_HEALTH_CHECKS': False,
                'OPTIONS': {'sslmode': 'verify-full', 'sslrootcert': self.sslrootcert,
                            'sslcertmode': 'disable',
                            'connect_timeout': 5, 'application_name': 'agent-platform-' + client}}

    def document(self):
        return {'schema': 1, 'database': self.database, 'user': self.user, 'password': self.password,
                'host': self.host, 'port': self.port, 'sslrootcert': self.sslrootcert,
                'database_identity': str(self.database_identity)}


class PrivateDatabaseProfileSource:
    def read(self, path: Path) -> DatabaseProfile:
        try:
            path = Path(path)
            if not path.is_absolute() or path.resolve() != path:
                raise ValueError
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                parent = path.parent.stat()
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or stat.S_IMODE(info.st_mode) != 0o600 or info.st_uid not in (0, os.geteuid())
                        or parent.st_uid != info.st_uid or stat.S_IMODE(parent.st_mode) != 0o700):
                    raise ValueError
                data = stream.read(16385)
            if len(data) > 16384:
                raise ValueError
            return self._parse(data)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError):
            raise ImproperlyConfigured(REFUSAL) from None

    def read_descriptor(self, descriptor):
        try:
            if type(descriptor) is not int or descriptor < 3:
                raise ValueError
            info = os.fstat(descriptor)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600
                    or fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE != os.O_RDONLY):
                raise ValueError
            return self._parse(os.pread(descriptor, 16385, 0))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, UnicodeError):
            raise ImproperlyConfigured(REFUSAL) from None

    def _parse(self, data):
        if len(data) > 16384:
            raise ValueError
        value = json.loads(data, object_pairs_hook=_pairs)
        if (type(value) is not dict or set(value) != FIELDS or type(value['schema']) is not int
                or value['schema'] != 1 or value['host'] != '127.0.0.1'
                or type(value['port']) is not int or not 1 <= value['port'] <= 65535
                or any(type(value[key]) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', value[key])
                       for key in ('database', 'user'))
                or type(value['password']) is not str or not 32 <= len(value['password']) <= 256
                or any(not 33 <= ord(char) <= 126 for char in value['password'])):
            raise ValueError
        identity = UUID(value['database_identity'])
        if str(identity) != value['database_identity']:
            raise ValueError
        ca = Path(value['sslrootcert'])
        if not ca.is_absolute() or ca.resolve() != ca:
            raise ValueError
        info = ca.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022):
            raise ValueError
        return DatabaseProfile(**{key: value[key] for key in (
            'database', 'user', 'password', 'host', 'port', 'sslrootcert')}, database_identity=identity)


def from_environment(environment):
    if LEGACY_ENV.intersection(environment):
        raise ImproperlyConfigured('A database profile conflicts with legacy database configuration.')
    if dezk_env.contains(PROFILE_ENV, environ=environment) and dezk_env.contains(PROFILE_FD_ENV, environ=environment):
        raise ImproperlyConfigured('The file and descriptor database profiles conflict.')
    if dezk_env.contains(PROFILE_FD_ENV, environ=environment):
        try:
            value = dezk_env.require(PROFILE_FD_ENV, environ=environment)
            if not re.fullmatch(r'[0-9]+', value):
                raise ValueError
            return PrivateDatabaseProfileSource().read_descriptor(int(value))
        except (TypeError, ValueError):
            raise ImproperlyConfigured(REFUSAL) from None
    return PrivateDatabaseProfileSource().read(Path(dezk_env.require(PROFILE_ENV, environ=environment)))


def descriptor_for_service(path, *, expected=None):
    """Root opens one read-only capability; no UID-owned credential copy remains."""
    if os.geteuid() != 0:
        raise ImproperlyConfigured(REFUSAL)
    profile = PrivateDatabaseProfileSource().read(Path(path))
    if expected is not None and profile != expected:
        raise ImproperlyConfigured('The database profile changed during startup.')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if PrivateDatabaseProfileSource().read_descriptor(descriptor) != profile:
            raise ImproperlyConfigured(REFUSAL)
    except Exception:
        os.close(descriptor)
        raise
    return descriptor, {PROFILE_FD_ENV: str(descriptor)}


def inherited_descriptors(environment):
    if not dezk_env.contains(PROFILE_FD_ENV, environ=environment):
        return ()
    descriptor = int(dezk_env.require(PROFILE_FD_ENV, environ=environment))
    # Fail before starting a child if its descriptor is no longer available.
    PrivateDatabaseProfileSource().read_descriptor(descriptor)
    return (descriptor,)


def verify_identity(connection, expected):
    try:
        if connection.vendor != 'postgresql':
            raise ValueError
        with connection.cursor() as cursor:
            cursor.execute('SELECT identity FROM tenancy_controlplanedatabaseidentity WHERE id=1')
            row = cursor.fetchone()
        if row is None or UUID(str(row[0])) != UUID(str(expected)):
            raise ValueError
    except Exception:
        connection.close()
        raise ImproperlyConfigured('The control-plane database identity is unavailable or conflicts.') from None


def verify_listener_identity(connection, expected):
    try:
        row = connection.execute('SELECT identity FROM tenancy_controlplanedatabaseidentity WHERE id=1').fetchone()
        if row is None or UUID(str(row[0])) != UUID(str(expected)):
            raise ValueError
    except Exception:
        connection.close()
        raise ImproperlyConfigured('The publication listener database identity is unavailable or conflicts.') from None


def configured_connection(sender, connection, **kwargs):
    from django.conf import settings
    expected = getattr(settings, 'CONTROL_PLANE_DATABASE_IDENTITY', None)
    if expected is not None and connection.alias == 'default':
        verify_identity(connection, expected)


def require_migrated(connection):
    from .database_grants import require_current_schema, require_runtime_grants
    require_current_schema(connection)
    require_runtime_grants(connection)


def service_database_selection(environment=None):
    """Select one closed child source and the descriptors its exec needs.

    A disposable fixture child gets an empty selection and uses the inherited
    fixture PostgreSQL database.
    """
    environment = os.environ if environment is None else environment
    if dezk_env.contains(PROFILE_ENV, environ=environment):
        raise ImproperlyConfigured('Database clients require an inherited profile descriptor.')
    if dezk_env.contains(PROFILE_FD_ENV, environ=environment):
        from_environment(environment)
        descriptors = inherited_descriptors(environment)
        return {'database_profile_fd': descriptors[0]}, descriptors
    return {}, ()


def configure_service_database(config, client, environment=None):
    """Apply a trusted child source; no SQLite selector remains."""
    environment = os.environ if environment is None else environment
    if 'database_profile_fd' in config:
        descriptor = config['database_profile_fd']
        if (type(descriptor) is not int or descriptor < 3 or 'database' in config
                or dezk_env.contains(PROFILE_ENV, environ=environment)
                or dezk_env.get(PROFILE_FD_ENV, environ=environment) not in (None, str(descriptor))):
            raise ImproperlyConfigured('The service database selectors conflict.')
        dezk_env.put(environment, PROFILE_FD_ENV, str(descriptor))
        dezk_env.put(environment, 'DEZK_DB_CLIENT', client)
        from_environment(environment).django(client=client)
        dezk_env.pop(DISPOSABLE_ENV, None, environ=environment)
    else:
        # A disposable fixture child uses the inherited fixture
        # PostgreSQL database. A file-shaped SQLite selector is refused.
        if (dezk_env.contains(PROFILE_ENV, environ=environment) or dezk_env.contains(PROFILE_FD_ENV, environ=environment)
                or 'database' in config or 'source_database' in config
                or dezk_env.get('DEZK_DB_ENGINE', environ=environment) != 'postgresql'):
            raise ImproperlyConfigured('The service database selectors conflict.')
        dezk_env.put(environment, DISPOSABLE_ENV, '1')
    configure_service_mail(client, environment)


def configure_service_mail(client, environment=None):
    """Keep private SMTP configuration with the web process only."""
    environment = os.environ if environment is None else environment
    if client != 'web':
        # Registry and authority processes do not send mail. Their distinct
        # UIDs must not need the web identity's private SMTP credential.
        for key in tuple(environment):
            if key.startswith(dezk_env.prefixes('DEZK_EMAIL_')):
                environment.pop(key)
