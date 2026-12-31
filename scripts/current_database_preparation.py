"""Prepare one genuinely new configured-dev database through normal operators.

This is not a migration engine, recovery authority or installed qualification.
Partial state remains for inspection; this call never retries or deletes it.
"""
from dataclasses import dataclass
import hashlib
import importlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

from control_plane import dezk_env
from workspaces.retention import CONTROLLER_POLICY_CAPACITY

import psycopg
from psycopg import sql

from workspaces.operator_records import digest
from workspaces.errors import ProviderDenied
from workspaces.edition import own_edition
from workspaces.network_observation_selection import publish_record, sync_directory

SOURCE = Path(__file__).resolve().parents[1]
REFUSAL = 'Complete genuine fresh current database preparation required.'


def service_members():
    """docs/editions.md: the preparation class of the members that only the edition of a launch service prepares
    (the launch part ``member_preparation``), or None in an open tree, which knows no such member. A tree with
    extensions that gives no such part refuses (``EditionRefused``) before any effect of the preparation; it never
    takes the open preparation (audit 18, N18-SL-2); a part that gives no subclass of the open preparation
    class, None too, refuses as well. This is an application guard."""
    from collections.abc import Collection, Mapping
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_class
    members = launch_class('member_preparation', _Preparation, methods=('refuses_start', 'accounts', 'prepare'))
    if members is None:
        return None
    budgets = getattr(members, 'budget_slots', None)
    folders = members.source_folders
    if (not isinstance(budgets, Mapping)
            or any(not isinstance(key, str) or not key or type(count) is not int or count < 0
                   for key, count in budgets.items())
            or not isinstance(folders, Mapping)
            or any(not isinstance(key, str) or not key or not isinstance(folder, str) or not folder
                   for key, folder in folders.items())
            or any(not isinstance(names, Collection) or isinstance(names, (str, bytes, bytearray, memoryview))
                   or any(not isinstance(name, str) or not name for name in names)
                   for names in (members.early_members, members.direct_members))):
        raise EditionRefused('The member_preparation launch part is malformed.')
    return members


def budget_directory_allowed(state, directory):
    """A budget directory is directly in ``state/current-database-budgets``, or in a further budget parent that a
    launch service of this tree's edition allows (part ``budget_parents``); no part of it is a symlink. The tree, not
    the environment, selects the edition: a tree without the part allows only the first parent."""
    state, directory = Path(state), Path(directory)
    parent = directory.parent
    if any(path.is_symlink() for path in (directory, parent, parent.parent)):
        return False
    if parent == state / 'current-database-budgets':
        return True
    from workspaces.edition import COMMERCIAL, open_tree
    from workspaces.extensions import launch_part
    parents = None if open_tree() else launch_part('budget_parents', {'DEZK_EDITION': COMMERCIAL})
    return parents is not None and parents(state, parent)

def _directory(path, uid=0, *, existing=False):
    path.mkdir(mode=0o700, exist_ok=existing)
    info = path.lstat()
    if path.is_symlink() or info.st_mode & 0o077 or info.st_uid != 0:
        raise ProviderDenied(REFUSAL)
    os.chown(path, uid, uid)
    return path


def _file(path, content, uid=0):
    data = content if type(content) is bytes else json.dumps(content, sort_keys=True, separators=(',', ':')).encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(descriptor, 'wb') as output:
        output.write(data); output.flush(); os.fsync(output.fileno())
        os.fchown(output.fileno(), uid, uid)
    sync_directory(path.parent)
    return path


# Other leaf scripts use the leaf steps below too. They return statements and documents; each caller
# runs the statements on its own connection.

def budget_slots(service):
    """The budget slot files of one leaf: the content service one for each request thread and 4 more, and
    controller admission 12. docs/editions.md: the preparation class of a launch service gives the slots of its
    own members (``budget_slots``). Every other leaf has two."""
    from workspaces.runtime_postgresql_primitives import CONTENT_CONNECTION_SLOTS, CONTROLLER_CONNECTION_SLOTS
    members = service_members()
    return {**({} if members is None else members.budget_slots), 'content-service': CONTENT_CONNECTION_SLOTS,
            'controller-admission': CONTROLLER_CONNECTION_SLOTS}.get(service, 2)


def prepare_state_layout(state):
    """The private directories of a fresh preparation; the lock and budget parents are traversable."""
    for name in ('profiles', 'attempts', 'current-database-locks', 'current-database-budgets'):
        container = _directory(state / name)
        if name in ('current-database-locks', 'current-database-budgets'):
            container.chmod(0o711)
    _directory(state / 'pins', existing=True)


def member_roles():
    """Fresh owner, migrator and runtime role names and passwords for one member."""
    token = uuid4().hex
    return SimpleNamespace(owner='owner_' + token, login='migrator_' + token, runtime='runtime_' + token,
        login_password=secrets.token_hex(32), runtime_password=secrets.token_hex(32))


# A login limit stops a connection leak in one role before it fills the server. It is a backstop:
# the server's max_connections and the install's ConnectionUsedPercent alarm are the ceiling. On 2026-11-20
# no client held more than 8 connections on dev or another install (3 h, every 5 s, with dev upgrades). The limit
# follows the schema that the member owns; the control plane owns public and shares the app role limit.
# The hostname state role is not one client: the egress service of each running computer and the browser service
# of each turn log in with it. With 16, 15 running computers used every login (load test, 2026-12-31).
SCHEMA_CONNECTION_LIMITS = {'public': 80, 'content_service': 80, 'controller_execution': 32, 'hostname_state': 120}
LEAF_CONNECTION_LIMIT, MIGRATOR_CONNECTION_LIMIT = 16, 8


def connection_limit(schema):
    """The runtime role limit of the member that owns `schema`."""
    return SCHEMA_CONNECTION_LIMITS.get(schema, LEAF_CONNECTION_LIMIT)


def role_statements(roles, schema):
    """Cluster statements that create the member's roles; the migrator acts as the owner."""
    owner, login, runtime = map(sql.Identifier, (roles.owner, roles.login, roles.runtime))
    return [sql.SQL('CREATE ROLE {} NOLOGIN').format(owner),
        sql.SQL('CREATE ROLE {} LOGIN INHERIT CONNECTION LIMIT {} PASSWORD {}').format(
            login, sql.Literal(MIGRATOR_CONNECTION_LIMIT), sql.Literal(roles.login_password)),
        sql.SQL('CREATE ROLE {} LOGIN NOINHERIT CONNECTION LIMIT {} PASSWORD {}').format(
            runtime, sql.Literal(connection_limit(schema)), sql.Literal(roles.runtime_password)),
        sql.SQL('GRANT {} TO {}').format(owner, login)]


def schema_statements(database, namespace, roles, *, public=False):
    """Statements in the target database that give the member its schema and connect rights."""
    owner = sql.Identifier(roles.owner)
    statements = [sql.SQL('REVOKE ALL ON SCHEMA public FROM PUBLIC'),
        sql.SQL('ALTER DEFAULT PRIVILEGES FOR ROLE {} REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC').format(owner),
        sql.SQL('ALTER SCHEMA public OWNER TO {}').format(owner) if public
        else sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}').format(sql.Identifier(namespace), owner)]
    for role in (roles.login, roles.runtime):
        statements.append(sql.SQL('GRANT CONNECT ON DATABASE {} TO {}').format(sql.Identifier(database), sql.Identifier(role)))
    return statements


def schema_environment(service, instance, version, common, roles):
    """The schema authority migrator environment of one leaf member."""
    return dict(DJANGO_SETTINGS_MODULE='schema_authority.settings', SCHEMA_SERVICE=service, SCHEMA_INSTANCE=instance,
        SCHEMA_VERSION=str(version), SCHEMA_DATABASE_NAME=common['database'], SCHEMA_DATABASE_USER=roles.login,
        SCHEMA_DATABASE_PASSWORD=roles.login_password, SCHEMA_DATABASE_HOST=common['host'],
        SCHEMA_DATABASE_PORT=str(common['port']), SCHEMA_DATABASE_CA=common['sslrootcert'], SCHEMA_DATABASE_ROLE=roles.owner)


def leaf_document(state, service, version, common, uid):
    """The runtime profile of one leaf member, with its new budget directory and slot files."""
    identity, store = str(uuid4()), str(uuid4())
    epoch = service != 'network-observation'
    budget = _directory(state / 'current-database-budgets' / (identity + '-' + store + ('-1' if epoch else '')), uid)
    for slot in range(budget_slots(service)):
        _file(budget / str(slot), b'', uid)
    document = dict(schema=1, service=service, schema_version=version, **common,
        database_identity=identity, store=store, budget_directory=str(budget))
    if epoch:
        document['epoch'] = 1
    return document


def grant_statements(namespace, runtime, rules, updates):
    """The runtime role's schema usage and its exact table and column rights."""
    schema, role = sql.Identifier(namespace), sql.Identifier(runtime)
    statements = [sql.SQL('GRANT USAGE ON SCHEMA {} TO {}').format(schema, role)]
    for table, rights in rules.items():
        if rights:
            statements.append(sql.SQL('GRANT ' + ','.join(sorted(rights)) + ' ON {}.{} TO {}').format(
                schema, sql.Identifier(table), role))
        if updates.get(table):
            statements.append(sql.SQL('GRANT UPDATE({}) ON {}.{} TO {}').format(
                sql.SQL(',').join(map(sql.Identifier, sorted(updates[table]))), schema, sql.Identifier(table), role))
    return statements


def generated_grants(namespace):
    """The table and column rights of a schema authority leaf: those of its generated contract and those that an
    extension adds (``workspaces.runtime_postgresql_schema.runtime_rights``)."""
    from workspaces.runtime_postgresql_schema import runtime_rights
    return runtime_rights(importlib.import_module('workspaces.' + namespace + '_schema_generated'))


def generated_functions(namespace):
    """The functions that the generated contract of a schema authority leaf lets its runtime role execute."""
    return importlib.import_module('workspaces.' + namespace + '_schema_generated').EXECUTABLE_FUNCTIONS


def leaf_binding(service, path, uid):
    """The live binding of a prepared leaf profile, read through the normal profile reader."""
    from scripts.current_database_snapshot import read_runtime_profile
    from workspaces.runtime_postgresql_profile import BoundedServiceConnectionFactory, service_profile_binding
    from workspaces.runtime_postgresql_primitives import CONTENT_CONNECTION_SLOTS, CONTROLLER_CONNECTION_SLOTS
    # Note: the open budget opens only its fixed slot counts; a launch service member with another count
    # (``budget_slots``) is read as a counted budget of at most that many slots, as its own factory reads it.
    slots = budget_slots(service)
    sizes = (dict(slots=slots) if slots in (2, CONTENT_CONNECTION_SLOTS, CONTROLLER_CONNECTION_SLOTS)
             else dict(slots=None, max_slots=slots))
    factory = BoundedServiceConnectionFactory(read_runtime_profile(service, path, uid), expected_uid=uid,
        application_name='agent-platform-current-preparation', refusal=REFUSAL, **sizes)
    try: return service_profile_binding(factory)
    finally: factory.close()


def selection_value(service, path, binding, operator):
    """The pin record of a prepared member; callers add their member facts."""
    return dict(schema=1, service=service, runtime_profile=str(path),
        profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), binding=binding, operator=operator)


def publish_selection(pin, marker, value, **facts):
    """Publish the required marker, then the pin that it names by digest."""
    publish_record(marker, dict(schema=1, service=value['service'], launch_sha256=digest(value), **facts))
    publish_record(pin, value)


def _genuine_creation(experiment):
    from scripts.current_database_creation import FreshCurrentDatabaseCreation
    creation = getattr(experiment, '_fresh_current_creation', None)
    # docs/editions.md: the preparation class of a launch service refuses the start options of its own edition that
    # a fresh preparation does not take (``refuses_start``).
    members = service_members()
    if (type(creation) is not FreshCurrentDatabaseCreation or creation._experiment is None
            or creation._experiment() is not experiment or creation._sealed
            or members is not None and members.refuses_start(experiment.args)):
        raise ProviderDenied(REFUSAL)
    creation._check()
    return creation


def model_gate_identity():
    """Read the existing normal host model account and exact serialization file."""
    import stat
    from scripts.fixture_helpers import HOST_MODEL_GATE, host_model_account
    info = HOST_MODEL_GATE.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid <= 0
            or info.st_mode & 0o077 or HOST_MODEL_GATE.resolve() != HOST_MODEL_GATE):
        raise ProviderDenied('Normal host model gate identity required.')
    return info.st_uid, host_model_account(info.st_uid).pw_gid, info.st_dev, info.st_ino


def compile_members(experiment):
    """Use only the real normal consumers and fixed canonical instance table."""
    from scripts.current_database_baseline import named_component_requirements
    from schema_authority.topology_bindings import OrdinaryTopologySelector
    from scripts.demo_service_identities import ServiceIdentities
    roles = experiment.service_identities
    if (type(roles) is not ServiceIdentities or roles.publisher != experiment.publisher_uid
            or len(experiment.consumer_uids) != 4 or not experiment.launch_tenants
            or any(str(UUID(value)) != value for value in experiment.launch_tenants)):
        raise ProviderDenied(REFUSAL)
    required = named_component_requirements(experiment.args)
    services = {name: item.service for name, item in required.items() if name != 'hostname-component'}
    # docs/editions.md (audit 14 SH-N3): the tree decides the database layout of a preparation, as the
    # topology selector does.
    edition = own_edition()
    if 'hostname-component' in required:
        # The open edition's hostname component has only the state database.
        from workspaces.hostname_state import HOSTNAME_GROUP_SERVICES, hostname_groups
        services.update({'hostname-component/' + group: HOSTNAME_GROUP_SERVICES[group]
                         for group in hostname_groups(edition)})
    layout = OrdinaryTopologySelector().select(frozenset(services))
    model_uid, _gid, _device, _inode = model_gate_identity()
    explicit = {'model-ledger': model_uid, 'host-model-gate': model_uid,
        'content-service': experiment.consumer_uids[0], 'alert-notifier': experiment.alerts_uid}
    # docs/editions.md: a launch service names the accounts of the members that only its edition prepares.
    members = service_members()
    if members is not None:
        explicit.update(members.accounts(experiment))
    result = {}
    for binding in layout.bindings:
        name = binding.member
        # The connector account serves the call log of each connector.
        uid = roles.connector if services.get(name) == 'connector-call-log' else explicit.get(name, 0)
        if (type(uid) is not int or uid < 0 or uid and uid not in experiment.reserved_uids and not (name in ('model-ledger', 'host-model-gate') and uid == model_uid)
                or name != 'control-plane' and binding.schema_instance.source.service != services[name]):
            raise ProviderDenied(REFUSAL)
        result[name] = (services[name], uid, 'public' if binding.schema_instance is None else binding.schema_instance.target_schema)
    # With the domain table, the audit sink socket runs under the audit account; without the
    # table the sink keeps its own account.
    from workspaces.service_domain import selected_domains
    if (experiment.audit_sink_uid == experiment.custody_uid
            or (experiment.audit_sink_uid == experiment.audit_uid) != (selected_domains(experiment) is not None)
            or set(result) != set(services)):
        raise ProviderDenied(REFUSAL)
    return result


@dataclass(frozen=True)
class PreparedMember:
    service: str
    uid: int
    namespace: str
    path: Path
    bootstrap: Path | None
    operator_environment: dict


class _Preparation:
    def __init__(self, experiment):
        self.experiment = experiment
        self.creation = _genuine_creation(experiment)
        self.state, self.args = experiment.state, experiment.args
        self.compiled = compile_members(experiment)
        actual = {name.split('/')[0] if name.startswith('hostname-component/') else name for name in self.compiled}
        if actual != set(self.creation._members):
            raise ProviderDenied('Fresh creation options changed before preparation.')
        self.model_identity = model_gate_identity()
        self.members, self.documents = {}, {}
        self.identities()
        self.params = self.creation._connection.info.get_parameters()
        self.params.update(password=self.creation._connection.info.password, dbname=self.creation.database,
            sslmode='verify-full', require_auth='scram-sha-256', gssencmode='disable', sslcertmode='disable')
        # Never copy ambient libpq credentials or a service selector to children.
        self.params = {key: self.params[key] for key in ('dbname', 'user', 'password', 'host', 'port',
            'sslmode', 'sslrootcert', 'require_auth', 'gssencmode', 'sslcertmode')}
        self.attempt = _directory(self.state / 'fresh-current-preparation')
        publish_record(self.attempt / 'request.json', dict(schema=1, operator=self.creation.operator,
            database=self.creation.database, members=sorted(self.compiled)))
        self.request = json.loads((self.attempt / 'request.json').read_text())
        publish_record(self.attempt / 'reserved-outcome.json', dict(schema=1, state='unknown', request_sha256=digest(self.request)))
        prepare_state_layout(self.state)
        for path in self.state.rglob('*'):
            if any(token in path.name for token in ('.sqlite3', '.db-wal', '.db-shm')) or path.name.endswith('.db'):
                raise ProviderDenied('Fresh preparation cannot replace historical SQL state.')
        self.provider = self.provider_identity()
        connector = _directory(self.state / 'connector', experiment.service_identities.connector)
        self.connector_state(connector)
        sync_directory(connector)

    # docs/editions.md: the class of a launch service (the launch part ``member_preparation``) adds the members that
    # only its edition prepares. This class publishes and checks the control plane first and records no audit.
    early_members = ('control-plane',)
    # The private source folder of each member that selects a fresh leaf source, and the members of a launch service
    # that publish a direct record (docs/editions.md).
    source_folders = {'network-observation': 'hostname-egress', 'alert-notifier': 'alerts'}
    direct_members = ()

    def identities(self):
        """The identities of the members of a launch service; this class has none."""

    def leaf_input(self, browser):
        """The current leaf selection of the start (``args.current_leaf_databases``): the browser execution leaf
        when ``browser``; the class of a launch service names its further leaves."""
        from workspaces.leaf_database_delivery import CurrentLeafDatabaseInput
        return CurrentLeafDatabaseInput(str(self.state), browser=browser)

    def connector_state(self, connector):
        """Make the further state of a launch service in the private connector folder ``connector``, before the
        folder is synced; this class makes none."""

    def initialize_provider(self, store):
        """A launch service adds its records to a new provider root; this class adds none."""

    def profile_path(self, name, service):
        """The path of the runtime profile of a member."""
        return self.state / 'profiles' / (name.replace('/', '-') + '.json')

    def member_arguments(self):
        """A launch service sets the launcher arguments of its own members; this class has none."""

    def start_audit(self):
        """A launch service publishes its audit members and starts its audit service; this class has none."""

    def publication(self):
        from workspaces.edition import NullPublication
        return NullPublication()

    def enroll(self):
        """A launch service enrolls its key stores; this class has none."""

    def check(self):
        if (_genuine_creation(self.experiment) is not self.creation
                or compile_members(self.experiment) != self.compiled
                or model_gate_identity() != self.model_identity):
            raise ProviderDenied('Normal current preparation inputs changed.')

    def command(self, argv, environment, *, capture=False):
        self.check()
        result = subprocess.run([sys.executable, *argv], cwd=SOURCE,
            env=dict(PATH='/usr/bin:/bin', LANG='C.UTF-8', **environment),
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        if result.returncode:
            # Preserve the exact private process diagnostics without exposing credentials in UI output.
            name = self.attempt / ('operator-error-' + uuid4().hex + '.log')
            _file(name, (result.stdout + result.stderr).encode())
            raise ProviderDenied('Current database operator step failed; inspect its private preparation attempt.')
        self.check()
        return result.stdout if capture else None

    def provider_identity(self):
        from workspaces.provider_identity import initialize, read
        provider = _directory(self.state / 'provider')
        from workspaces.desktop_provider import desktop_resource_profile
        desktop_resource_profile(provider, self.args.desktop_resource_profile)
        key = secrets.token_bytes(32)
        _file(provider / 'manifest.key', key)
        _file(provider / 'provider.lock', b'')
        store = SimpleNamespace(root=provider, key=key)
        initialize(store); self.initialize_provider(store)
        return read(store)['identity']

    def lock(self, name, uid):
        parent = _directory(self.state / 'network-node' if name == 'node-process'
            else self.state / 'current-database-locks' / name.replace('/', '-'), uid)
        path = _file(parent / ('node.lock' if name == 'node-process' else 'process.lock'), b'', uid)
        info = path.stat()
        return path, info

    def extras(self, name, service, uid):
        e = self.experiment
        if service == 'network-observation': return dict(capacity=4096)
        if service == 'controller-admission': return dict(fleet_identity=self.provider, policy_capacity=CONTROLLER_POLICY_CAPACITY)
        if service == 'host-model-gate':
            model_uid, _gid, device, inode = model_gate_identity()
            if uid != model_uid: raise ProviderDenied(REFUSAL)
            return dict(service_uid=uid, lock_device=device, lock_inode=inode)
        if service == 'node-process' or service.startswith('hostname-'):
            path, info = self.lock(name, uid)
            lock = dict(process_lock=str(path), lock_device=info.st_dev, lock_inode=info.st_ino)
            if service == 'node-process':
                return dict(node=e.network_node, launch_binding=dict(node=e.network_node, tenant=e.launch_tenants[0],
                    tenant_epoch=self.organization_epochs[e.launch_tenants[0]]),
                    groups=[dict(role='dispatch', identity=str(uuid4()), service='node-dispatch')],
                    process_lock=dict(path=str(path), device=info.st_dev, inode=info.st_ino))
            # docs/editions.md: a launch service's class adds the profile fields of the other hostname groups.
            return lock
        return {}

    def create_member(self, name):
        from schema_authority.registry import CURRENT
        service, uid, namespace = self.compiled[name]
        roles = member_roles()
        owner, login, runtime = roles.owner, roles.login, roles.runtime
        migration_password = roles.login_password
        self.check()
        for statement in role_statements(roles, 'public' if service == 'control-plane' else namespace):
            self.creation._connection.execute(statement)
        with psycopg.connect(**self.params, autocommit=True) as target:
            for statement in schema_statements(self.creation.database, namespace, roles, public=service == 'control-plane'):
                target.execute(statement)
        common = dict(database=self.creation.database, user=runtime, password=roles.runtime_password, host=self.params['host'],
            port=int(self.params['port']), sslrootcert=self.params['sslrootcert'])
        if service == 'control-plane':
            env = dict(DJANGO_SETTINGS_MODULE='control_plane.settings', DEZK_DB_ENGINE='postgresql',
                DEZK_DB_NAME=common['database'], DEZK_DB_USER=login,
                DEZK_DB_PASSWORD=migration_password, DEZK_DB_HOST=common['host'], DEZK_DB_PORT=str(common['port']),
                PGOPTIONS='-crole=' + owner, PGSSLMODE='verify-full', PGSSLROOTCERT=common['sslrootcert'], PGREQUIREAUTH='scram-sha-256')
            self.command(['-m', 'django', 'migrate', '--noinput', '--verbosity', '0'], env)
            program = '''import django,json,sys;django.setup()
from tenancy.models import Organization,ControlPlaneDatabaseIdentity
from control_plane.database_grants import table_rules
result={}
names=json.loads(sys.argv[2]) if len(sys.argv)>2 else {}
for index,tenant in enumerate(json.loads(sys.argv[1])):
 org,_=Organization.objects.get_or_create(id=tenant,defaults=names.get(tenant) or {'name':'Synthetic bot handoff' if index==0 else 'Synthetic cross-tenant handoff','slug':'bot-handoff' if index==0 else 'bot-handoff-other'})
 result[tenant]=str(org.authority_epoch)
print(json.dumps({'epochs':result,'identity':str(ControlPlaneDatabaseIdentity.objects.get().identity),'rules':table_rules()}))
'''
            # The world of the start names the launch company, or keeps the synthetic one (demo_runtime.LocalWorld).
            named = self.experiment.world.launch_company(self.args)
            names = {self.experiment.launch_tenants[0]: named} if named is not None else {}
            facts = json.loads(self.command(['-c', program, json.dumps(self.experiment.launch_tenants), json.dumps(names)],
                                            env, capture=True))
            self.organization_epochs = facts['epochs']
            self.control_rules = facts['rules']
            document = dict(schema=1, **common, database_identity=facts['identity'])
            attempt = None
        else:
            spec = CURRENT[service]
            env = schema_environment(service, name, spec.version, common, roles)
            self.command(['-m', 'django', 'migrate', '--noinput', '--verbosity', '0'], env)
            document = leaf_document(self.state, service, spec.version, common, uid)
            document.update(self.extras(name, service, uid))
            attempt = _directory(self.state / 'attempts' / name.replace('/', '-'))
        path = self.profile_path(name, service)
        _file(path, document)
        self.documents[name] = document
        self.members[name] = PreparedMember(service, uid, namespace, path, attempt, env)
        if service != 'control-plane':
            self.command(['-m', 'schema_authority.bootstrap', '--runtime-profile', str(path), '--service-uid', str(uid),
                '--operator', self.creation.operator, '--attempt', str(attempt)], env)
        self.grant(name, runtime)

    def grant(self, name, runtime):
        member = self.members[name]
        with psycopg.connect(**self.params, autocommit=True) as target:
            # The normal launcher has not initialized Django yet. Its
            # already initialized CP operator child supplies canonical rules.
            rules, updates = ((self.control_rules, {}) if member.service == 'control-plane'
                              else generated_grants(member.namespace))
            for statement in grant_statements(member.namespace, runtime, rules, updates):
                target.execute(statement)
            if member.service == 'control-plane':
                writable = [table for table, rights in rules.items() if 'INSERT' in rights]
                for sequence, in target.execute("SELECT s.relname FROM pg_class s JOIN pg_depend d ON d.objid=s.oid AND d.classid='pg_class'::regclass AND d.refclassid='pg_class'::regclass JOIN pg_class t ON t.oid=d.refobjid JOIN pg_namespace n ON n.oid=t.relnamespace WHERE s.relkind='S' AND d.deptype IN ('a','i') AND n.nspname='public' AND t.relname=ANY(%s::name[])", (writable,)).fetchall():
                    target.execute(sql.SQL('GRANT USAGE,SELECT ON SEQUENCE public.{} TO {}').format(sql.Identifier(sequence), sql.Identifier(runtime)))
            # The functions of the generated contract (only the model audit has one, docs/editions.md).
            for function in () if member.service == 'control-plane' else generated_functions(member.namespace):
                target.execute(sql.SQL('GRANT EXECUTE ON FUNCTION {} TO {}').format(sql.SQL(function), sql.Identifier(runtime)))

    def binding(self, name):
        member = self.members[name]
        if name in ('model-ledger', 'host-model-gate'):
            from scripts.current_database_snapshot import read_runtime_profile
            from workspaces.alert_selection import profile_binding
            return profile_binding(read_runtime_profile(member.service, member.path, member.uid), member.uid)
        return leaf_binding(member.service, member.path, member.uid)

    def publish(self, name):
        from scripts.current_database_baseline import named_component_requirements
        member = self.members[name]
        document = self.documents[name]
        value = selection_value(member.service, member.path, self.binding(name), self.creation.operator)
        facts, marker, marker_facts = self.selection(name, member)
        value.update(facts)
        if name in ('model-ledger', 'reviewer-execution'):
            operator_path = self.state / 'profiles' / (name + '-operator.json')
            # Existing allocation operators take the same protected profile shape with the distinct owner login.
            operator = dict(document, user=member.operator_environment['SCHEMA_DATABASE_USER'], password=member.operator_environment['SCHEMA_DATABASE_PASSWORD'])
            _file(operator_path, operator)
            value['operator_profile'] = str(operator_path)
        if name == 'model-ledger':
            value.pop('profile_sha256')
            value['allocation_root'] = str(_directory(self.state / 'model-allocations'))
        if name.startswith('hostname-component/'):
            return value
        requirements = named_component_requirements(self.args)
        pin = Path(requirements[name].path)
        publish_selection(pin, marker, value, **marker_facts)
        return value

    def selection(self, name, member):
        """``(facts, marker, marker facts)``: the facts that the member adds to its pin record, the path of its
        required marker, and the facts of that marker."""
        value, facts = {}, {}
        marker = self.state / (member.service + '.postgresql-required.json')
        if name in ('browser-execution', 'content-service'): value['service_uid'] = member.uid
        return value, marker, facts

    def direct(self, name):
        from scripts.current_database_baseline import named_component_requirements
        member = self.members[name]
        value = dict(schema=1, service=member.service, runtime_profile=str(member.path),
            profile_sha256=hashlib.sha256(member.path.read_bytes()).hexdigest(), operator=self.creation.operator)
        if member.service == 'connector-call-log':
            value.update(provider=name.removeprefix('connector-'), binding=self.binding(name))
        if name == 'control-plane':
            marker = dict(schema=1, backend='postgresql', database=self.creation.database,
                database_identity=self.documents[name]['database_identity'])
            publish_record(self.state / 'pins/control-plane-database.json', marker)
            value['source_sha256'] = digest(marker)
        publish_record(Path(named_component_requirements(self.args)[name].path), value)

    def preflight(self, name):
        """Use the actual normal launcher; no fake runtime factory or authority."""
        from contextlib import ExitStack
        with ExitStack() as closed:
            context = self.launch_check(name, closed)
            if context is not None:
                closed.enter_context(context)

    def launch_check(self, name, closed):
        """The launch context of the member, which the caller enters and leaves, or None after a complete check.
        ``closed`` takes what the check must close. A member that this class does not know refuses."""
        e, state = self.experiment, self.state
        if name == 'control-plane':
            # Normal admission needs its own verified launch record as
            # well as the baseline member record. Keep Django in the child.
            program = ('import sys; from control_plane.database_launch import select_control_plane_launch; '
                'select_control_plane_launch(sys.argv[1], sys.argv[2], operator=sys.argv[3])')
            self.command(['-c', program, str(state), str(self.members[name].path), self.creation.operator],
                {'DJANGO_SETTINGS_MODULE': 'control_plane.settings'})
            return
        if name == 'browser-execution':
            from scripts.current_leaf_database_launcher import configured_browser_launcher
            context = configured_browser_launcher(state, service_uid=self.members[name].uid, required=True).exec_configuration()
        elif name == 'model-ledger':
            from scripts.model_ledger_launcher import configured_model_ledger_launcher
            if configured_model_ledger_launcher(state, runtime=SOURCE, python=sys.executable, service_uid=self.members[name].uid, service_gid=model_gate_identity()[1],
                    supplementary_groups=(model_gate_identity()[1], e.custody_uid)) is None:
                raise ProviderDenied(REFUSAL)
            return
        elif name == 'host-model-gate':
            from scripts.host_model_gate_launcher import configured_host_gate_launcher
            context = configured_host_gate_launcher(state, service_uid=self.members[name].uid,
                service_gid=model_gate_identity()[1], supplementary_groups=(model_gate_identity()[1], e.custody_uid)).turn()
        elif name == 'reviewer-execution':
            from scripts.reviewer_database_launcher import configured_reviewer_database_launcher
            context = configured_reviewer_database_launcher(state, runtime=SOURCE, python=sys.executable).process()
        elif name == 'node-process':
            from scripts.node_process_launcher import configured_node_process_launcher
            context = configured_node_process_launcher(state, service_uid=0).turn()
        elif name == 'content-service':
            from scripts.content_database_launcher import configured_content_launcher
            context = configured_content_launcher(state, service_uid=e.consumer_uids[0]).exec_configuration()
        elif self.members[name].service == 'connector-call-log':
            from workspaces.connector_call_database import ConnectorCallConnectionFactory
            member = self.members[name]
            fd = os.open(member.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            closed.callback(os.close, fd)
            factory = ConnectorCallConnectionFactory(fd, expected_uid=member.uid, member=name)
            closed.callback(factory.close)
            records = factory.open_backend(); closed.callback(records.close)
            with records.transaction(readonly=True): pass
            return
        elif name == 'controller-admission':
            from workspaces.controller_selection import select_controller_source
            source = select_controller_source(state / 'provider/admission.db', self.members[name].path)
            if source is None: raise ProviderDenied(REFUSAL)
            source.close(); return
        elif name == 'network-observation':
            from workspaces.network_observation_launch import check_observation_launch
            check_observation_launch(state, self.members[name].path); return
        elif name == 'alert-notifier':
            from workspaces.alert_selection import check_alert_launch
            check_alert_launch(state, self.members[name].path); return
        elif name.startswith('hostname-component/'):
            return  # The complete parent is checked below, never one partial profile.
        else:
            raise ProviderDenied(REFUSAL)
        return context

    def prepare(self):
        from scripts.desktop_runtime import launch_record, launch_records, prepare_runtime
        # Note: the record composer is resolved before any effect of the preparation.
        records = launch_records()
        from workspaces.current_leaf_selection import select_fresh_leaf_source
        from workspaces.alert_selection import select_fresh_alert_source
        from workspaces.connector_database_delivery import ConnectorDatabaseInput
        e = self.experiment
        # Actual canonical CP organization precedes the bound node-profile bootstrap.
        order = ['control-plane', *sorted(set(self.compiled) - {'control-plane'})]
        for name in order:
            self.check(); self.create_member(name)
        if set(self.members) != set(self.compiled): raise ProviderDenied(REFUSAL)
        self.direct('control-plane')
        self.preflight('control-plane')
        self.args.control_plane_database_profile = self.members['control-plane'].path
        # docs/editions.md: the class of a launch service names its further leaves, starts its audit, records the
        # preparation there and enrolls its key stores. This class records no audit.
        self.args.current_leaf_databases = self.leaf_input('browser-execution' in self.members)
        self.start_audit()
        prepare_runtime(e, source_venv=dezk_env.get('DEZK_RUNTIME_VENV'),
                        content_venv=dezk_env.get('DEZK_CONTENT_VENV'))
        e.current_database_runtime = e.root / 'runtime'
        audit = self.publication()
        self.enroll()
        # Owner decisions Q43 and SR-K: the operator record is the record sink's; this preparation gives its outcome
        # fields (the digest of its request as ``preparation``), whose request orders the reserve and the finish.
        record = launch_record('database-preparation', dict(
            operator=self.creation.operator, request=str(uuid4()), preparation=digest(self.request)), records)
        if audit.events(record) or audit.reserve(record) != record['request']:
            raise ProviderDenied(REFUSAL)
        try:
            providers = {}
            for name, member in self.members.items():
                self.check()
                if name in self.early_members: continue
                if name in self.source_folders:
                    self.creation.register_profile(name, member.path, service_uid=member.uid)
                    source_parent = self.state / self.source_folders[name]
                    if not source_parent.exists(): _directory(source_parent, member.uid)
                    attempt = _directory(self.state / 'attempts' / str(uuid4()))
                    with psycopg.connect(**self.params, autocommit=True) as operator:
                        if name == 'alert-notifier':
                            select_fresh_alert_source(self.state, member.path, operator, attempt, service_uid=member.uid,
                                operator_identity=self.creation.operator, exclusion=self.creation, audit=audit, bootstrap_attempt=member.bootstrap)
                        else:
                            select_fresh_leaf_source(self.state, member.path, operator, attempt, service=member.service,
                                creation=self.creation, audit=audit, bootstrap_attempt=member.bootstrap,
                                records=records)
                    if name != 'alert-notifier': self.direct(name)
                elif name == 'controller-admission' or name in self.direct_members:
                    self.direct(name)
                elif member.service == 'connector-call-log':
                    self.direct(name)
                    providers[name.removeprefix('connector-')] = dict(profile=str(member.path),
                        profile_sha256=hashlib.sha256(member.path.read_bytes()).hexdigest(), binding=self.binding(name))
                else:
                    self.publish(name)
                self.preflight(name)
            if 'hostname-component/state' in self.members:
                from scripts.hostname_state_launcher import configured_hostname_launcher
                from workspaces.hostname_state import hostname_groups
                profiles = {group: {key: value for key, value in self.publish('hostname-component/' + group).items()
                    if key in ('runtime_profile', 'profile_sha256', 'binding')}
                    for group in hostname_groups(own_edition())}
                root = self.state / 'hostname-egress'
                selection = dict(schema=1, service='hostname-state-component', world_root=str(root), profiles=profiles, operator=self.creation.operator)
                publish_record(root / 'hostname-state.postgresql-required.json', dict(schema=1, service='hostname-state-component', selection_sha256=digest(selection)))
                path = self.state / 'pins/hostname-state-component.json'; publish_record(path, selection)
                with configured_hostname_launcher(path, world_root=root).serving(): pass
            self.args.connector_databases = ConnectorDatabaseInput(str(self.state / 'connector'), providers)
            self.args.require_current_connector_databases = True
            self.args.controller_database_profile = self.members['controller-admission'].path
            from scripts.runtime_storage import member_arguments
            for member, argument in member_arguments().items():
                if member in self.members:
                    setattr(self.args, argument, self.members[member].path)
            self.member_arguments()
            if 'alert-notifier' in self.members: self.args.alert_database_profile = self.members['alert-notifier'].path
            if 'network-observation' in self.members: self.args.observation_database_profile = self.members['network-observation'].path
            self.check()
            audit.outcome(record, record['request'], 'succeeded')
            if audit.events(record) != ('reserved', 'succeeded'): raise ProviderDenied(REFUSAL)
            publish_record(self.attempt / 'outcome.json', dict(schema=1, state='complete', request_sha256=digest(self.request)))
        except BaseException as primary:
            try: audit.outcome(record, record['request'], 'unknown')
            except BaseException as uncertainty: primary.add_note('Preparation audit uncertainty: ' + type(uncertainty).__name__)
            raise


def prepare_current_database(experiment):
    """Only the genuine normal creation branch can enter privileged preparation."""
    members = service_members()
    (_Preparation if members is None else members)(experiment).prepare()
