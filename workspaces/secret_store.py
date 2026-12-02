"""The open secret store of docs/editions.md decision 4a: model provider keys and connector tokens on the host.

Dezk Community Edition has no separate key service, no key transform and no audit service (docs/editions.md decision 4).
An ``OpenSecretStore`` is the key service of one key class. It answers on a Unix socket with the request and
reply shapes of the key protocol (``workspaces.key_protocol``), so the model workers, the reviewer, the
administrative round, the connector service and the web registrar have a socket and the uid of the service that
answers on it.

The request checks are those of ``workspaces.key_service``: ``OpenSecretStore`` runs that key service core
unchanged over three open parts, a store of files (``OpenSecretRecords``), a transform that keeps
the value as it is (``PlainValues``) and an audit stand-in that keeps no record (``OpenKeyAudit``).
So the closed request shapes, the binding checks, the caller roles on the kernel peer credentials
and the calls to the authority service are those of the key service core.
These checks are application guards. The directory mode and owner are the operating-system control.

A value is on the disk without encryption, and the service keeps no audit record: the open edition
makes no protection at rest or audit claim for it. A retirement removes the value and keeps the
binding as a retired record, so a retired handle cannot be resolved or created again.
Another edition does not import this module.
"""

from contextlib import ExitStack, contextmanager
import fcntl
import json
import multiprocessing
import os
from pathlib import Path
import resource
import signal
import stat
from uuid import UUID, uuid4

from .key_service import KeyServiceCore
from .firecracker import ProviderDenied
from .service_rpc import ServiceStop, rpc, serve


OPEN_KEY_CLASSES = ('model-provider-key', 'delegated-token', 'search-provider-key', 'site-login')
# docs/editions.md decision 2b (owner, 2026-11-22): the open edition has no OAuth, so a store service serves only
# these classes. The record files keep the four classes of the decision 4a design note.
# The delegated-token class only for a member's pasted plain MCP key (`pasted_mcp_key_only`).
# `site-login` keeps only the sign-in authenticator seeds of ADR 0245; the open edition has no saved site
# sign-ins.
SERVED_KEY_CLASSES = ('model-provider-key', 'search-provider-key', 'delegated-token', 'site-login')
# The built-in providers whose grants are OAuth or retired; the open store refuses them.
REFUSED_TOKEN_PROVIDERS = frozenset({'google', 'google-admin', 'gitlab', 'microsoft'})
# The start of the secret of a sign-in to an MCP server (`mcp_bearer.SECRET_PREFIX`); this module does not import the
# OAuth code.
SIGN_IN_PREFIX = b'mcp-oauth-'
OPEN_ACTIONS = frozenset({'ping', 'create', 'resolve', 'retire'})
# The fields of a pasted MCP key request that the key service reads (R7-K): the store refuses each other field,
# as the closed request shapes of the other open classes do.
TOKEN_FIELDS = frozenset({'action', 'handle', 'binding', 'secret', 'dispatch', 'intent'})
# A key file holds a binding and a value of at most key_protocol.TOKEN_LIMIT bytes in base64.
FILE_LIMIT = 65536
ROLES = ('resolver_uid', 'registrar_uid', 'reviewer_uid', 'admin_uid', 'tester_uid')
CONFIG_FIELDS = frozenset({'key_class', 'root', 'socket', 'authority', *ROLES})


def _private_directory(path, uid):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o077:
        raise ProviderDenied('The secret store directory must be a private directory of its service.')


class OpenSecretRecords:
    """The key records of one key class in a private directory: one file for each handle.

    It gives the record calls that the key service makes. The key service holds its own
    lock around each call; the directory lock keeps a second service off the same directory.
    """

    def __init__(self, root, key_class):
        if key_class not in OPEN_KEY_CLASSES:
            raise ProviderDenied('The open secret store does not keep this key class.')
        self.root = Path(root)
        self.key_class = key_class
        self.keys = self.root / 'keys'
        _private_directory(self.root, os.geteuid())
        self.keys.mkdir(mode=0o700, exist_ok=True)
        _private_directory(self.keys, os.geteuid())
        self._lock = os.open(self.root / 'lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(self._lock)
            raise ProviderDenied('Another secret store service uses this directory.') from None
        try:
            configuration = self.root / 'configuration.json'
            if not configuration.exists():
                self._write(configuration, {'identity': str(uuid4()), 'key_class': key_class}, exclusive=True)
            document = self._read(configuration)
            if (type(document) is not dict or set(document) != {'identity', 'key_class'}
                    or document['key_class'] != key_class):
                raise ProviderDenied('The secret store directory belongs to another key class.')
            self.identity = str(UUID(document['identity']))
        except BaseException:
            self.close()
            raise

    def close(self):
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None

    @contextmanager
    def transaction(self, *, readonly=False):
        if self._lock is None:
            raise ProviderDenied('The secret store is closed.')
        yield self

    def state(self):
        return {'identity': self.identity, 'key_class': self.key_class}

    def _path(self, handle):
        return self.keys / (str(UUID(handle)) + '.json')

    def _read(self, path):
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except FileNotFoundError:
            return None
        except OSError:
            raise ProviderDenied('Secret store file unavailable.') from None
        with os.fdopen(descriptor, 'rb') as source:
            data = source.read(FILE_LIMIT + 1)
        try:
            if len(data) > FILE_LIMIT:
                raise ValueError
            return json.loads(data)
        except ValueError:
            raise ProviderDenied('Invalid secret store file.') from None

    def _write(self, path, document, *, exclusive=False):
        """Write a new file and fsync it, then link it in place (``exclusive``) or replace the old file."""
        temporary = path.with_name(f'.{path.name}.{uuid4().hex}')
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            with os.fdopen(descriptor, 'wb') as out:
                out.write(json.dumps(document, sort_keys=True).encode())
                out.flush()
                os.fsync(out.fileno())
            if exclusive:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    raise ProviderDenied('Secret store record exists.') from None
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def key(self, handle):
        document = self._read(self._path(handle))
        if document is None:
            return None
        if (type(document) is not dict or set(document) != {'binding', 'secret', 'retired'}
                or type(document['binding']) is not str or type(document['retired']) is not bool
                or not (document['secret'] is None if document['retired'] else type(document['secret']) is str)):
            raise ProviderDenied('Invalid secret store file.')
        return {'handle': str(UUID(handle)), 'binding': document['binding'],
                'ciphertext': document['secret'] or '', 'retired': document['retired']}

    def insert_key(self, row):
        if row['retired'] is not False or type(row['ciphertext']) is not str or type(row['binding']) is not str:
            raise ProviderDenied('Invalid secret store record.')
        self._write(self._path(row['handle']),
                    {'binding': row['binding'], 'secret': row['ciphertext'], 'retired': False}, exclusive=True)

    def retire_key(self, handle):
        """Remove the value and keep the binding as a retired record."""
        current = self.key(handle)
        if current is not None:
            self._write(self._path(handle), {'binding': current['binding'], 'secret': None, 'retired': True})


class PlainValues:
    """The open edition has no key transform: a value is stored as it is (docs/editions.md decision 4)."""

    def transform(self, operation, binding, handle, value):
        if operation not in ('encrypt', 'decrypt') or type(value) is not str:
            raise ProviderDenied('Invalid secret store value.')
        return value


class OpenKeyAudit:
    """The audit calls of the key service, answered with no record and no audit claim.

    A retirement is in the key record itself, so ``retired`` answers ``False`` here and the
    service reads the retired record.
    """

    def __init__(self, identity):
        self.identity = identity

    def __call__(self, request):
        action = request.get('action') if type(request) is dict else None
        if action == 'reserve':
            return str(uuid4())
        if action == 'retired':
            return False
        if action in ('annotate', 'finish'):
            return True
        raise ProviderDenied('Invalid secret store audit request.')


class OpenSecretStore:
    """One key class of the key protocol, on the host: ``ping``, ``create``, ``resolve`` and
    ``retire``. It refuses each other action before the key service and before any request to the authority.
    ``authority`` is the call to the authority service of this key class."""

    def __init__(self, records, authority, *, resolver_uid, registrar_uid=None, reviewer_uid=None,
                 admin_uid=None, tester_uid=None):
        if not isinstance(records, OpenSecretRecords):
            raise ProviderDenied('The open secret store needs its own records.')
        self.records = records
        self.core = KeyServiceCore(str(records.root), OpenKeyAudit(records.identity), authority, PlainValues(),
                                   allowed_uid=resolver_uid, key_class=records.key_class,
                                   registrar_uid=registrar_uid, reviewer_uid=reviewer_uid,
                                   admin_uid=admin_uid, tester_uid=tester_uid, records=records)

    def handle(self, req, uid):
        if type(req) is not dict or req.get('action') not in OPEN_ACTIONS:
            raise ProviderDenied('The open secret store does not answer this request.')
        if self.records.key_class == 'delegated-token':
            pasted_mcp_key_only(req)
        return self.core.handle(req, uid)

    def close(self):
        self.core.close()


def pasted_mcp_key_only(req):
    """The open edition has no OAuth, so its delegated-token store keeps only a member's pasted
    plain bearer token for a company MCP server. It refuses a built-in provider (a first-party OAuth
    provider or GitLab), a label that is not an MCP label, the secret of a sign-in to an MCP server or another JSON
    secret, a
    token replacement (a refresh), every resolve intent but a run's dispatch and a request field that the key service
    does not read for a pasted key (``TOKEN_FIELDS``). The authority service
    checks that the label is the company's MCP server that takes a member's own token. This is an
    application guard, not an OAuth path."""
    import base64
    import binascii
    from .connector_endpoint_registry import LABEL
    action = req['action']
    if action == 'ping':
        return
    binding = req.get('binding')
    provider = binding.get('provider') if type(binding) is dict else None
    if (action == 'replace' or not set(req) <= TOKEN_FIELDS or type(provider) is not str
            or provider in REFUSED_TOKEN_PROVIDERS
            or not LABEL.fullmatch(provider)
            or action == 'resolve' and req.get('intent', 'dispatch') != 'dispatch'):
        raise ProviderDenied('The open secret store keeps only pasted MCP keys.')
    if action == 'create':
        try:
            value = base64.b64decode(req.get('secret'), validate=True) if type(req.get('secret')) is str else b''
        except (binascii.Error, ValueError):
            value = b''
        if (not 8 <= len(value) <= 4096 or any(byte < 33 or byte > 126 for byte in value)
                or value.startswith((SIGN_IN_PREFIX, b'{', b'['))):
            raise ProviderDenied('The open secret store keeps only pasted MCP keys.')


def secret_store_config(key_class, *, root, socket, authority, resolver_uid, registrar_uid=None,
                        reviewer_uid=None, admin_uid=None, tester_uid=None):
    """The checked configuration of one open secret store service."""
    config = {'key_class': key_class, 'root': str(root), 'socket': str(socket), 'authority': str(authority),
              'resolver_uid': resolver_uid, 'registrar_uid': registrar_uid, 'reviewer_uid': reviewer_uid,
              'admin_uid': admin_uid, 'tester_uid': tester_uid}
    return _config_checked(config)


def _config_checked(config):
    if (type(config) is not dict or set(config) != CONFIG_FIELDS or config['key_class'] not in SERVED_KEY_CLASSES
            or any(type(config[name]) is not str or not os.path.isabs(config[name])
                   for name in ('root', 'socket', 'authority'))
            or type(config['resolver_uid']) is not int or config['resolver_uid'] < 0
            or any(config[name] is not None and (type(config[name]) is not int or config[name] < 0)
                   for name in ROLES)):
        raise ProviderDenied('Invalid open secret store configuration.')
    return dict(config)


def secret_store_process(config, uid, gid):
    """Serve one open secret store as ``uid``:``gid`` until SIGTERM.

    Started as root, it makes the store directory private to ``uid`` and drops to it.
    Started as ``uid`` itself, the directory must already be private to ``uid``.
    """
    config = _config_checked(config)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    if os.geteuid() != uid:
        root = Path(config['root'])
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chown(root, uid, gid)
        os.setgroups([gid])
        os.setgid(gid)
        os.setuid(uid)
    with ServiceStop() as stop, ExitStack() as closing:
        records = OpenSecretRecords(config['root'], config['key_class'])
        closing.callback(records.close)
        core = OpenSecretStore(records, lambda request: rpc(config['authority'], request),
                               **{name: config[name] for name in ROLES})
        stop.run(lambda: serve(config['socket'], core, gid), poll_interval=0.1)


def start_secret_store(config, uid, gid):
    """The launcher entry point: start one open secret store service for its key class. It returns
    the process and the ``{'socket', 'uid'}`` that the callers of the key service of this class get."""
    config = _config_checked(config)
    if type(uid) is not int or type(gid) is not int or uid < 0 or gid < 0:
        raise ProviderDenied('Invalid open secret store identity.')
    process = multiprocessing.get_context('spawn').Process(target=secret_store_process, args=(config, uid, gid),
                                                           name='secret-store-' + config['key_class'])
    process.start()
    return process, {'socket': config['socket'], 'uid': uid}
