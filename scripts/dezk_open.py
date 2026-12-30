#!/usr/bin/env python3
"""Dezk Community Edition on one Linux KVM host: install a world, then start it again (docs/editions.md).

``install`` creates a fresh world on an operator-selected PostgreSQL with ``DEZK_EDITION=open``: no audit,
custody, key service or backup member or service. Its one company has the first administrator that
``--admin-email`` names, with a one-time set-up link; ``--synthetic-member`` makes a check world
with the synthetic member in place of the administrator. ``start`` starts that world again from its state root:
it selects the open database members from the state root's own profiles, so no install admission, manifest
or custody is involved. ``release-skills`` holds the platform skill seeds of the release; the installer
and the upgrade run it. ``expire`` deletes the records that are older than their retention period, once; the
install's daily timer runs it, and it also erases the records of the deleted members
(``workspaces.open_expiry``). Each command runs as root.

This is the open edition's first launcher path. It is not the commercial install (ADR 0234) and makes no
audit, encryption-at-rest or production claim; the per-user microVM stays the operating-system boundary.
"""
import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # The reader dezk_env, source first
from control_plane import dezk_env  # noqa: E402
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

REPOSITORY = Path(__file__).resolve().parents[1]
STATE_PARENT = Path('/var/lib/agent-platform/state')
# The staff account that records the install's first-administrator invitations (no membership).
OPERATOR_ACCOUNT = 'community-install'
# The open database members whose profiles a start selects (docs/editions.md decision 2c). The member of the attachment states
# is commercial (docs/editions.md amendment of 2026-11-24, item 4): a start does not select the profile that an earlier
# release prepared, and the upgrade leaves that schema in place, unread.
DIRECT_PROFILES = {
    'control_plane_database_profile': 'control-plane',
    'controller_database_profile': 'controller-admission',
    'alert_database_profile': 'alert-notifier',
    'observation_database_profile': 'network-observation',
}


# The Admin assistant is open (docs/editions.md decision 1), and every install runs it as an agent
# (ADR 0209 amendment of 2026-11-21).
ADMIN_FEATURES = ('--admin-assistant', '--assistant-bots')
# A start that the host configuration refuses exits with this status (EX_CONFIG), which the unit does not restart.
NO_RESTART_STATUS = 78
# The line that a ready world prints.
READY_MARKERS = ('Dezk is ready',)


def world_options(args):
    options = ['--root', str(args.root), '--state-root', str(args.state_root), '--port', str(args.port),
               '--hostname-egress-mode', args.egress_mode, '--duration', str(args.duration), *ADMIN_FEATURES]
    if args.public_origin:
        options += ['--public-origin', args.public_origin]
    # A community install keeps the guest images beside its release, not in the checkout.
    for flag, value in (('--artifacts', args.artifacts), ('--desktop-artifacts', args.desktop_artifacts),
                        ('--host-memory-reserve-gib', args.host_memory_reserve_gib)):
        if value is not None:
            options += [flag, str(value)]
    for resolver in args.resolver:
        options += ['--hostname-egress-resolver', resolver]
    return options


def install(args):
    """Create the world and register the loopback model, through the fresh current-database bootstrap."""
    if args.state_root.exists() or args.root.exists():
        raise SystemExit('Give a new state root and a new run root.')
    command = [str(REPOSITORY / '.venv/bin/python'), 'scripts/chat_demo.py', 'bootstrap-current',
               '--launch', 'qualify-start', '--operator-profile', str(args.operator_profile),
               '--database', args.database, '--operator', args.operator, '--',
               *world_options(args), *model_options(args), *administrator_options(args)]
    env = {**os.environ, 'DEZK_EDITION': 'open'}
    if not args.stop_when_ready:
        return subprocess.call(command, cwd=REPOSITORY, env=env)
    # An installer prepares the world once, then stops it, so that its service unit starts it.
    world = subprocess.Popen(command, cwd=REPOSITORY, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, errors='replace')
    ready = False
    for line in world.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
        if not ready and any(marker in line for marker in READY_MARKERS):
            ready = True
            (args.root / 'stop-interactive').touch()
    code = world.wait()
    return code if ready else (code or 1)


def administrator_options(args):
    """The first company administrator and the company name; a check world keeps the synthetic member."""
    if args.synthetic_member:
        return []
    return ['--administrator', args.admin_email, '--company-name', args.company_name,
            '--operator-account', OPERATOR_ACCOUNT]


def model_options(args):
    """The member's model endpoint, registered during the install; the edition ships none."""
    if args.loopback_model:
        return ['--fixture-model-loopback-ollama']
    if args.model_base_url is None:
        return []
    return ['--fixture-model-kind', args.model_kind, '--fixture-model-base-url', args.model_base_url,
            '--fixture-model', args.model, *(['--fixture-model-key-env', args.model_key_env] if args.model_key_env else [])]


def installed_connector_databases(state_root):
    """Read the connector selection of an installed Community world before starting or upgrading it.

    Each installed start serves MCP and web search. Its launch pin and its independently kept service marker
    must agree with the protected profile and connection budget. These checks open no database connection.
    """
    from workspaces.boot_identity import same_binding
    from workspaces.connector_call_database import (ConnectorCallConnectionFactory, connector_member,
                                                  require_distinct_connector_profiles)
    from workspaces.connector_database_delivery import ConnectorDatabaseInput
    from workspaces.errors import ProviderDenied
    from workspaces.network_observation_selection import canonical
    from workspaces.runtime_postgresql_primitives import _private
    from workspaces.runtime_postgresql_profile import protect_service_profile, read_root_record, service_profile_binding
    from workspaces.web_search_cap_selection import FIELDS
    from scripts.connector_database_launcher import SELECTION_MARKERS, ConnectorProfileDelivery
    pins, owner = state_root / 'pins', state_root / 'connector'
    try:
        expected = {f'connector-{provider}-launch.json' for provider in SELECTION_MARKERS}
        if {path.name for path in pins.glob('connector-*-launch.json')} != expected:
            raise ValueError
        entries = {}
        for provider in SELECTION_MARKERS:
            pin = read_root_record(pins / f'connector-{provider}-launch.json')
            if (type(pin) is not dict or set(pin) != {'schema', 'service', 'provider', 'runtime_profile',
                    'profile_sha256', 'binding', 'operator'} or type(pin['schema']) is not int
                    or pin['schema'] != 1 or pin['provider'] != provider or pin['service'] != 'connector-call-log'
                    or type(pin['operator']) is not str or not pin['operator'].strip()):
                raise ValueError
            entries[provider] = dict(profile=pin['runtime_profile'], profile_sha256=pin['profile_sha256'],
                                     binding=pin['binding'])
        selected = ConnectorDatabaseInput(str(owner), entries)
        delivery = ConnectorProfileDelivery(selected, owner=owner)
        profiles = []
        service_uid = None
        for provider, entry in delivery.profiles.items():
            marker_fd = os.open(owner / SELECTION_MARKERS[provider],
                                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            try:
                _private(os.fstat(marker_fd))
                marker_bytes = os.pread(marker_fd, 16385, 0)
                marker = json.loads(marker_bytes)
            finally:
                os.close(marker_fd)
            uid = marker['service_uid']
            if type(uid) is not int or not 0 < uid < 2**32-1 or service_uid is not None and uid != service_uid:
                raise ValueError
            service_uid = uid
            member = connector_member(provider)
            fd = os.open(entry['profile'], os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
            try:
                protect_service_profile(dict(profile_fd=fd, profile_sha256=entry['profile_sha256']))
                factory = ConnectorCallConnectionFactory(fd, expected_uid=uid, member=member)
                try:
                    binding = service_profile_binding(factory)
                    identity = entry['binding']['budget_identity']
                    if (type(identity) is not list or any(type(pair) is not list or len(pair) != 2
                            or any(type(value) is not int or value < 0 for value in pair) for pair in identity)
                            or not same_binding(binding, entry['binding'])):
                        raise ValueError
                    profiles.append((member, factory.profile))
                finally:
                    factory.close()
            finally:
                os.close(fd)
            if provider == 'mcp':
                service = dict(service='connector-bookkeeping', provider=provider, paths=dict(
                    quota=str(owner / 'quota-mcp.db'), call_log=str(owner / 'connector-calls-mcp.db'),
                    operations=str(owner / 'mcp-write-approvals/mcp-writes.db')))
            else:
                service = dict(service='web-search', quota=str(owner / 'web-search-cap.db'),
                               call_log=str(owner / 'connector-calls-web-search.db'))
            expected_marker = dict(schema=1, service_uid=uid, profile_sha256=entry['profile_sha256'],
                                   binding={key: binding[key] for key in FIELDS}, **service)
            if canonical(expected_marker) != marker_bytes:
                raise ValueError
        require_distinct_connector_profiles(profiles)
        return selected
    except (OSError, ValueError, TypeError, KeyError, AttributeError, ProviderDenied):
        raise ProviderDenied('The installed connector database selection differs from its pin or service marker.') from None


def open_start_arguments(args, state_root):
    """Select the open members of an installed open world from its own profiles."""
    from workspaces.leaf_database_delivery import CurrentLeafDatabaseInput
    profiles = state_root / 'profiles'
    args.control_plane_db = 'pilot-postgresql'
    for field, member in DIRECT_PROFILES.items():
        path = profiles / f'{member}.json'
        if field in ('control_plane_database_profile', 'controller_database_profile') and not path.exists():
            raise SystemExit(f'The state root has no {member} profile; is it an open-edition install?')
        setattr(args, field, path if path.exists() else None)
    # The open edition requires only its own leaf: the browser execution database, where it has one.
    args.current_leaf_databases = CurrentLeafDatabaseInput(str(state_root),
                                                           browser=(profiles / 'browser-execution.json').exists())
    # The connectors' call-log databases, from each provider's launch pin (as an install reopens them).
    args.connector_databases = installed_connector_databases(state_root)
    args.require_current_connector_databases = True
    if getattr(args, 'composition', None) is not None:
        from dataclasses import replace
        from runtime_storage import STORAGE_FIELDS, StorageSelection  # The module that runtime_composition checks against.
        storage = StorageSelection(**{name: getattr(args, name) for name in STORAGE_FIELDS})
        args.composition = replace(args.composition, storage=storage)
    return args


def start(args):
    os.environ['DEZK_EDITION'] = 'open'
    os.chdir(REPOSITORY)
    sys.path[:0] = [str(REPOSITORY), str(REPOSITORY / 'scripts')]
    import demo_runtime
    # The open edition runs each computer on this host, so a hosts file of other hosts refuses the start before
    # the world starts. The unit does not restart after this status (RestartPreventExitStatus).
    from workspaces.computer_host import hosts_part
    if hosts_part() is None and demo_runtime.OTHER_HOSTS_FILE.exists():
        print(demo_runtime.other_hosts_refused(), file=sys.stderr)
        return NO_RESTART_STATUS
    # A reissued set-up link names the install's own operator account.
    launch = demo_runtime.parse_args([*world_options(args), '--operator-account', OPERATOR_ACCOUNT], demo_mode='start')
    open_start_arguments(launch, args.state_root)
    # The unit's stop sends SIGTERM; as in the commercial launchers, it interrupts the world so that
    # its clean-up stops each computer through the provider (a guest flush, then the fence) before exit.
    from agent_platform_runtime import runtime_signals
    with runtime_signals():
        try:
            return demo_runtime.launch_prepared(launch)
        except KeyboardInterrupt:
            # The stop signal ends the start after its clean-up. The interrupt still ends the process, so the
            # exit status and the stop order do not change, but the log gets one line and no traceback.
            sys.excepthook = stopped
            raise


def stopped(kind, value, traceback):
    """Write one line for the interrupt of a stop; give any other exception its traceback."""
    if issubclass(kind, KeyboardInterrupt):
        print('The world stopped on the stop signal.', file=sys.stderr, flush=True)
    else:
        sys.__excepthook__(kind, value, traceback)


def release_skills(args):
    """Hold the platform skill seeds of this release, as the commercial install does at its bootstrap and at
    each upgrade (ADR 0247 amendment of 2026-11-10, ``refresh_platform_seeds --release-skills``). It publishes each
    seed whose digest the release's seed scan passed, with the install operator account, which it makes when a check
    world has none. It runs the release's own command against the world's control-plane database, as ``dezk-manage``
    does. It deletes and retires nothing. These are application guards run by the root operator."""
    profile = args.state_root / 'profiles/control-plane.json'
    if not profile.is_file():
        raise SystemExit(f'The state root has no control-plane profile: {profile}')
    os.chdir(REPOSITORY)
    sys.path[:0] = [str(REPOSITORY), str(REPOSITORY / 'scripts')]
    # Audit 18 (N18-SL-4): the tree decides the edition, not DEZK_EDITION. A tree with extensions
    # refuses before Django starts, so it never makes the open operator account in its own database.
    from workspaces.edition import EditionRefused, open_only
    try:
        open_only('The open seed release runs only in the open edition.')
    except EditionRefused as exc:
        raise SystemExit(str(exc)) from None
    os.environ.update({'DEZK_EDITION': 'open', 'DEZK_DB_CLIENT': 'operator',
                       'DEZK_DB_PROFILE': str(profile), 'DJANGO_SETTINGS_MODULE': 'control_plane.settings'})
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    import open_first_admin
    open_first_admin.operator_account(get_user_model(), OPERATOR_ACCOUNT)
    call_command('refresh_platform_seeds', '--release-skills', operator=OPERATOR_ACCOUNT, reason=args.reason)
    return 0


class _AsService:
    """A content store whose calls run as the content service user, as the service itself makes them."""

    def __init__(self, store, uid):
        self.store, self.uid = store, uid

    def __getattr__(self, name):
        from host_support import service_uid
        method = getattr(self.store, name)

        def call(*args, **kwargs):
            with service_uid(self.uid):
                return method(*args, **kwargs)
        return call


def expire(args):
    """Owner decision of 2026-11-28: the daily expiry run of the open edition (``workspaces.open_expiry``).

    The timer of the Community install starts it while the world runs. A lock file keeps a second run out.
    It reads the periods and the deleted members whose computer is gone from the control-plane database, then expires
    the records of each company and erases those members' records in the content database as the content service
    user, and removes the expired spool files as root. It reads no hold: the start refuses a database with a placed
    hold (owner decision Q14, 2026-11-29). Last it marks the
    erased members in the control-plane database. It prints one line for each company and writes no audit record. It refuses an edition that registers keep rules, because it reads none.
    These are application guards run by the root operator."""
    import fcntl
    import time
    profile = args.state_root / 'profiles/control-plane.json'
    if not profile.is_file():
        raise SystemExit(f'The state root has no control-plane profile: {profile}')
    os.chdir(REPOSITORY)
    sys.path[:0] = [str(REPOSITORY), str(REPOSITORY / 'scripts')]
    # The tree decides the edition, not DEZK_EDITION: a tree that registers keep rules refuses.
    from workspaces.extensions import provider
    if provider('retention') is not None:
        raise SystemExit('The open expiry run reads no keep rule, so it does not run in this edition.')
    os.environ.update({'DEZK_EDITION': 'open', 'DEZK_DB_CLIENT': 'operator',
                       'DEZK_DB_PROFILE': str(profile), 'DJANGO_SETTINGS_MODULE': 'control_plane.settings'})
    operator = args.state_root / 'operator'
    operator.mkdir(mode=0o700, exist_ok=True)
    lock = os.open(operator / 'open-expiry.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print('Open expiry: another run holds the lock; this run stops.', flush=True)
            return 75
        import django
        django.setup()
        from django.db import connections
        from workspaces import open_expiry
        now = time.time()
        periods = open_expiry.company_periods()
        members = open_expiry.deleted_members([company for company, _days in periods])
        connections.close_all()
        # The content stores open as the content service user, which needs a process with one thread.
        from control_plane import query_volume
        query_volume.stop()
        failed, erased = _expire_content(args.state_root, periods, now, members)
        if any(erased.values()):
            print(f'Open expiry: members marked erased={open_expiry.mark_erased(erased)}', flush=True)
        connections.close_all()
        return 1 if failed else 0
    finally:
        os.close(lock)


def _expire_content(state_root, periods, now, members):
    """Open the content stores as the content service user and expire each company.
    Return (failed companies, {company: [erased member]})."""
    from contextlib import ExitStack
    from content_database_launcher import configured_content_launcher, refuse_historical_content
    from host_support import service_uid
    from workspaces import open_expiry
    from workspaces.content_database import (open_content_bots, open_content_conversations, open_content_rooms,
                                             open_content_schedules, open_content_skills)
    from workspaces.errors import ProviderDenied
    from workspaces.private_store import private_owner
    uid = private_owner(state_root / 'content', directory=True)
    launcher = configured_content_launcher(state_root, service_uid=uid)
    refuse_historical_content(state_root / 'content')
    spool = state_root / 'attachments'
    failed, erased = 0, {}
    with launcher.exec_configuration() as configuration, ExitStack() as stores:
        with service_uid(uid):
            schedules = open_content_schedules(configuration, expected_uid=uid)
            stores.callback(_AsService(schedules, uid).close)
            bots = open_content_bots(configuration, expected_uid=uid)
            stores.callback(_AsService(bots, uid).close)
            skills = open_content_skills(configuration, expected_uid=uid)
            stores.callback(_AsService(skills, uid).close)
            rooms = open_content_rooms(configuration, expected_uid=uid)
            stores.callback(_AsService(rooms, uid).close)
        schedules, bots = _AsService(schedules, uid), _AsService(bots, uid)
        skills, rooms = _AsService(skills, uid), _AsService(rooms, uid)
        try:
            bots.assistant_purge(now=now)
        except (ProviderDenied, OSError) as exc:
            failed += 1
            print(f'Open expiry assistant purge stopped: reason={type(exc).__name__}', flush=True)
        for tenant, days in periods:
            try:
                with service_uid(uid):
                    store = open_content_conversations(configuration, tenant, expected_uid=uid,
                                                       authorize=lambda *args: False, resolve_key=lambda *args: None)
            except FileNotFoundError:
                continue  # A company with no conversation namespace has nothing to expire.
            except ProviderDenied as exc:
                failed += 1
                print(f'Open expiry stopped: tenant={tenant} reason={type(exc).__name__}', flush=True)
                continue
            conversations = _AsService(store, uid)
            erasing = members.get(tenant, ())
            try:
                counts = open_expiry.expire_company(conversations, schedules, bots, tenant=tenant, days=days,
                                                    now=now, spool_root=spool if spool.is_dir() else None,
                                                    members=erasing, skills=skills, rooms=rooms)
                erased[tenant] = counts['erased']
                print(open_expiry.summary(tenant, days, counts), flush=True)
            except (ProviderDenied, OSError) as exc:
                failed += 1
                print(f'Open expiry stopped: tenant={tenant} reason={type(exc).__name__}', flush=True)
            finally:
                conversations.close()
    return failed, erased


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('install', 'start'):
        each = sub.add_parser(name)
        each.add_argument('--state-root', type=Path, required=True)
        each.add_argument('--root', type=Path, required=True, help='A new run root for this start.')
        each.add_argument('--port', type=int, default=18443)
        each.add_argument('--public-origin', default='', help='The browser HTTPS address of the loopback edge.')
        each.add_argument('--egress-mode', default='allow-all',
                          choices=('none', 'allow-all', 'defaults-plus-team', 'team-only'))
        each.add_argument('--resolver', action='append', default=['1.1.1.1'])
        each.add_argument('--duration', type=int, default=28800)
        each.add_argument('--artifacts', type=Path, help='The pinned diagnostic guest image directory.')
        each.add_argument('--desktop-artifacts', type=Path, help='The pinned desktop guest image directory.')
        each.add_argument('--host-memory-reserve-gib', type=int,
                          help='Host memory in GiB that guests never take; the default of a start is 29 GiB.')
    sub.choices['install'].add_argument('--operator-profile', type=Path, required=True)
    sub.choices['install'].add_argument('--database', required=True)
    sub.choices['install'].add_argument('--operator', default='operator:dezk-open')
    sub.choices['install'].add_argument('--loopback-model', action='store_true',
                                        help='Register the loopback Ollama model during the install.')
    sub.choices['install'].add_argument('--stop-when-ready', action='store_true',
                                        help='Stop the world once it is ready, for a service unit to start it.')
    sub.choices['install'].add_argument('--model-kind', default='ollama', choices=('ollama', 'llama-server', 'openai', 'anthropic'))
    sub.choices['install'].add_argument('--model-base-url', help='Register this model endpoint during the install.')
    sub.choices['install'].add_argument('--model', help='The model id at --model-base-url.')
    sub.choices['install'].add_argument('--model-key-env', help='The environment variable that holds the endpoint key.')
    first = sub.choices['install'].add_mutually_exclusive_group(required=True)
    first.add_argument('--admin-email', help='The first company administrator; the install prints their set-up link.')
    first.add_argument('--synthetic-member', action='store_true',
                       help='A check world: the synthetic member with a generated password, and no administrator.')
    sub.choices['install'].add_argument('--company-name', default='My company', help='The name of the company.')
    skills = sub.add_parser('release-skills', help='Hold the platform skill seeds of this release.')
    skills.add_argument('--state-root', type=Path, required=True)
    skills.add_argument('--reason', required=True)
    expiry = sub.add_parser('expire', help='Delete the records that are older than their retention period and the records '
                                           'of the deleted members, once.')
    expiry.add_argument('--state-root', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'install' and (args.model_base_url is None) != (args.model is None):
        parser.error('Give --model-base-url and --model together.')
    if os.geteuid() != 0:
        parser.error('Run as root.')
    if not args.state_root.is_absolute() or not args.state_root.is_relative_to(STATE_PARENT):
        parser.error(f'The state root must be under {STATE_PARENT}.')
    if args.command == 'release-skills':
        return release_skills(args)
    if args.command == 'expire':
        return expire(args)
    return install(args) if args.command == 'install' else start(args)


if __name__ == '__main__':
    dezk_env.migrate()
    sys.exit(main())
