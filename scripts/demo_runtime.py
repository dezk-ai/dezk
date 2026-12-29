#!/usr/bin/env python3
"""Shared local world composition and lifecycle for a start and its qualification.

Start performs readiness checks; qualification probes load only when requested.
This remains a prototype launcher, not a production deployment service.
"""
import argparse
import hashlib
import functools
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
import json
import os
import signal
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from uuid import UUID, uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from host_support import private_file, replace_private_file, wait_for, service_log
from workspaces.signing import generate_private_key, private_key_from_raw
from control_plane import dezk_env
from workspaces.service_identities import fixture_root_lock
# ADR 0211: the dev world's selection is one closed composition.
from runtime_composition import (CompositionRefused, DEFAULT_SKILL_RUNTIME_PROFILE, FULL_PROFILE_EGRESS, FULL_PROFILE_FEATURES,
                                 HOSTNAME_EGRESS_MODES, composed, selects as launch_selects,
                                 SKILL_RUNTIME_PROFILE, dev_composition, dev_selected)
from runtime_storage import (check_launch_classes, check_storage, fixture_class, further_consumers, launch_watch,
                             requested_storage, storage_fields,
                             storage_modes)
from desktop_runtime import prepare_runtime, GatewayBackend, launch_record, launch_records
from workspaces.service_rpc import require_endpoint_ready, rpc, socket_file
from workspaces.local_keys import LocalKeys
from workspaces.desktop_provider import RESOURCE_PROFILES, DesktopBackend
from workspaces.firecracker import Owner, ProviderDenied, durable_json
from workspaces.edition import launch_edition_of
from workspaces.hostname_resolver_endpoint import parse_resolver_endpoint


# Each entry supplies the effective runtime mode and its accepted probe groups. A launch service can register
# further modes of its own (:func:`service_modes`), and fixture modes (:func:`fixture_modes`).
LAUNCHER_MODES = {
    'start': ('start', ()),
    'qualify-start': ('start', ('start',)),
}


def fixture_steps():
    """docs/editions.md (audit 18, N18-SL-1): the fixture steps class of a launch service (part ``fixture_steps``), or
    None in an open tree, which has no fixture. A tree with extensions that gives no such part refuses
    (``EditionRefused``). The class goes in front of :class:`HostSteps` (:func:`start_steps`); it names its launcher
    modes (``MODES``, entries as in :data:`LAUNCHER_MODES`), its storage modes (``STORAGE_MODES``) and the check of
    its modes after the parse (``parsed(parser, args, demo_mode)``). A part that gives no such class, None too, refuses
    as well (``runtime_storage.fixture_class``)."""
    return fixture_class()


def fixture_modes():
    """The launcher modes of the fixture steps (:func:`fixture_steps`); none in an open tree."""
    fixtures = fixture_steps()
    if fixtures is None:
        return {}
    from workspaces.edition import EditionRefused
    modes = dict(fixtures.MODES)
    if modes.keys() & (LAUNCHER_MODES.keys() | service_modes().keys()):
        raise EditionRefused('The fixture_steps launch part gives a mode that already exists.')
    for name, selection in modes.items():
        if (name is not None and not isinstance(name, str)
                or not isinstance(selection, tuple) or len(selection) != 2
                or selection[0] is not None and not isinstance(selection[0], str)
                or not isinstance(selection[1], tuple)
                or any(not isinstance(group, str) or group not in PROBE_GROUPS for group in selection[1])):
            raise EditionRefused('The fixture_steps launch part gives a malformed mode.')
    return modes


@functools.cache
def _with_fixtures(fixtures):
    return type('HostSteps', (fixtures, HostSteps), {'__module__': __name__})


def service_modes():
    """docs/editions.md: the launcher modes that the launch services register (part ``launcher_modes``), as
    ``{name: mode}``; the open edition has none. A mode is its own effective mode. It gives its probe groups
    (``probe_groups``), whether it composes the features of a start (``starts``), the parser defaults of the mode
    (``defaults()``) and its own launch, which runs after the edition check (``launch(parser, args, given_options=...,
    options_launch=...)``; a refusal stops the parse). An unknown edition refuses (``EditionRefused``)."""
    from collections.abc import Mapping
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_part
    part = launch_part('launcher_modes')
    if part is None:
        return {}
    modes = part()
    if not isinstance(modes, Mapping):
        raise EditionRefused('The launcher_modes launch part is malformed.')
    return modes


def starts(demo_mode):
    """True when the effective mode ``demo_mode`` composes the features of a start: the full profile, web search and
    the verified Skills Hub."""
    return demo_mode == 'start' or bool(getattr(service_modes().get(demo_mode), 'starts', False))


# docs/editions.md: the hosts file of an install that runs computers on other hosts, a stored
# name. The open edition runs every computer on its one host, so this file refuses its start.
OTHER_HOSTS_FILE = Path('/etc/agent-platform/capacity-hosts.json')


def other_hosts_refused():
    """The refusal of a start on a host whose hosts file names other hosts. It names the file to remove."""
    from workspaces.extensions import NOT_OFFERED, NotOffered
    return NotOffered(f'{NOT_OFFERED} Remove {OTHER_HOSTS_FILE} to start the computers on this host only.')


# The computers of a world stop in parallel within this deadline, well inside the units'
# TimeoutStopSec=300. One provider stop is bounded by its guest flush (the relay's 15 s deadline,
# three connect attempts) and its 5 s fence; the deadline ends a wait for a held workspace lock.
WORKSPACE_STOP_SECONDS = 90


def stop_workspaces(store, owners, errors, *, deadline=WORKSPACE_STOP_SECONDS):
    """Stop each running computer through the provider, all at once, within one deadline.

    A provider stop asks the guest to flush its disks (the browser relay's sync) and then fences it, so
    an agent's recent writes survive a service stop. A computer that is still stopping at the deadline
    keeps its own cgroup: the next start's recovery stop fences it, or a host stop's final kill ends it.
    An application guard on data loss; the cgroup fence stays the operating-system control."""
    def stop(owner):
        try:
            state = store.inspect(owner)
            if state['state'] in ('starting', 'running', 'stopping'):
                store.stop(owner, state['generation'])
        except Exception as exc:
            errors.append(type(exc).__name__ + ':' + str(exc)[:80])
    workers = [threading.Thread(target=stop, args=(owner,), name='workspace-stop', daemon=True) for owner in owners]
    for worker in workers:
        worker.start()
    end = time.monotonic() + deadline
    for worker in workers:
        worker.join(max(0.0, end - time.monotonic()))
    if any(worker.is_alive() for worker in workers):
        errors.append('WorkspaceStopDeadline')


def dispatch_operations(args):
    from workspaces.node_world_runtime import bot_operations
    # docs/editions.md: the further operations of the launch services (part ``further_operations``), from the attributes
    # of their own options; the open edition's ceiling names none. The tool kinds add the operations of their tools
    # (``bot_operations``). The operation catalog check of a release
    # (scripts/release_bundle.py) calls this function with the attributes of every edition and names the edition
    # of the release in the environment before it.
    from workspaces.extensions import launch_part
    writes = launch_part('further_operations')
    # Legacy launch operation retained for pinned deployments; browser tools
    # use the owner-bound bot:dispatch grant when this service is offered.
    browser = ('browser:automate',) if getattr(args, 'browser_tools', False) else ()
    return tuple(sorted({*bot_operations(), *(() if writes is None else writes(args)), *browser}))


def catalog_operations():
    """The operation ceiling that the operation catalog check of a release asks for (scripts/release_bundle.py): the
    operations of this edition's launch services with the options that offer each of them (part ``catalog_options``)
    and the browser tools. Note: the check names no option of a launch service."""
    from workspaces.extensions import launch_part
    options = launch_part('catalog_options')
    return dispatch_operations(SimpleNamespace(browser_tools=True, **({} if options is None else options())))


def diagnostic_operations(args):
    """Both demo launchers publish the diagnostic ceiling of a launch service while its operator policy is enabled
    (part ``diagnostic_ceiling``). docs/editions.md: an edition with no such service refuses a start whose
    environment names the review file of that policy, a launch marker (``workspaces.extensions.LAUNCH_MARKERS``)."""
    if not getattr(args, 'web', False):
        return ()
    from workspaces.extensions import NotOffered, launch_part
    operations = launch_part('diagnostic_ceiling')
    if operations is not None:
        return operations(args)
    if os.environ.get('CONNECTOR_MEMBER_VPN_REVIEW_FILE'):
        raise NotOffered()
    return ()


def fixture_login_request(user):
    """Authenticate an already provisioned synthetic fixture principal."""
    from importlib import import_module
    from django.conf import settings
    from django.contrib.auth import login
    # The configured engine keeps the session membership index.
    request = SimpleNamespace(user=user, session=import_module(settings.SESSION_ENGINE).SessionStore(), META={})
    login(request, user, backend='django.contrib.auth.backends.ModelBackend')
    request.session.save()
    return request


def demo_password(pinned, *, interactive, configured=None):
    """Keep durable demo logins stable; qualification credentials stay fresh."""
    if not interactive:
        return uuid4().hex
    password = configured or pinned.value('demo-password', lambda: uuid4().hex)
    if not isinstance(password, str) or len(password) < 16:
        raise ProviderDenied('The synthetic member password must be at least 16 characters.')
    return password


def fixture_login_usable(member, workspace):
    """Whether a fixture principal can still enroll a login.

    A durable root keeps its members, and a person can delete the fixture
    member. Its login is only a readiness probe, so the world starts without it.
    """
    return member.status == 'active' and workspace.desired_state != 'deleted'


def retire_fixture_logins(pinned):
    """Retire internal fixture logins and expired sessions, not valid browsers."""
    if not pinned.durable:
        return
    from django.contrib.sessions.models import Session
    from django.utils import timezone
    from publication.models import DesktopEligibility
    now = timezone.now()
    stale = json.loads(pinned.value('fixture-sessions', lambda: '[]'))
    expired = list(Session.objects.filter(expire_date__lte=now).values_list('session_key', flat=True))
    DesktopEligibility.objects.filter(session_key__in=stale + expired, revoked_at__isnull=True).update(
        revoked_at=now, valid_until=now, revocation_reason='session-expired')
    Session.objects.filter(session_key__in=stale + expired).delete()


def known_members(organizations, owners, *, workspace_model, membership_model, taken=()):
    """The state root's active members with a live workspace that the fixture
    did not create, oldest first: (owner, name) pairs to admit at start.

    The name is the username. A person with a workspace in two served
    companies would repeat it, so a repeated name gains its workspace's
    short identifier; the trusted principal names stay unique."""
    known = {str(each.workspace) for each in owners}
    names = set(taken)
    found = []
    for workspace in (workspace_model.objects.filter(subject__organization__in=organizations,
                                                     subject__status=membership_model.Status.ACTIVE)
                      .exclude(desired_state__in=(workspace_model.State.SUSPENDED, workspace_model.State.DELETED))
                      .select_related('subject__user').order_by('created_at')):
        if str(workspace.pk) in known:
            continue
        name = workspace.subject.user.get_username()
        if name in names:
            name = f'{name[:140]}~{str(workspace.pk)[:8]}'
        names.add(name)
        found.append((Owner(workspace.subject.organization_id, workspace.subject_id, workspace.pk), name))
        known.add(str(workspace.pk))
    return found


def prepare_owner_workspaces(pinned, store, backend, owners, principal_names, deferrable, skipped=()):
    """Fence and provision every owner's workspace before serving.

    A failure for a fixture or install service owner still stops the start. A member
    found in the state root (``deferrable`` workspace ids) is instead left out
    of the start, logged by workspace prefix and error type only, and removed
    from the trusted principals; their first request takes the runtime
    admission path, which fences again and refuses on failure (ADR 0059).
    One member's leftover state then no longer takes the whole world down.
    A workspace of ``skipped`` (``HostSteps.store_opened``) is neither recovered nor made here."""
    for each in list(owners):
        if str(each.workspace) in skipped:
            continue
        try:
            pinned.recover_workspace(store, backend, each)
            if pinned.workspace_absent(store, each):
                store.provision(each, uuid4())
        except (ProviderDenied, OSError) as error:
            if str(each.workspace) not in deferrable:
                raise
            index = owners.index(each)
            del owners[index]
            del principal_names[index]
            print(f'Member workspace deferred to runtime admission: workspace={str(each.workspace)[:8]} '
                  f'error={type(error).__name__}', file=sys.stderr, flush=True)


def provision_fixture_principals(*, organizations, owner_count, password,
                                 user_model, membership_model, workspace_model):
    """Create only the closed principal topology selected by the trusted fixture."""
    owners, members, principal_names = [], [], []
    for index in range(1, owner_count + 1):
        cross_tenant = len(organizations) == 2 and index == 3
        username = ('synthetic-cross' if cross_tenant
                    else 'synthetic' if index == 1 else f'synthetic{index}')
        user = user_model.objects.filter(username=username).first()
        if user is None:
            user = user_model.objects.create_user(username=username, password=password)
        elif not user.check_password(password):
            user.set_password(password)
            user.save(update_fields=['password'])
        organization = organizations[1] if cross_tenant else organizations[0]
        if (cross_tenant and membership_model.objects.filter(user=user).exclude(
                organization=organization).exists()):
            raise ProviderDenied('Cross-tenant fixture principal has another membership.')
        member, _ = membership_model.objects.get_or_create(user=user, organization=organization)
        workspace = workspace_model.objects.filter(subject=member).order_by('pk').first()
        if workspace is None:
            workspace = workspace_model.objects.create(
                subject=member, desired_state='awake', authority_revision=1)
        owners.append(Owner(organization.pk, member.pk, workspace.pk))
        members.append((user, member, workspace))
        principal_names.append(username)
    return owners, members, principal_names


CROSS_COMPANY_USERNAME = 'synthetic-cross'


def pending_assignment(organization):
    """The cross-company fixture's own pending world assignment, as an extension's sign-up writes one (the open
    assignment is ready at once). An existing assignment stands."""
    from tenancy.models import WorldAssignment
    from tenancy.world_assignment import deployment_world
    return WorldAssignment.objects.get_or_create(organization=organization, defaults={
        'world': deployment_world(), 'state': WorldAssignment.State.PENDING})[0]


def provision_cross_company_principal(*, company_id, password, organization_model, user_model,
                                      membership_model, workspace_model, assign):
    """ADR 0107 slice 7: a synthetic second company served by this node-mode world.

    Its assignment starts `pending`, as an extension's sign-up writes one; the
    world's own provisioning readies it, and the launcher's restart path
    then admits its one member like any ready company's. The member uses the
    fixture password and belongs to no other company. Returns the organization.
    """
    organization, _ = organization_model.objects.get_or_create(
        id=company_id, defaults={'name': 'Synthetic cross-company', 'slug': 'bot-handoff-cross'})
    assign(organization)
    user = user_model.objects.filter(username=CROSS_COMPANY_USERNAME).first()
    if user is None:
        user = user_model.objects.create_user(username=CROSS_COMPANY_USERNAME, password=password)
    elif not user.check_password(password):
        user.set_password(password)
        user.save(update_fields=['password'])
    if membership_model.objects.filter(user=user).exclude(organization=organization).exists():
        raise ProviderDenied('Cross-company fixture principal has another membership.')
    member = membership_model.objects.filter(user=user, organization=organization).first()
    if member is None:
        member = membership_model.objects.create(
            user=user, organization=organization, roles=[membership_model.Role.SECURITY_ADMIN])
    if not workspace_model.objects.filter(subject=member).exists():
        workspace_model.objects.create(subject=member, desired_state='awake', authority_revision=1)
    return organization


def durable_control_plane_name(state_root):
    """The host PostgreSQL database name of a durable fixture state root."""
    import re
    return 'ap_' + re.sub(r'[^a-z0-9]', '_', Path(state_root).name.lower())[:48]


def postgres_control_plane(experiment, pinned):
    """Create (or reopen) this state root's database on the host's PostgreSQL
    and return the Django environment for it. Root runs the server's own
    client as the postgres user; each state root has a separate login role.
    A start without a state root has no such database here."""
    if not pinned.durable:
        raise ProviderDenied('The host database of a start needs its own state root.')
    identity = hashlib.sha256(str(Path(experiment.state).absolute()).encode()).hexdigest()[:16]
    name = durable_control_plane_name(experiment.state)
    derived_role = f'ap_fixture_{identity}'
    role_pin = pinned.directory / 'postgres-role'
    legacy = (pinned.directory / 'postgres-password').exists() and not role_pin.exists()
    role = ('agent_platform' if legacy
            else pinned.value('postgres-role', lambda: derived_role))
    password = pinned.value('postgres-password', lambda: uuid4().hex)

    def psql(sql, database='postgres'):
        # SQL goes on stdin, so the role password never appears in a
        # command line other users can read.
        return subprocess.run(['sudo', '-n', '-u', 'postgres', 'psql', '-At', '-v', 'ON_ERROR_STOP=1',
                               '-d', database, '-f', '-'], input=sql,
                              capture_output=True, text=True, check=True).stdout.strip()
    if psql(f"SELECT 1 FROM pg_roles WHERE rolname='{role}'") != '1':
        psql(f'CREATE ROLE "{role}" LOGIN')
    psql(f"ALTER ROLE \"{role}\" PASSWORD '{password}'")
    if psql(f"SELECT 1 FROM pg_database WHERE datname='{name}'") != '1':
        psql(f'CREATE DATABASE "{name}" OWNER "{role}"')
    return {'DEZK_DB_ENGINE': 'postgresql', 'DEZK_DB_NAME': name,
            'DEZK_DB_USER': role, 'DEZK_DB_PASSWORD': password,
            'DEZK_DB_HOST': '127.0.0.1', 'DEZK_DB_PORT': '5432'}


def require_state_authority(state_root, node_authority):
    """Compatibility only; the runtime authenticates and validates the stores."""
    if state_root is None:
        return
    state = Path(state_root)
    if not state.exists() or (state.is_dir() and not any(state.iterdir())):
        return
    current=(state/'pins/node-process-database.json',state/'node-process.postgresql-required.json')
    if any(os.path.lexists(path) for path in current):
        from scripts.node_process_launcher import configured_node_process_launcher
        if not node_authority or not (state/'pins/network-node').is_file():
            raise ProviderDenied('Current node process selection requires its original node authority mode.')
        configured_node_process_launcher(state,service_uid=os.geteuid())
        return
    # A node root without its node process database selection has no supported store.
    paths = (state / 'pins/network-node', state / 'network-node/authority.sqlite3',
             state / 'network-node/dispatch/dispatch.sqlite3')
    if not node_authority and not any(path.exists() or path.is_symlink() for path in paths):
        return
    raise ProviderDenied('State authority mode is incompatible or incomplete. '
                         'Use a fresh private state root or inspect offline repair or migration; '
                         'do not remove existing authority journals.')


def saved_hostname_policy(company, mode, *, node_authority):
    """Node companies retain their saved policy; a mode seeds only a new one."""
    from tenancy.hostname_policy import current_hostname_policy, require_saved_policy_mode
    return (current_hostname_policy(company) if node_authority
            else require_saved_policy_mode(company, mode))


class StatePins:
    """The values a state root pins across runs (ADR 0043), and the run record
    the next start recovers from. Without a state root every value is fresh."""

    def __init__(self, state, durable):
        self.state, self.durable = Path(state), durable
        self.directory = self.state / 'pins'
        if durable:
            self.directory.mkdir(mode=0o700, exist_ok=True)

    def value(self, name, make):
        path = self.directory / name
        if self.durable and path.exists():
            return path.read_text()
        value = make()
        if self.durable:
            private_file(path, value.encode())
        return value

    def record_run(self, experiment, incarnations):
        """Record this run after verifying the previous one is gone.

        A previous run that ended in order has no processes left; one that
        crashed may. Leftovers are killed as root and the verification goes
        to the record sink with its outcome fields (``launch_record``), so
        nothing of the previous run's authority outlives its incarnations
        (which are this run's, freshly published).
        """
        if not self.durable:
            return None
        previous_path = self.directory / 'run.json'
        if previous_path.exists():
            # Note: the record composer is resolved before any survivor is killed.
            records = launch_records()
            previous = json.loads(previous_path.read_text())
            group = Path(previous['cgroup'])
            survivors = []
            if group.exists():
                survivors = [pid for pid in (group / 'cgroup.procs').read_text().split()]
                for pid in survivors:
                    try:
                        os.kill(int(pid), signal.SIGKILL)
                    except OSError:
                        pass
            event = rpc(experiment.audit_config['socket'], {'action': 'reserve', 'metadata': launch_record(
                'consumer-retirement', {'previous_run': previous['run'], 'survivors_killed': len(survivors),
                                        'incarnations': previous['incarnations']}, records)})
            rpc(experiment.audit_config['socket'], {'action': 'finish', 'event': event, 'outcome': 'created'})
        from workspaces.operator_records import canonical
        private_file(previous_path, canonical({'run': str(experiment.root), 'cgroup': str(experiment.group),
                                                'incarnations': incarnations}))
        return None

    @staticmethod
    def workspace_absent(store, owner):
        try:
            store.inspect(owner)
        except ProviderDenied:
            return True
        return False

    def recover_workspace(self, store, backend, owner, shared=True):
        """A generation the previous run left running is fenced before anything
        else touches the workspace; the journal then reads stopped. ``shared``
        is the start-time sweep of the root's tenant-wide files; an owner
        recovered at runtime (ADR 0059) touches only their own."""
        if not self.durable or self.workspace_absent(store, owner):
            return
        # The states that the lifecycle part serves as running (a restoring generation) are stopped too; an open
        # tree has none and leaves such a journal to the boot checks. Read before any effect.
        from workspaces.firecracker import journal_states
        running = ('starting', 'running', 'stopping', *journal_states('running'))
        state = store.inspect(owner)
        # docs/editions.md: a launch service may own the recovery of a workspace (``restart_recovery``); True when it
        # recovered the workspace or keeps it as it is.
        recovery = getattr(backend, 'restart_recovery', None)
        if recovery is not None:
            from workspaces.extensions import exact
            if exact(recovery(backend, state), 'bool', 'a backend_recovery answer'):
                return
        # A node boot records a placement for its own generation, never a
        # prepared next one (an internal issue removed prepared supervisors), so discarding
        # it cannot reuse a retired network generation. The other names are
        # files of the retired old mode; removing them is harmless cleanup.
        with store.locked():
            names = [f'supervisor-placement-{owner.workspace}.json',
                     f'supervisor-preparation-{owner.workspace}.json', f'authority-{owner.workspace}.sqlite']
            for name in names + (['prepared-supervisor-mode.json'] if shared else []):
                (Path(backend.root) / name).unlink(missing_ok=True)
            for stale in Path(backend.root).glob(f'authority-{owner.workspace}.sqlite-*'):
                stale.unlink(missing_ok=True)
            for stale in Path(backend.root).glob('supervisor-exclusion-*.json') if shared else ():
                stale.unlink(missing_ok=True)
        state = store.inspect(owner)
        if state['state'] in running:
            store.stop(owner, state['generation'])
            state = store.inspect(owner)
            # The fenced generation is the one the stop retired; the journal's
            # generation is already the next one (a generation the previous
            # run left running never passed this check before 2026-09-14).
            if state['state'] != 'stopped' or not backend.retirement_confirmed(state, state['last_fenced_generation']):
                raise ProviderDenied('Previous run\'s generation could not be fenced on start.')


def node_publisher_configuration(runtime, *, targets, socket, audit_uid, operations, roles=('content',)):
    """The existing publisher wire fields for the selected node runtime. The publisher reaches the consumers of
    ``roles``: the content consumer, and the further consumers that a launch service started."""
    if runtime is None:
        return {}
    from dataclasses import asdict
    from workspaces.node_world_runtime import WORLD_OPERATIONS
    return {
        'node_authority': True,
        'node_wake': runtime.wake_config,
        'targets': {role: targets[role] for role in roles},
        'node_network': {'binding': asdict(runtime.node.binding), 'socket': str(socket),
                         'audit_uid': audit_uid, 'operations': sorted({*WORLD_OPERATIONS, *operations()})},
    }


def hostname_policy_source(runtime, mode):
    """A node world installs each generation's policy from its node document, so its egress takes
    the Django-free node source; only a launch without a node runtime reads the control plane at each start."""
    if runtime is not None:
        from workspaces.node_network_world import NodeDocumentPolicySource
        return NodeDocumentPolicySource(mode)
    from tenancy.hostname_policy_source import CurrentHostnamePolicySource
    return CurrentHostnamePolicySource(mode=mode)


def network_owner_for_world(runtime, lifecycle, *, socket, publisher_uid):
    """Keep legacy networking or bind the existing node and wake services."""
    if runtime is None:
        return lifecycle
    from workspaces.node_authority_source import LocalNodeAuthoritySource
    from workspaces.node_network_world import NodeNetworkWorld
    return NodeNetworkWorld(runtime.node, lifecycle,
        LocalNodeAuthoritySource(str(socket), runtime.node.binding, publisher_uid=publisher_uid),
        wake=runtime.wake)


class HostComputers:
    """The computers of a start that no launch service gives (part ``computers``): docs/editions.md decision 4 keeps their disk
    keys in a private host directory (LocalKeys), which the desktop edge reads too; decision 2b offers the
    image's Hermes skills; decision 2e boots the squashfs root with declared memory, no rest and a level
    from the declared charges of this provider root against the guest memory budget, so no shared root is built."""

    def keys(self, experiment):
        """The disk keys of the computers and the socket of their key service (None: the desktop edge reads the keys)."""
        return LocalKeys(experiment.state / 'local-keys' / 'workspace'), None

    def adapter_keys(self, keys, socket):
        """The disk keys of the desktop adapter: the same private host directory."""
        return keys

    def prepare(self, backend):
        """Set up the provider before its store opens: a retired disk's ciphertext is wiped after its key retirement
        (owner decision of 2026-11-29)."""
        from workspaces.disk_blocks import RETIRED_DISK_WIPE
        backend.open_edition = True
        backend.retirement = RETIRED_DISK_WIPE

    def bind(self, backend, store):
        """Bind the provider to its open store."""
        from workspaces.computer_density import DeclaredDensity
        backend.density = DeclaredDensity(backend, store.declared_demand_mib)


class HostSteps:
    """The further steps of a start (part ``start_steps``). The launcher calls each method at the same point of
    every start. In this edition every computer of the start is on this host, each one stops with the start, and the
    start keeps no service after its stop. This is packaging, not a security boundary."""

    def network_node(self):
        """The node identifier of a state root that has none yet, or None for a new random one."""
        return None

    def begin(self, experiment, model):
        """After the model service is composed and before the node runtime starts."""

    def node_options(self):
        """The further options of the node runtime."""
        return {}

    def consumer_descriptors(self, launch, config, role, uid, scope):
        """The further descriptors of a consumer process, opened in ``scope``."""
        return ()

    def control_plane_database(self, experiment, args, pinned, report, *, configured_database):
        """The Django database settings of the launcher that this step selects: the state root's database on the
        host's PostgreSQL (:func:`postgres_control_plane`) unless an install profile is configured, else none."""
        if not configured_database and getattr(args, 'control_plane_db', None) in (None, 'postgresql'):
            return postgres_control_plane(experiment, pinned)
        return {}

    # docs/editions.md (audit 18, N18-SL-1): the points of a start at which a launch service's fixture steps
    # (:func:`fixture_steps`) act. In this edition a start has no fixture, so each one does nothing.
    def fixture_members(self, experiment, user_model, membership_model, organization, password):
        """After the launch company and its principals exist."""

    def fixture_environment(self, experiment, child):
        """The further database settings of the child process ``child``."""
        return {}

    def fixture_load_users(self, experiment):
        """The further accounts that the access file of the start lists."""
        return []

    def fixture_tick(self, experiment, report):
        """Once in each pass of the serving loop, after the launch services' ticks and the child check."""

    def fixture_gateway_port(self, experiment, port):
        """The port of the chat edge's gateway: the public port."""
        return port

    def fixture_web_database(self, experiment, environment):
        """The database descriptors of the web process when a step configures its database, else None."""
        return None

    def start_web(self, experiment, *, model, environment, django_port, web_uid, groups, descriptors, report, start):
        """Start the web process with ``start(command, environment, descriptors)``: the service web server."""
        from scripts.private_web_server import command
        return start(command(model.python, django_port, server='service'), environment.copy(), descriptors)

    def fixture_web_started(self, experiment, *, model, web_uid, groups, django_port, port, gateway_port, report):
        """Once the web process answers: the port of the web process that the chat edge uses."""
        return django_port

    def fixture_observers(self, experiment, admission, backend, owner, owners, report):
        """After the desktop admission of the chat edge is made."""

    def fixture_gateway(self, experiment, gateway, owner, owners):
        """After the gateway of the chat edge is made."""

    def fixture_replica_header(self, experiment):
        """Whether the shell adds the header of the web replica that served a page."""
        return False

    def fixture_serving(self, experiment, **context):
        """After the chat edge is ready and before the world serves."""

    def fixture_served(self, experiment, model, report):
        """After the world served."""

    def fixture_group_ready(self, experiment):
        """After the control group of the start is made."""

    def fixture_group_stopped(self, experiment):
        """After the launcher left the control group of the start."""

    def fixture_report(self, experiment, report):
        """At the stop, before the report is written."""

    def fixture_cleaned(self, experiment, errors):
        """At the stop, after the services of the start stopped, when the start holds none of them; ``errors`` takes
        the stop errors."""

    def kept_consumers(self, experiment, roles):
        """{role: {'id', 'incarnation'}} of the consumers ``roles`` that the start keeps from an earlier run, or None
        for new ones; in this edition a start keeps none."""
        return None

    def allocations_complete(self, experiment):
        """After the consumers are connected: the allocation source of the start
        (``HostExperiment.select_allocations``) records the service uids that the state root does not record yet."""
        # The start loads the harness as the top-level module host_experiment (scripts/dezk_open.py), so a class test
        # here would compare two module copies; the harness checks its own source (HostExperiment.record_allocations).
        record = getattr(experiment, 'record_allocations', None)
        if record is not None:
            record()

    def connected(self, node_runtime, *, python, runtime):
        """After the consumers are connected and before the publisher starts."""

    def store_opened(self, experiment, backend, store):
        """After the computer store opens: the workspaces whose computers this start neither recovers nor makes.
        A hosts file of other hosts refuses the start, so no computer that it names is made or
        recovered here."""
        if OTHER_HOSTS_FILE.exists():
            raise other_hosts_refused()
        return frozenset()

    def store_options(self, experiment):
        """The further options of the computer stores of the start: none. A start with a current baseline input
        refuses."""
        if getattr(experiment.args, 'current_baseline_allocations', None) is not None:
            from workspaces.extensions import NotOffered
            raise NotOffered()
        return {}

    def computers_prepared(self, experiment, store, backend, report, **sources):
        """After the computers of the owners are recovered and made."""

    def publication_ready(self, experiment, python, runtime, database, descriptors):
        """After the publisher's source root and signing key exist and before the publication audit starts."""

    def gateway_opened(self, experiment, adapter, store):
        """After the desktop adapter of the gateway opens its own store of the provider root of the launcher's
        ``store``."""

    def chat_started(self, *, store, adapter, model, channels, node_runtime, report, owners):
        """After the chat edge closes its admission queue and before it makes the chat hosts."""

    # A check that the chat edge runs on a database thread when it starts and at each turn of its loop, or None.
    edge_check = None

    def stopping(self, experiment, owners, report, errors):
        """At the stop, before the computers stop: the value that :meth:`stop_computers` receives as ``held``, or
        None."""
        return None

    def stop_computers(self, store, owners, *, held, experiment, errors):
        """Stop the computers of ``owners`` (``held``: the error of :meth:`stopping`)."""
        if store is not None:
            stop_workspaces(store, list(owners), errors)


class LocalWorld:
    """docs/editions.md: the world of a start that this launcher composes alone: its pinned tenant, its fixture
    company and principals, their logins, and the interactive serve loop. A launch service that serves a start, or
    that adds steps to it, gives its own world (part ``launch_world``) with these steps; the launcher asks the world
    at each step. These are application guards."""

    def __init__(self, args):
        self.args = args

    def check_start(self, creation, *, configured_database, configured_demo):
        """Refuse a start that this world does not serve, before any effect. ``creation`` is the fresh database
        creation of the start, or None."""
        if configured_database and (not configured_demo or not getattr(self.args, 'node_authority', False)):
            raise ProviderDenied('Configured PostgreSQL requires a persistent full node-authority service launcher.')

    def check_bootstrap(self, launch):
        """Refuse a fresh database bootstrap (scripts/current_database_bootstrap.py) of the launcher mode ``launch``
        that is not the ordinary demo composition, before any credential is read."""
        composition = getattr(self.args, 'composition', None)
        if (launch not in ('start', 'qualify-start')
                or composition is not None and getattr(composition, 'profile', None) != 'dev'):
            raise ProviderDenied('A fresh current bootstrap requires the ordinary start composition.')

    def created(self, creation):
        """After the fresh database creation ``creation`` of a bootstrap, before its start; this world keeps nothing."""

    def tenant(self, pinned, state_root):
        """The pinned tenant of the launch company."""
        return pinned.value('tenant', lambda: str(uuid4()))

    def setup_tenants(self, tenants):
        """The tenants that the host setup takes: the launch tenants of this launcher."""
        return tenants

    def principals(self, experiment, args, *, tenant, pinned, models):
        """The launch company, its principals and their password:
        ``(organization, owners, members, principal_names, password, first_admin)``."""
        organization_model, user_model, membership_model, workspace_model = models
        organization, _ = organization_model.objects.get_or_create(
            id=tenant, defaults={'name': 'Synthetic bot handoff', 'slug': 'bot-handoff'})
        # ADR 0107: this world serves its launch companies and, through the provisioner, every company later
        # assigned to it.
        from django.conf import settings as django_settings
        import world_launch
        world_launch.mark_launch_ready([organization], django_settings.WORLD_ID)
        # An open world with a first administrator has no synthetic member and no member password.
        import open_first_admin
        first_admin = open_first_admin.wanted(args, pinned)
        password = None if first_admin else demo_password(
            pinned, interactive=bool(args.interactive_seconds),
            configured=os.environ.get('DEMO_SYNTHETIC_PASSWORD'))
        # Several owners share one control plane (one tenant, one set of
        # consumers and publishers): 'synthetic', then 'synthetic2', … each
        # with their own membership, workspace, journal and conversation key.
        owner_count = max(1, int(getattr(args, 'owners', 1) or 1))
        if first_admin:
            owners, members, principal_names = open_first_admin.provision_owner(
                experiment, args, pinned, organization, user_model=user_model, membership_model=membership_model,
                workspace_model=workspace_model)
        else:
            owners, members, principal_names = provision_fixture_principals(
                organizations=[organization],
                owner_count=owner_count,
                password=password,
                user_model=user_model,
                membership_model=membership_model,
                workspace_model=workspace_model,
            )
        return organization, owners, members, principal_names, password, first_admin

    def fixture_members(self, experiment, args, *, pinned, durable, organizations, owners, principal_names,
                        password, deferrable, models):
        """The further fixture members of this world: the cross-company principal, and on a reopened root the
        active members that this launcher did not create."""
        organization_model, user_model, membership_model, workspace_model = models
        from django.conf import settings as django_settings
        import world_launch
        if getattr(args, 'cross_company_principal', False):
            provision_cross_company_principal(
                company_id=pinned.value('cross-company', lambda: str(uuid4())), password=password,
                organization_model=organization_model, user_model=user_model, membership_model=membership_model,
                workspace_model=workspace_model, assign=pending_assignment)
            # The world's own provisioning readies it.
            world_launch.provision_pending(experiment, django_settings.WORLD_ID)
        if durable:
            # ADR 0059 test 1 admitted a member enrolled after the world
            # started on their first request, which on a reopened root (ADR
            # 0043) made every member the launcher did not create wait for
            # admission on every restart: a chat host, a model worker root
            # and, in the legacy mode, a prepared supervisor, up to ninety
            # seconds behind the synthetic worker's own first boot (the
            # product owner, iteration 69, 2026-09-20). The root's active
            # members with a workspace are owners from the start, as the
            # fixture's are; a member enrolled while the world runs still
            # takes the runtime path.
            # ADR 0107: every company ready in this world is served after a
            # restart, not only the launch companies.
            served = [*organizations, *world_launch.ready_organizations(
                django_settings.WORLD_ID, exclude=organizations)]
            for known_owner, name in known_members(served, owners, workspace_model=workspace_model,
                                                   membership_model=membership_model, taken=principal_names):
                owners.append(known_owner)
                principal_names.append(name)
                deferrable.add(str(known_owner.workspace))

    def seeded_companies(self, organizations):
        """The launch companies whose hostname policy and platform statement the launcher seeds."""
        return organizations

    def policy_administrator(self, company, saved_policy, *, members, membership_model):
        """The fixture member who seeds the hostname policy of ``company``, as its network administrator."""
        if saved_policy is not None:
            return None
        administrator = next(item[1] for item in members if item[1].organization_id == company.pk)
        if not administrator.has_any_role({
                membership_model.Role.NETWORK_ADMIN,
                membership_model.Role.SECURITY_ADMIN}):
            if len(administrator.assigned_roles) != 1:
                raise ProviderDenied('The fixture cannot replace a converted member role set.')
            from tenancy.models import MembershipRole
            MembershipRole.objects.filter(membership=administrator).delete()
            MembershipRole.objects.create(membership=administrator, role=membership_model.Role.NETWORK_ADMIN)
        return administrator

    def fixture_logins(self, pinned, members, *, durable, first_admin):
        """Whether the first fixture member gets this run's two fixture logins."""
        if durable:
            # The fixture's own logins of previous runs are nobody's browser;
            # expire them so the publisher refreshes only logins that stand.
            # Expired browser sessions go the same way (Django keeps the rows).
            # Expired, not revoked: a revocation is a tenant restriction that
            # every consumer must acknowledge before any authority is fresh
            # again, and these sessions were never published to a consumer
            # that still exists (this run's are created below). Raising the
            # barrier held twenty owners' first turns behind twenty new
            # guardians' acknowledgments on every reopen (2026-09-15).
            retire_fixture_logins(pinned)
        # The first administrator signs in for themselves; the launcher makes no login for them.
        usable = not first_admin and fixture_login_usable(members[0][1], members[0][2])
        if not first_admin and not usable:
            print('Fixture login skipped: the fixture member is deleted or inactive.', file=sys.stderr, flush=True)
        return usable

    def launch_company(self, args):
        """The name and slug of the launch company that a fresh database creation makes, or None for the synthetic
        company. An open install with a first administrator names its company."""
        if launch_edition_of(args) == 'open' and getattr(args, 'administrator', None):
            return dict(name=args.company_name, slug=args.company_slug)
        return None

    def group_ready(self, experiment):
        """After the control group of the start exists and holds the launcher."""

    def record_run(self, pinned, experiment, incarnations):
        """Record this run of the state root (:meth:`StatePins.record_run`)."""
        pinned.record_run(experiment, incarnations)

    def ready(self, experiment):
        """Before the start says that it is ready."""

    def statement_companies(self, organizations, owners, lookup):
        """The companies whose published statements the start pins for the model owners: the launch companies that
        have an owner, or every launch company when the start has no owner."""
        tenants = {str(owner.tenant) for owner in owners}
        return [company for company in organizations if not owners or str(company.pk) in tenants]

    def before_model(self, experiment, args, **options):
        """Before the model starts: True when the start ends here; this world goes on."""
        return False

    def publisher_starting(self, experiment, publisher_uid):
        """Before the publisher starts: the ready marker that it writes after its first complete cycle, or None, so
        that the start does not wait."""
        return None

    def attach(self, organization_id, attach):
        """Attach a ready company to the node of this world (``attach``)."""
        return attach()

    def prepare_backend(self, backend, computers, **options):
        """Prepare the provider of this world's computers before its store opens."""
        computers.prepare(backend)

    def admissions(self, model):
        """The guard bindings of the chat edge and of the desktop admission: none in this world."""
        return {}, {}

    def serve(self, experiment, report, thread, errors, *, origin, password, principal_owners, principal_names,
              guest_command, idle, busy, **options):
        """Serve the interactive start until its deadline or stop marker."""
        from chat_runtime import serve_interactive
        serve_interactive(experiment, origin, password, report, thread, errors, principal_owners, principal_names,
                          guest_command=guest_command, idle=idle, busy=busy)


def node_runtime_options(args):
    """The further node runtime options of a launch service (part ``node_runtime_options``).

    An edition without the part keeps dispatch check results while the change feed shows no change (ADR 0282
    decision 2). A model call makes about 22 of these checks, and each one was a read of the node records."""
    from workspaces.extensions import required_launch_part
    part = required_launch_part('node_runtime_options')
    return {'dispatch_copies': True} if part is None else part(args)


def launch_world(args):
    """The world of a start (:class:`LocalWorld`), or the world that a launch service gives in its place (part
    ``launch_world``, given this world). Making a world has no effect. A tree with extensions that gives no such part
    refuses (``EditionRefused``), and so does its start (``workspaces.extensions.check_launch_parts``): it never
    takes this world alone."""
    from workspaces.extensions import required_launch_part
    part = required_launch_part('launch_world')
    world = LocalWorld(args)
    return world if part is None else part(world)


def experiment_class(args):
    """docs/editions.md: the host harness class of a start: the ``experiment_class`` part of a launch service, or
    HostExperiment, which starts no key service, only in an open tree: a tree with extensions without the part
    refuses (audit 17 P2H-7)."""
    from workspaces.extensions import required_launch_part
    part = required_launch_part('experiment_class')
    if part is not None:
        return part(args)
    try:
        from host_experiment import HostExperiment
    except ImportError:
        from scripts.host_experiment import HostExperiment
    return HostExperiment


def start_steps(args):
    """The further steps of a start: the object that a launch service gives from :class:`HostSteps` (part
    ``start_steps``), or a :class:`HostSteps` in an open tree. A launch service checks its own options here; a start
    whose options or state root hold a marker of a launch service that is not registered refuses
    (``workspaces.extensions.check_launch_markers``). Note: a tree with extensions without the part,
    or whose part gives anything except an instance of a subclass distinct from the base it received, refuses
    (``EditionRefused``). An application guard."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import check_launch_markers, required_launch_part
    check_launch_markers(getattr(args, 'state_root', None) or getattr(args, 'root', None), args)
    # The fixture steps of a launch service (:func:`fixture_steps`) go in front of the open steps.
    fixtures = fixture_steps()
    base = HostSteps if fixtures is None else _with_fixtures(fixtures)
    part = required_launch_part('start_steps')
    if part is None:
        return base()
    steps = part(base, args)
    if type(steps) is base or not isinstance(steps, base):
        raise EditionRefused('The start_steps launch part is malformed.')
    return steps


def delivery_log():
    """The content delivery records of a launch service (part ``delivery_log``, with ``start``), or None in an open
    tree, whose content service delivers through NullAudit (docs/editions.md decision 5). A tree with extensions without the
    part, or whose part gives no records with a callable ``start``, refuses (``EditionRefused``)."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import required_launch_part
    part = required_launch_part('delivery_log')
    if part is None:
        return None
    records = part()
    if not callable(getattr(records, 'start', None)):
        raise EditionRefused('The delivery_log launch part is malformed.')
    return records


def backend_recovery(args):
    """The recovery of a workspace at the start of ``args`` that a launch service gives (part ``backend_recovery``;
    ``StatePins.recover_workspace``), or None in an open tree. A tree with extensions without the part, or whose part
    gives no call, refuses (``EditionRefused``): the open path would remove the placement files of an
    unresolved computer restore and fence its generation."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import required_launch_part
    part = required_launch_part('backend_recovery')
    if part is None:
        return None
    recovery = part(args)
    if not callable(recovery):
        raise EditionRefused('The backend_recovery launch part is malformed.')
    return recovery


def steps_of(experiment):
    """The further steps of the start of ``experiment`` (:func:`start_steps`, which checks them), or
    :class:`HostSteps` for a harness that no start composed."""
    steps = getattr(experiment, 'start_steps', None)
    return HostSteps() if steps is None else steps


def run(args):
    from scripts.current_database_creation import requested_creation
    # Note: a commercial tree without the record composer of the launch events refuses before any
    # effect of the start.
    launch_records()
    # Audit 17 (P2H-1): a tree with extensions without a required launch part or a guard hook refuses before any
    # effect of the start; an open tree checks nothing.
    from workspaces.extensions import check_launch_parts
    check_launch_parts()
    creation = requested_creation(args)
    if creation is None:
        require_state_authority(getattr(args, 'state_root', None),
                                bool(getattr(args, 'node_authority', False)))
    from workspaces.extensions import launch_part, required_launch_part
    steps = start_steps(args)
    # docs/editions.md: the world of this start; the launcher asks it at each step where a world's start differs.
    world = launch_world(args)
    from control_plane.install_database import selected_profile
    configured_database = getattr(args, 'control_plane_db', None) == 'pilot-postgresql'
    database_profile_path = getattr(args, 'control_plane_database_profile', None)
    configured_demo = bool(getattr(args, 'protected_storage', False) and args.state_root is not None
                           and args.state_root.resolve() != args.root.resolve())
    world.check_start(creation, configured_database=configured_database, configured_demo=configured_demo)
    database_selection = (None if creation is not None else selected_profile(
        getattr(args, 'state_root', None), getattr(args, 'control_plane_db', None), database_profile_path))
    experiment = experiment_class(args)(args)
    experiment.world = world
    experiment.start_steps = steps
    # ADR 0068 amendment 2026-11-01, an internal change: one process for each service domain of this launcher; each
    # instance keeps its own socket.
    from workspaces.service_domain import launcher_domains
    experiment.service_domains = launcher_domains(experiment)
    backend = store = None
    node_network_controller = None
    node_runtime = None
    generations = []
    owners = []
    deferrable = set()  # workspaces of members found in the root, not the fixture's
    selected_node = bool(getattr(args, 'node_authority', False))
    # docs/editions.md: a launch service gives the first values of the report fields of its own steps (its part
    # ``report_fields``), at their place.
    report_fields = launch_part('report_fields')
    report = {'completed': False, 'real_django_source': True, 'real_guest': True,
              'model_invoked': False, 'denial_only_probe_broker': True,
              'web_chat': False, **({} if report_fields is None else report_fields()), 'production_qualified': False,
              'node_network': selected_node, 'node_authority': selected_node}
    try:
        # ADR 0043: with a state root the tenant, database, secret, signing key,
        # bot version and consumer identities are the state root's and are read
        # back; without one they are this run's, as for every qualification run.
        durable = experiment.state != experiment.root
        pinned = StatePins(experiment.state, durable)
        tenant = world.tenant(pinned, experiment.state)
        tenants = (tenant,)
        # Allocate the actual normal consumers before setup starts any service
        # that a launch service adds.
        from scripts.demo_service_identities import reserve_chat_identities
        reserve_chat_identities(experiment, alerts=getattr(args, 'alerts', False))
        publisher_uid, consumer_uids = experiment.publisher_uid, experiment.consumer_uids
        service_identities, alerts_uid = experiment.service_identities, experiment.alerts_uid
        # Validate the consumer identities and destinations before a service uses them.
        roles = ('content', 'custody', 'dispatcher', 'broker')
        kept_consumers = steps.kept_consumers(experiment, roles)
        consumer_ids = {role: kept_consumers[role]['id'] if kept_consumers else str(uuid4()) for role in roles}
        further_readers, further_starts = plan_further_consumers(further_consumers(), experiment, consumer_uids,
                                                                 consumer_ids)
        # ADR 0068 amendment 2026-11-02: one broker domain process serves the model provider
        # authority, the admin round, the model-selection registry and the connector services
        # under the connector account. The model workers keep the model account.
        experiment.service_domains.add('broker', (service_identities.connector, experiment.custody_uid))
        # docs/editions.md (amendment of 2026-11-26): a launch service that this edition does not offer must not find its
        # state, options or environment ignored; then each launch service prepares the state root.
        from workspaces.extensions import check_launch_markers, launch_part, launch_phase
        check_launch_markers(experiment.state, args, os.environ)
        for prepare in launch_phase('prepare'):
            prepare(experiment, service_identities.web)
        experiment.launch_tenants = tenants
        experiment.publisher_uid = publisher_uid
        experiment.consumer_uids = tuple(consumer_uids)
        if creation is not None:
            experiment.network_node = pinned.value('network-node', lambda: str(uuid4()))
        # The world names the tenants that the host setup takes.
        experiment.setup(world.setup_tenants(tenants))
        if creation is not None:
            checked = check_storage(requested_storage(vars(args)),
                state_root=args.state_root, durable_backup=True, alerts=args.alerts,
                hostname_egress_mode=args.hostname_egress_mode)
            vars(args).update({name: getattr(checked, name) for name in storage_fields()})
            if args.composition is not None:
                args.composition = replace(args.composition, storage=checked)
            database_profile_path = args.control_plane_database_profile
            database_selection = selected_profile(args.state_root, args.control_plane_db, database_profile_path)
            require_state_authority(args.state_root, bool(args.node_authority))
        runtime = experiment.root / 'runtime'
        prepared_runtime = getattr(experiment, 'current_database_runtime', None)
        if prepared_runtime is None:
            prepare_runtime(experiment, source_venv=dezk_env.get('DEZK_RUNTIME_VENV'),
                            content_venv=dezk_env.get('DEZK_CONTENT_VENV'))
        elif (creation is None or not isinstance(prepared_runtime, Path) or prepared_runtime != runtime
                or not (prepared_runtime / '.venv/bin/python').is_file()):
            raise ProviderDenied('Fresh preparation runtime does not match the normal run root.')
        python = str(runtime / '.venv/bin/python')
        # docs/editions.md: the metric event socket of a launch service (part ``metric_environment``); without one none.
        metric_environment = required_launch_part('metric_environment')
        experiment.application_metric_environment = {} if metric_environment is None else (
            metric_environment(publisher_uid, consumer_uids[0], web_uid=service_identities.web))
        # This launcher's own Django saves rows that give outcomes to the audit sink (the launch company's
        # world.ready), so the sink starts before Django in every launch.
        from chat_runtime import start_audit_sink
        experiment.audit_sink_web_environment = start_audit_sink(
            experiment, python, runtime, (service_identities.web, publisher_uid,
                service_identities.registry, service_identities.connector, os.geteuid()))
        experiment.audit_sink = {
            'socket': experiment.audit_sink_web_environment['SECURITY_AUDIT_SOCKET'],
            'uid': experiment.audit_sink_uid,
        }
        os.environ.update(experiment.audit_sink_web_environment)
        source_root = experiment.state / 'source'
        source_root.mkdir(mode=0o700, exist_ok=True)
        database = source_root / 'source.db'  # Only a retired SQLite copy.
        os.environ['DJANGO_SETTINGS_MODULE'] = 'control_plane.settings'
        if configured_database:
            from control_plane.database_profile import LEGACY_ENV, PROFILE_ENV
            if LEGACY_ENV.intersection(os.environ):
                raise ProviderDenied('Configured install PostgreSQL conflicts with legacy database variables.')
            dezk_env.put(os.environ, PROFILE_ENV, str(database_profile_path))
            dezk_env.put(os.environ, 'DEZK_DB_CLIENT', 'launcher')
        elif dezk_env.contains('DEZK_DB_PROFILE') or dezk_env.contains('DEZK_DB_PROFILE_FD'):
            raise ProviderDenied('A database profile requires the configured install launcher.')
        os.environ['DJANGO_SECRET_KEY'] = pinned.value('django-secret', lambda: uuid4().hex + uuid4().hex)
        # The production shape (ADR 0027): the control plane's database has
        # many writers. One database per state root on the host's server,
        # owned by a role whose password is the state root's pin; every
        # child that opens Django inherits these variables. No start uses SQLite.
        os.environ.update(steps.control_plane_database(experiment, args, pinned, report,
                                                       configured_database=configured_database))
        import django
        django.setup()
        from django.core.management import call_command
        from django.db import connection
        from tenancy.models import Organization, Membership, User
        from workspaces.models import Workspace
        from publication.desktop import enroll_desktop
        database_descriptors = ()
        if configured_database:
            from django.conf import settings as django_settings
            from control_plane.database_profile import require_migrated
            expected_database = database_selection.django(client='launcher')
            if (any(connection.settings_dict.get(name) != value for name, value in expected_database.items())
                    or str(database_selection.database_identity) != django_settings.CONTROL_PLANE_DATABASE_IDENTITY):
                raise ProviderDenied('The database profile changed during startup.')
            require_migrated(connection)
            # Registries start during model.connect, before the publisher.
            # Give those named children the existing protected source now.
            from control_plane.database_profile import descriptor_for_service
            descriptor, environment = descriptor_for_service(database_profile_path, expected=database_selection)
            experiment.cleanup_callbacks.append(lambda fd=descriptor: os.close(fd))
            dezk_env.pop('DEZK_DB_PROFILE', None)
            os.environ.update(environment)
            database_descriptors = (descriptor,)
        else:
            call_command('migrate', verbosity=0)
        # The outcomes that a fresh install's first database preparation held before the audit sink started.
        from tenancy.audit_sink import flush_pending
        flush_pending()
        # An open tree does not start on a database with a placed hold on its records.
        from tenancy.record_purges import refuse_placed_holds
        refuse_placed_holds()
        models = (Organization, User, Membership, Workspace)
        # The launch company of this world, its principals and their password.
        organization, owners, members, principal_names, password, first_admin = world.principals(
            experiment, args, tenant=tenant, pinned=pinned, models=models)
        organizations = [organization]
        from django.conf import settings as django_settings
        import world_launch
        steps.fixture_members(experiment, User, Membership, organization, password)
        world.fixture_members(experiment, args, pinned=pinned, durable=durable, organizations=organizations,
                              owners=owners, principal_names=principal_names, password=password,
                              deferrable=deferrable, models=models)
        # The world names the companies whose policy it seeds now; one with no administrator yet seeds it later.
        if getattr(args, 'hostname_egress_mode', None) is not None:
            from tenancy.hostname_policy import create_hostname_policy
            # ADR 0026 amendment 2026-10-13: under node authority each company keeps
            # its own saved mode; only a single-mode launch must match it.
            per_company = bool(getattr(args, 'node_authority', False))
            for company in world.seeded_companies(organizations):
                # A reopened root keeps its saved policy: a single-mode launch must
                # be that mode, or every guest boot fails after the start.
                saved_policy = saved_hostname_policy(company, args.hostname_egress_mode,
                                                      node_authority=per_company)
                # The world names the administrator who seeds a policy, or None when it keeps its saved one.
                administrator = world.policy_administrator(company, saved_policy, members=members,
                                                           membership_model=Membership)
                if administrator is None:
                    continue
                if saved_policy is None:
                    from tenancy.network_delta import revision_counts
                    fields = {'mode': args.hostname_egress_mode, 'company_defaults': [],
                              'company_restrictions': [], 'company_locks': [], 'team_grants': {}}
                    # The first revision widens from no policy; its counts are
                    # stored on the revision as sign-up's are (ADR 0120).
                    create_hostname_policy(administrator, **fields,
                                           delta_counts=revision_counts(company, fields))
        owner = owners[0] if owners else None
        user, member, workspace = members[0] if members else (None, None, None)
        if getattr(args, 'fixture_model', None) is not None and first_admin:
            # The installer registers the open company's model under its first administrator, the
            # company's one member, so the install makes no other member.
            experiment.fixture_model_company = (organizations[0].slug, principal_names[0])
        elif getattr(args, 'fixture_model', None) is not None:
            # ADR 0200 amendment 2026-10-21: the synthetic company's model is
            # registered by its own fixture administrator after the web shell starts.
            from fixture_model import ACTOR, provision_actor
            provision_actor(organizations[0], user_model=User, membership_model=Membership)
            experiment.fixture_model_company = (organizations[0].slug, ACTOR)
        from publication.statement import publish_platform_statement
        for company in world.seeded_companies(organizations):
            # ADR 0107 amendment of 2026-11-12: the launcher publishes the platform default, not a member.
            publish_platform_statement(company.pk, actor='world-launcher')
        def login(index=0):
            user, member, workspace = members[index]
            return enroll_desktop(fixture_login_request(user), member, workspace, uuid4().hex)
        usable = world.fixture_logins(pinned, members, durable=durable, first_admin=first_admin)
        first, second = (login(), login()) if usable else (None, None)
        # Further owners have no fixture login: their eligibility is published
        # when they sign in, and every login is a refresh per cycle.
        if durable and usable:
            private_file(pinned.directory / 'fixture-sessions', json.dumps([first.session_key, second.session_key]).encode())
        signing_key = source_root / 'signing.key'
        key = (private_key_from_raw(signing_key.read_bytes())
               if durable and signing_key.exists() else generate_private_key())
        bot_version = pinned.value('bot-version', lambda: str(uuid4()))
        model = None
        from scripts.current_leaf_database_launcher import configured_browser_launcher
        from workspaces.leaf_database_delivery import required_leaf
        browser_required = required_leaf(args, experiment.state, 'browser')
        if browser_required and not getattr(args, 'browser_tools', False):
            raise ProviderDenied('Current leaf selection conflicts with enabled features.')
        browser_launcher = configured_browser_launcher(experiment.state, service_uid=os.geteuid(), required=browser_required)
        if browser_launcher is not None and (not args.model or not getattr(args, 'browser_tools', False)):
            raise ProviderDenied('Selected browser database requires enabled browser tools.')
        if browser_launcher is None and args.model and getattr(args, 'browser_tools', False):
            # Browser review and policy evidence have no SQLite fallback.
            raise ProviderDenied('Browser tools require the browser-execution database.')
        browser_database = None
        if browser_launcher is not None:
            browser_context = browser_launcher.exec_configuration()
            browser_database = browser_context.__enter__()
            experiment.cleanup_callbacks.append(lambda context=browser_context: context.__exit__(None, None, None))
        if args.model and world.before_model(
                experiment, args, python=python, runtime=runtime, organizations=organizations, report=report,
                pinned=pinned, web_uid=service_identities.web):
            # The world ends the start before the model starts.
            report['completed'] = True
            return
        if args.model:
            # docs/editions.md: the check of the model-provider key records of a launch service; the open edition has no
            # model-provider key service. A tree with extensions without the part refuses (audit 17 P2H-7).
            from workspaces.extensions import required_launch_part
            provider_keys = required_launch_part('provider_key_check')
            if provider_keys is not None:
                provider_keys(experiment)
            from published_bot_model_fixture import LiveModelFixture
            model = LiveModelFixture(
                experiment, owner, bot_version, local_tools=args.local_tools,
                connector_tools=bool(args.web),
                guest_tools=args.guest_tools, owners=owners,
                browser_tools=getattr(args, 'browser_tools', False), browser_database=browser_database,
                ceiling=launch_selects('ceiling', args),
                # ADRs 0070, 0074, 0076: each web world serves its registered
                # keys and model selections.
                model_registry={'uid': service_identities.registry} if args.web else None,
                service_identities=service_identities)
        if model is not None:
            service_identities.check_exclusions((0, experiment.kms_uid, experiment.custody_uid,
                experiment.audit_uid, experiment.audit_sink_uid, *consumer_uids, model.account.pw_uid))
            from model_ledger_launcher import configured_model_ledger_launcher
            from host_model_gate_launcher import configured_host_gate_launcher
            from reviewer_database_launcher import configured_reviewer_database_launcher
            model.model_ledger_launcher = configured_model_ledger_launcher(
                experiment.state, runtime=runtime, python=python, service_uid=model.account.pw_uid,
                service_gid=model.account.pw_gid,supplementary_groups=(model.account.pw_gid,experiment.custody_uid))
            if model.model_ledger_launcher is None:
                # ADR 0198: a model turn has no SQLite ledger to fall back to.
                raise ProviderDenied('Model ledger PostgreSQL profile required; the model service does not start without it.')
            # The ledger launcher's hourly sweep also retires closed browser namespaces.
            model.model_ledger_launcher.browser_database=browser_database
            model.host_gate_launcher=configured_host_gate_launcher(experiment.state,service_uid=model.account.pw_uid,
                service_gid=model.account.pw_gid,supplementary_groups=(model.account.pw_gid,experiment.custody_uid))
            model.reviewer_database_launcher=configured_reviewer_database_launcher(experiment.state,runtime=runtime,python=python)
        # Consumer identities and their authority stores (snapshots, sessions,
        # leases, grants) are this run's: a new run publishes everything afresh.
        # What the content consumer keeps for the owner lives in the state root.
        steps.begin(experiment, model)
        delivery = None if model is None else delivery_log()
        if delivery is not None:
            # docs/editions.md decision 5: a launch service's content delivery records; without one the content service
            # delivers through NullAudit.
            delivery.start(experiment, consumer_uids[0], model)
        targets = {}
        incarnations = {identifier:kept_consumers[role]['incarnation'] if kept_consumers else str(uuid4())
                        for role,identifier in consumer_ids.items()}
        from workspaces.node_authority import NodeAuthorityBinding
        from workspaces.node_world_runtime import NodeWorldRuntime
        node_binding = NodeAuthorityBinding(
            pinned.value('network-node', lambda: steps.network_node() or str(uuid4())),
            tenant, str(organization.authority_epoch))
        from scripts.node_process_launcher import configured_node_process_launcher
        node_launcher=configured_node_process_launcher(experiment.state,service_uid=os.geteuid())
        from connector_demo_fixture import chain_class, uses_registry_mux
        from workspaces.service_domain import selected_domains
        domains = selected_domains(experiment)
        with node_launcher.turn() if node_launcher is not None else nullcontext(None) as node_capability:
            node_runtime = NodeWorldRuntime(experiment.state / 'network-node', experiment.root / 'run/node',
                node_binding, group=experiment.custody_uid,
                mux_socket=(experiment.root / 'run/launcher/domain.sock' if domains is not None else None),
                node_database=(None if node_capability is None else
                    dict(profile_fd=node_capability.fd, profile_sha256=node_capability.hash)),
                publisher_uid=publisher_uid,
                readers=frozenset({consumer_uids[0],
                                   *further_readers,
                                   model.account.pw_uid,
                                   # The model provider authority reads node sessions as the broker.
                                   *({service_identities.connector} if experiment.service_domains.has('broker')
                                     else set())}),
                operations=dispatch_operations(args),
                placements={role: {'id': identifier, 'incarnation': incarnations[identifier]}
                            for role, identifier in consumer_ids.items()},
                **node_runtime_options(args),
                **steps.node_options())
        experiment.private_node_runtime = node_runtime
        model.node_policy = node_runtime.model_policy
        model.node_dispatch = node_runtime.dispatch_config
        model.node_sessions = node_runtime.login_config
        from scripts.content_database_launcher import configured_content_launcher
        # ADR 0198: a root without the content pin refuses; content never runs on SQLite.
        content_database = configured_content_launcher(experiment.state, service_uid=consumer_uids[0])
        from scripts.content_database_launcher import REFUSAL, refuse_historical_content
        if not durable or model is None:
            raise ProviderDenied(REFUSAL)
        refuse_historical_content(experiment.state / 'content')
        registry_mux = uses_registry_mux(experiment, chain_class())
        launch = ConsumerLaunch(experiment=experiment, python=python, runtime=runtime,
                                public_key=key.public_key().public_bytes_raw().hex(), publisher_uid=publisher_uid,
                                model=model, durable=durable, connector_chain=bool(args.web),
                                alerts_uid=alerts_uid,
                                content_database=content_database,
                                registry_uid=service_identities.registry,
                                skill_runtime_profile=getattr(args, 'skill_runtime_profile', None),
                                registry_socket=(str(experiment.root / 'run/registry/domain.sock#endpoint-registry')
                                                 if registry_mux else None))

        def durable_content_root(name):
            # What a content consumer keeps for its tenant lives in the state
            # root, one directory per tenant.
            content_root = experiment.state / name
            if durable:
                content_root.mkdir(mode=0o700, exist_ok=True)
                experiment.own(content_root, consumer_uids[0])
            return content_root

        content_root = durable_content_root('content')

        def start_consumer(role, uid, **options):
            # Consumer names are unique per organisation; a durable database has
            # every previous run's rows, so this run's carry the run root's name.
            identifier = consumer_ids[role]
            return launch_consumer(launch, '', role, uid, identifier, incarnations[identifier],
                                   consumer_ids, content_root, node=node_runtime, **options)
        for role in consumer_ids:
            # Each other placement of the dispatch grant names the node dispatch until a consumer serves it: the
            # dispatcher and the broker always, the custody placement in this edition, which sends it no request.
            targets[role] = (start_consumer(role, consumer_uids[0]) if role == 'content' else
                             {'id': consumer_ids[role], 'socket': node_runtime.dispatch_config['socket'], 'uid': 0})
        publisher_roles = ('content',)
        for role, (uid, options) in further_starts.items():
            targets[role] = start_consumer(role, uid, **options)
        publisher_roles += tuple(further_starts)
        world.record_run(pinned, experiment, incarnations)
        # ADR 0097: the notifier starts beside the web chat, after the connector
        # chain, so it can read waiting approvals and expired credentials too.
        # ADR 0097 amendment 2026-10-12: in node mode the notifier serves every
        # company this world serves: the launch company, every company ready
        # now, and each one the provisioning loop readies later. Outside node
        # mode the content consumer serves the launch company only.
        alert_companies = (AlertCompanies.for_world(experiment.root / 'alert-companies.json', alerts_uid,
                                                    organizations, django_settings.WORLD_ID)
                           if alerts_uid is not None else None)
        alert_options = dict(web_uid=service_identities.web, content=targets['content'],
            tenants=alert_companies if alert_companies is not None else [tenant],
            origin=getattr(args, 'public_origin', ''), database_profile=getattr(args,'alert_database_profile',None))
        alerts = ({'uid': alerts_uid,
                   'start': functools.partial(start_alerts, experiment, alerts_uid, runtime=runtime, python=python,
                                              **alert_options),
                   # ADR 0068 amendment 2026-11-02: the registry domain serves the notifier.
                   'prepare': functools.partial(
                       prepare_alerts, experiment, alerts_uid,
                       socket=(str(experiment.root / 'run/registry/domain.sock#alerts')
                               if alerts_uid == service_identities.registry and registry_mux else None),
                       **alert_options)}
                  if alerts_uid is not None else None)
        if model is not None:
            model.connect(targets)
        steps.allocations_complete(experiment)
        steps.connected(node_runtime, python=python, runtime=runtime)
        connection.close()
        publisher_database = ({'database_profile_fd': int(dezk_env.require('DEZK_DB_PROFILE_FD'))}
                              if configured_database else {})
        os.chown(source_root, publisher_uid, publisher_uid if configured_database else service_identities.web)
        source_root.chmod(0o700 if configured_database else 0o2770)
        if configured_database:
            from control_plane.install_database import protect_retired_sqlite
            protect_retired_sqlite(database)
        private_file(source_root / 'signing.key', key.private_bytes_raw(), publisher_uid)
        steps.publication_ready(experiment, python, runtime, publisher_database, database_descriptors)
        from workspaces.service_domain import selected_domains
        domains = selected_domains(experiment)
        # Resolved before the publication record service starts.
        added_settings = publisher_settings(experiment)
        publisher_records = required_launch_part('publisher_records')
        if domains is not None and domains.has('audit') and publisher_records is not None:
            audit_dir = experiment.root / 'run' / 'audit'
            audit_dir.mkdir(mode=0o750, parents=True, exist_ok=True)
            os.chown(audit_dir, experiment.audit_uid, experiment.custody_uid)
            audit_socket = str(audit_dir / 'domain.sock#publication-audit')
        else:
            audit_dir = experiment.root / 'run' / 'publication-audit'
            audit_dir.mkdir(mode=0o750)
            os.chown(audit_dir, experiment.audit_uid, experiment.custody_uid)
            audit_socket = str(audit_dir / 'audit.sock')
        if publisher_records is None:
            # docs/editions.md decision 5: no launch service gives a publication audit service; the publisher reaches
            # NullAudit at its socket.
            from workspaces.edition import serve_null_audit
            experiment.null_publication_audit = serve_null_audit(audit_socket, uid=experiment.audit_uid, gid=experiment.custody_uid)
        else:
            experiment.processes['publication-audit'] = publisher_records(experiment, audit_socket,
                                                                          writer_uid=publisher_uid)
        wait_for(lambda: rpc(audit_socket, {'action': 'ping'}))
        experiment.publication_audit_socket = audit_socket
        config = {**publisher_database, 'tenant': tenant, 'private_key': str(source_root / 'signing.key'),
                  **added_settings,
                  'issuer_incarnation': str(uuid4()), 'audit_socket': audit_socket, 'targets': targets,
                  # ADR 0107: the node-mode publisher also serves this world's ready companies.
                  'world': django_settings.WORLD_ID}
        # The ready marker of the publisher's first complete cycle, when the world waits for it.
        publisher_ready = world.publisher_starting(experiment, publisher_uid)
        if publisher_ready is not None:
            config['ready'] = str(publisher_ready)
        if getattr(args, 'skill_runtime_profile', None):
            config['skill_catalog_profile'] = args.skill_runtime_profile
        node_socket = str(source_root / 'node.sock')
        config.update(node_publisher_configuration(node_runtime, targets=targets, socket=node_socket,
            audit_uid=experiment.audit_uid, roles=publisher_roles,
            operations=lambda: (*dispatch_operations(args), *diagnostic_operations(args))))
        path = experiment.root / 'publisher.json'
        private_file(path, json.dumps(config).encode())
        with service_log(experiment.root / 'publisher.log') as log:
            experiment.processes['publisher'] = subprocess.Popen([python, 'scripts/content_publisher.py',
                '--config', str(path), '--uid', str(publisher_uid), '--gid', str(experiment.custody_uid)],
                cwd=runtime, stdout=log, stderr=log, pass_fds=database_descriptors,
                env={**os.environ, **publisher_assistant_environment(args), **publisher_expiry_environment(experiment, args),
                     **steps_of(experiment).fixture_environment(experiment, 'publication')})
        source = node_runtime.source
        digest = None if first is None else first.pk
        if publisher_ready is not None:
            wait_for(publisher_ready.stat, timeout=25)
        if model is not None:
            from publication.services import LeaseDenied
            from publication.statement import pin_company_statement
            def pin(company):
                try:
                    return pin_company_statement(company.pk)
                except LeaseDenied as exc:
                    raise ProviderDenied('Published company statement unavailable.') from exc
            model.configure_company_statements(
                {str(company.pk): wait_for(lambda company=company: pin(company), timeout=25)
                 for company in world.statement_companies(organizations, owners,
                                                          lambda pk: Organization.objects.get(pk=pk))},
                signing_key=key,
                issuer_incarnation=pinned.value('statement-issuer', lambda: str(uuid4())))
            # Each admission re-pins the published statement, so a new
            # version reaches the next turn without a restart (2026-10-02).
            # A launch company pins directly; ADR 0107: a company that
            # became ready while the world runs resolves through the world.
            launch_companies = {str(company.pk): company for company in organizations}

            def resolve_statement(tenant):
                company = launch_companies.get(tenant)
                if company is not None:
                    return wait_for(lambda: pin(company), timeout=25)
                return world_launch.company_statement(
                    tenant, django_settings.WORLD_ID, wait=lambda pin: wait_for(pin, timeout=25))
            model.statement_resolver = resolve_statement
        hostname_egress = None
        observation_profile_fd = None
        if getattr(args, 'observation_database_profile', None) is not None:
            if getattr(args, 'hostname_egress_mode', None) is None:
                raise ProviderDenied('Observation PostgreSQL requires the hostname egress world.')
            from workspaces.network_observation_database import observation_descriptor_for_service
            observation_profile_fd = observation_descriptor_for_service(args.observation_database_profile)
            experiment.cleanup_callbacks.append(lambda fd=observation_profile_fd: os.close(fd))
        hostname_parent = None  # the window archive source of the egress world, when it runs
        if getattr(args, 'hostname_egress_mode', None) is not None:
            from workspaces.connector_proxy_stream import ROUTE_PROXY_SOCKET
            from workspaces.hostname_egress_world import build_hostname_egress
            from scripts.hostname_state_launcher import configured_hostname_launcher
            hostname_launcher = configured_hostname_launcher(experiment.state / 'pins/hostname-state-component.json',
                world_root=experiment.state / 'hostname-egress')
            hostname_parent = None
            if hostname_launcher is not None:
                hostname_context = hostname_launcher.serving()
                hostname_parent = hostname_context.__enter__()
                experiment.cleanup_callbacks.append(lambda context=hostname_context: context.__exit__(None, None, None))
            hostname_egress = build_hostname_egress(
                experiment.state / 'hostname-egress', mode=args.hostname_egress_mode,
                policy_source=hostname_policy_source(node_runtime, args.hostname_egress_mode),
                resolver_endpoints=args.hostname_egress_resolver or None,
                observation_profile_fd=observation_profile_fd,
                # ADR 0230: every generation gateway binds to the connector route proxy.
                connector_proxy=(str(experiment.root / ROUTE_PROXY_SOCKET) if getattr(args, 'web', False) else None),
                **({} if hostname_parent is None else dict(records_parent=hostname_parent, enroll=True)))
            # ADR 0120 observe mode: the report service over the world's node
            # store, read by the web account; its settings reach Django below.
            from chat_runtime import start_network_observation
            experiment.network_observation = start_network_observation(
                experiment, python, runtime, experiment.state / 'hostname-egress', service_identities.web,
                profile_fd=observation_profile_fd)
            hostname_egress = network_owner_for_world(node_runtime, hostname_egress,
                socket=node_socket, publisher_uid=publisher_uid)
            node_network_controller = hostname_egress
            # The publisher can need several cycles to establish its first
            # complete document after a many-company restart.  Keep the
            # bounded wait and report the final trusted refusal if it
            # expires; the generic wait_for error hid the failing stage.
            network_refusal = None
            # Readiness timed out with no refusal printed on eleven of
            # fifteen restarts (iterations 326-343, 2026-09-27), so each
            # attempt's duration and refusal are counted and reported.
            attempts = {'count': 0, 'longest': 0.0, 'refusals': {}}
            def start_network():
                nonlocal network_refusal
                attempts['count'] += 1
                started = time.monotonic()
                try:
                    return hostname_egress.run()
                except BaseException as exc:
                    key = f'{type(exc).__name__}: {str(exc)[:160]}'
                    attempts['refusals'][key] = attempts['refusals'].get(key, 0) + 1
                    if isinstance(exc, (ProviderDenied, OSError)):
                        network_refusal = exc
                    raise
                finally:
                    attempts['longest'] = max(attempts['longest'], time.monotonic() - started)
            network_started = time.monotonic()
            try:
                wait_for(start_network, timeout=60)
            except RuntimeError:
                if network_refusal is not None:
                    print(f'Node network readiness refused: {type(network_refusal).__name__}: '
                          f'{network_refusal}', file=sys.stderr, flush=True)
                raise
            finally:
                # stderr reaches the unit's journal; this runtime's stdout does not.
                print(f'Node network readiness: {attempts["count"]} attempts in '
                      f'{time.monotonic() - network_started:.1f}s, longest {attempts["longest"]:.1f}s, '
                      f'refusals {attempts["refusals"]}', file=sys.stderr, flush=True)

        if digest is not None:
            wait_for(lambda: source.session(digest), timeout=25)
        # ADR 0107: companies ready in this world are attached to its node, and
        # the provisioning loop attaches each company as it becomes ready.
        attach = attach_retry = None
        if node_network_controller is not None:
            launch_tenants = {str(company.pk) for company in organizations}

            def attach(organization_id):
                if str(organization_id) in launch_tenants:
                    return None
                return world.attach(organization_id, lambda: world_launch.attach_company(
                    node_runtime, node_network_controller, node_socket, publisher_uid, organization_id))
            # A company that fails to attach is retried while the world runs.
            attach_retry = world_launch.AttachRetry(django_settings.WORLD_ID, attach)
            world_launch.attach_ready(django_settings.WORLD_ID, attach, attach_retry)
        def on_ready(organization_id):
            try:
                if attach_retry is not None:
                    attach_retry.run(organization_id)
            finally:
                # The notifier serves the company even when its attach failed:
                # the content service refuses a company its node does not hold.
                if alert_companies is not None:
                    alert_companies.add(organization_id)
        provision_stop, provision_thread = world_launch.start(
            experiment, django_settings.WORLD_ID,
            on_ready=on_ready if attach is not None or alert_companies is not None else None, retry=attach_retry)
        def stop_provisioner():
            provision_stop.set()
            provision_thread.join(timeout=10)
        experiment.cleanup_callbacks.append(stop_provisioner)
        # The further options of the computer stores (``HostSteps.store_options``).
        store_options = steps.store_options(experiment)
        # docs/editions.md decisions 2b, 2e and 4: the computers of a launch service (part ``computers``), or the computers of
        # this host: disk keys in a private host directory, the image's own skills and the declared density.
        # Audit 17 (P2H-7): the host computers only in an open tree; a tree with extensions without the part
        # refuses.
        from workspaces.extensions import required_launch_part
        computers = required_launch_part('computers')
        computers = HostComputers() if computers is None else computers()
        workspace_keys, custody_socket = computers.keys(experiment)
        backend = DesktopBackend(experiment.state / 'provider', args.desktop_artifacts,
                                 workspace_keys,
                                 experiment.audit_config['socket'],
                                 resource_profile=args.desktop_resource_profile,
                                 host_memory_reserve_gib=args.host_memory_reserve_gib,
                                 disk_root=args.guest_disk_root,
                                 require_disk_writeback_isolation=
                                 args.require_guest_disk_writeback_isolation,
                                 hostname_egress=hostname_egress)
        # docs/editions.md: the recovery of a restart that a launch service selects, or None.
        backend.restart_recovery = backend_recovery(args)
        world.prepare_backend(backend, computers, experiment=experiment, model=model, targets=targets,
                              service_identities=service_identities, report=report, organizations=organizations)
        report['desktop_resources'] = {
            'profile': backend.resource_profile,
            'guest_memory_mib': RESOURCE_PROFILES[backend.resource_profile]['guest_mib'],
            'guest_vcpus': RESOURCE_PROFILES[backend.resource_profile]['vcpus'],
            'host_limits': backend.resource_limits(),
            'compact_memory_profile': backend.resource_profile == 'compact',
            'guest_disk_writeback': backend.disk_writeback_profile,
            'guest_disk_writeback_performance_measured': False}
        from workspaces.firecracker import open_store
        store = open_store(backend.root, backend, **store_options)
        computers.bind(backend, store)
        from workspaces.controller_selection import select_controller_source
        experiment.controller_source = select_controller_source(
            backend.root / 'admission.db', getattr(args, 'controller_database_profile', None))
        store.controller_source = experiment.controller_source
        experiment.cleanup_callbacks.append(experiment.controller_source.close)
        # The further steps of the start once its store opens (``HostSteps``): every computer is on this host.
        skipped = steps.store_opened(experiment, backend, store)
        prepare_owner_workspaces(pinned, store, backend, owners, principal_names, deferrable, skipped)
        steps.computers_prepared(experiment, store, backend, report, key=key, owners=owners, skipped=skipped,
                                 workspace_keys=workspace_keys, node_runtime=node_runtime, model=model,
                                 hostname_parent=hostname_parent, log_name=__name__)
        if args.web_renewable:
            durable_json(backend.root / 'renewal-config.json', {
                'node_sessions': node_runtime.login_config,
                'supervisor_ids': {str(each.workspace): str(uuid4()) for each in owners}})
        from demo_boot import boot_initial_desktop
        # Start mode publishes authority before any guest boot. First use goes
        # through ordinary admission; qualification still explicitly boots.
        if getattr(args, 'demo_start_only', False):
            state = store.inspect(owner)
        else:
            state = boot_initial_desktop(store, owner)
            generations.append(state)
        adapter = GatewayBackend(
            backend.root, args.desktop_artifacts, computers.adapter_keys(workspace_keys, custody_socket),
            experiment.audit_config['socket'], disk_root=args.guest_disk_root,
            require_disk_writeback_isolation=args.require_guest_disk_writeback_isolation,
            **store_options)
        steps.gateway_opened(experiment, adapter, store)
        admission_path = backend.root / 'admission.db'
        # Every world serves the web chat; parsing refuses the retired non-web handoff.
        from chat_runtime import exercise_chat
        exercise_chat(experiment=experiment, owner=owner, backend=backend, store=store, adapter=adapter,
            model=model, source=source, targets=targets, key=key, admission_path=admission_path,
            generations=generations, publisher_uid=publisher_uid, database=database,
            service_identities=service_identities,
            password=password, report=report, owners=owners,
            principal_owners=owners, principal_names=principal_names,
            alerts=alerts,
            # An owner admitted at runtime on a reopened state root may
            # have a generation the previous run left running (ADR 0059).
            recover_owner=lambda each: pinned.recover_workspace(store, backend, each, shared=False))
        report['completed'] = True
    finally:
        from workspaces.edition import EditionRefused
        cleanup_errors = []
        cleanup_refusal = None
        original_primary = sys.exc_info()[1]
        # A launch service can watch the stop of the start (part ``launch_watch``).
        watch = launch_watch(args)
        if watch is not None:
            watch.stopping(experiment, store, backend)
        # The services that a launch service still holds at the stop stay running (``HostSteps.stopping``).
        held = steps.stopping(experiment, owners, report, cleanup_errors)
        steps.stop_computers(store, owners or ([owner] if store is not None else []), held=held,
                             experiment=experiment, errors=cleanup_errors)
        if backend is not None:
            for generation in generations:
                try:
                    backend.fence(generation)
                except Exception as exc:
                    cleanup_errors.append(type(exc).__name__ + ':' + str(exc)[:80])
        if node_network_controller is not None and held is None:
            try:
                node_network_controller.close()
            except Exception as exc:
                cleanup_errors.append(type(exc).__name__ + ':node-network-close')
        if node_runtime is not None and held is None:
            try:
                node_runtime.close()
            except Exception as exc:
                cleanup_errors.append(type(exc).__name__ + ':node-authority-close')
        try:
            # docs/editions.md (amendment of 2026-11-26): the work of each launch service at a stop, in its order.
            from workspaces.extensions import launch_phase
            for finish in launch_phase('finish'):
                finish(experiment, report, cleanup_errors)
        except Exception as exc:
            cleanup_errors.append(type(exc).__name__ + ':' + str(exc)[:80])
        if held is None:
            try:
                experiment.cleanup()
            except Exception as exc:
                if isinstance(exc, EditionRefused):
                    cleanup_refusal = exc
                cleanup_errors.append(type(exc).__name__ + ':' + str(exc)[:80])
            steps.fixture_cleaned(experiment, cleanup_errors)
        else:
            cleanup_errors.append(held)
        steps_of(experiment).fixture_report(experiment, report)
        if watch is not None:
            watch.stopped(experiment, cleanup_errors, original_primary)
        report['cleanup_completed'] = not cleanup_errors
        if cleanup_errors:
            report.update(completed=False, cleanup_errors=cleanup_errors)
        durable_json(experiment.root / 'published-bot-handoff-report.json', report)
        print(json.dumps(report, sort_keys=True))
        if cleanup_refusal is not None:
            raise cleanup_refusal
        if cleanup_errors:
            if isinstance(original_primary, EditionRefused):
                original_primary.add_note('The launcher cleanup also failed. Inspect its private report.')
                raise original_primary
            raise RuntimeError('Bot handoff cleanup failed; inspect the private report.')



@dataclass(frozen=True)
class ConsumerLaunch:
    """What every bot authority consumer of one world is started with."""
    experiment: object
    python: str
    runtime: Path
    public_key: str
    publisher_uid: int
    model: object
    durable: bool
    connector_chain: bool
    alerts_uid: int | None
    skill_runtime_profile: str | None = None
    registry_uid: int | None = None
    content_database: object | None = None
    registry_socket: str | None = None


def consumer_config(launch, role, identifier, incarnation, identities, directory, socket, content_root, node=None,
                    effects=None):
    """One consumer's configuration. Both tenants' consumers are built here, so
    the second tenant's carry the same effects and durable root. ``effects`` are given in place of the
    model's."""
    registry_uid = launch.publisher_uid if launch.registry_uid is None else launch.registry_uid
    config = {'database': str(directory / 'authority.db'), 'consumer_id': identifier,
              'incarnation': incarnation, 'public_key': launch.public_key,
              'publisher_uid': launch.publisher_uid, 'controller_uid': 0, 'role': role, 'socket': socket}
    model = launch.model
    if model is not None:
        config.update(reader_uid=model.account.pw_uid,
                      effects=(model.effects(role, content_root if launch.durable else directory, identities)
                               if effects is None else effects))
        # docs/editions.md: only an edition that relays turn outcomes gives the effects of the relay.
        from workspaces.extensions import provided
        if role == 'content' and config['effects'] is not None and getattr(getattr(launch.experiment, 'args', None), 'web', False):
            relay = provided('outcome_relay')
            if relay is not None:
                config['effects'].update(relay.content_effects(launch.experiment.root))
        if role == 'content' and launch.skill_runtime_profile and config['effects'] is not None:
            registry_endpoint = launch.registry_socket or str(launch.experiment.root / 'run/connector/endpoint-registry/registry.sock')
            config['effects']['skill_runtime_profile'] = launch.skill_runtime_profile
            config['effects']['catalog_authoring'] = {
                'registry': registry_endpoint,
                'registry_uid': registry_uid}
        if role == 'content' and launch.connector_chain and config['effects'] is not None:
            # ADR 0092: the company's skill library reaches the run through
            # the connector chain's endpoint registry, at its fixed socket.
            registry_endpoint = launch.registry_socket or str(launch.experiment.root / 'run/connector/endpoint-registry/registry.sock')
            config['effects']['company_skills'] = {
                'registry': registry_endpoint,
                'registry_uid': registry_uid}
            # ADR 0120: the same registry records a bot's egress access
            # request; without the connector chain the tools are not offered.
            config['effects']['egress_requests'] = {
                'registry': registry_endpoint,
                'registry_uid': registry_uid}
        if role == 'content' and launch.alerts_uid is not None and config['effects'] is not None:
            config['effects']['alerts_uid'] = launch.alerts_uid
    if node is not None:
        config = node.effect_config(config)
    return config


def consumer_target(root, prefix, role, uid, identifier, *, socket=None):
    return {'id': identifier, 'socket': socket or str(root / 'run' / (prefix + 'bot-' + role) / 'authority.sock'), 'uid': uid}


def _bot_custody_mux_socket(experiment, prefix, instance):
    if instance is None or instance[0] != 'custody':
        return None
    steps = getattr(experiment, 'start_steps', None)
    separate = getattr(steps, 'separate_custody_consumer', None)
    if callable(separate) and separate():
        return None
    from workspaces.service_domain import selected_domains
    domains = selected_domains(experiment)
    if domains is None or not domains.has('custody'):
        return None
    from workspaces.service_rpc import split_endpoint
    target = str(experiment.root / f'run/custody/domain.sock#{prefix}bot-custody')
    split_endpoint(target)
    return target


def plan_further_consumers(further, experiment, consumer_uids, consumer_ids):
    """Check the extension's readers and destinations using the reserved identities, before any consumer starts.
    A planning callback gives the extension the same target as a start but records only the requested launch."""
    from collections.abc import Collection, Mapping
    from workspaces.edition import EditionRefused
    from workspaces.service_domain import consumer_entry, selected_domains
    if further is None:
        return frozenset(), {}
    refusal = 'The further_consumers launch part returned an invalid consumer plan.'
    # Content has its own consumer. The dispatcher and broker stay bound to the node's dispatch socket.
    reserved = {role: uid for role, uid in zip(consumer_ids, consumer_uids, strict=True)
                if role not in ('content', 'dispatcher', 'broker')}
    domains = selected_domains(experiment)
    expected, owner_uids, domain_uids, domain_entries = {}, {}, {}, {}
    for role, uid in reserved.items():
        # The placement's process may run separately, but its effect caller remains the run's host-owned service.
        owner = getattr(experiment, role + '_uid', None)
        if type(owner) is not int or owner <= 0:
            raise EditionRefused(refusal)
        owner_uids[role] = owner
        if domains is not None and domains.has(role):
            entry = consumer_entry(role)
            declared = getattr(further, 'DOMAIN_ENTRY', None)
            if domains.hosts[role].uid != owner or type(declared) is not str or declared != entry:
                raise EditionRefused(refusal)
            domain_entries[role] = entry
            domain_uids[role] = owner
        try:
            selected = further.uid(experiment, uid)
        except TypeError as exc:
            raise EditionRefused(refusal) from exc
        if type(selected) is not int or selected <= 0 or selected not in (uid, domain_uids.get(role)):
            raise EditionRefused(refusal)
        expected[role] = selected
    try:
        readers = further.readers(experiment, consumer_uids)
        if not isinstance(readers, Collection) or isinstance(readers, (str, bytes, Mapping)):
            raise EditionRefused(refusal)
        reader_ids = tuple(readers)
    except TypeError as exc:
        raise EditionRefused(refusal) from exc
    if any(type(uid) is not int for uid in reader_ids) or frozenset(reader_ids) != frozenset(expected.values()):
        raise EditionRefused(refusal)
    starts, targets = {}, {}

    def plan(role, uid, *, effects=None, instance=None):
        if (type(role) is not str or role not in reserved or role in starts or type(uid) is not int or uid != expected[role]
                or not isinstance(effects, Mapping) or set(effects) != {'caller_uid'}
                or type(effects['caller_uid']) is not int or effects['caller_uid'] != owner_uids[role]
                or (instance is None and uid != reserved[role])
                or (instance is not None and (type(instance) is not tuple or len(instance) != 2
                    or any(type(item) is not str or not item for item in instance)
                    or instance != (role, domain_entries.get(role)) or uid != domain_uids.get(role)))):
            raise EditionRefused(refusal)
        socket = _bot_custody_mux_socket(experiment, '', instance)
        starts[role] = uid, {'effects': {'caller_uid': owner_uids[role]}, 'instance': instance}
        # Only validates the launch contract; runtime callers use launch_consumer()'s returned targets.
        targets[role] = consumer_target(experiment.root, '', role, uid, consumer_ids[role], socket=socket)
        return targets[role].copy()

    try:
        result = further.start(experiment, consumer_uids, plan)
    except TypeError as exc:
        raise EditionRefused(refusal) from exc
    if (not isinstance(result, Mapping) or result.keys() != reserved.keys() or starts.keys() != reserved.keys()
            or any(type(role) is not str or not isinstance(target, Mapping) or target != targets[role]
                   or any(type(target[key]) is not type(value) for key, value in targets[role].items())
                   for role, target in result.items())):
        raise EditionRefused(refusal)
    return frozenset(reader_ids), starts


def launch_consumer(launch, prefix, role, uid, identifier, incarnation, identities, content_root, node=None,
                    effects=None, instance=None):
    """Start one bot authority consumer under `uid` and return its target. ``effects`` are the effects of its
    configuration in place of the model's; ``instance`` is the ``(domain, entry)`` that serves it as an instance of
    a domain process of the launcher, when the launcher has its domain table and the consumer takes no
    descriptors."""
    experiment = launch.experiment
    directory = experiment.root / (prefix + 'bot-' + role)
    from workspaces.service_domain import selected_domains
    domains = selected_domains(experiment)
    mux_socket = _bot_custody_mux_socket(experiment, prefix, instance)
    target = consumer_target(experiment.root, prefix, role, uid, identifier, socket=mux_socket)
    sockets = socket_file(target['socket']).parent
    config = consumer_config(launch, role, identifier, incarnation, identities, directory, target['socket'],
                             content_root, node=node, effects=effects)
    steps = steps_of(experiment)
    with ExitStack() as capability_scope:
        descriptors = []
        if role == 'content' and launch.content_database is not None:
            from scripts.content_database_launcher import REFUSAL, refuse_historical_content
            effects = config.get('effects')
            if (not launch.durable or type(effects) is not dict
                    or effects.get('content_root') != str(content_root)
                    or 'content_database' in effects):
                raise ProviderDenied(REFUSAL)
            refuse_historical_content(content_root)
            content = capability_scope.enter_context(launch.content_database.exec_configuration())
            from workspaces.runtime_postgresql_profile import protect_service_profile
            try:
                protect_service_profile(content)
            except (OSError, ValueError, TypeError):
                raise ProviderDenied(REFUSAL) from None
            effects['content_database'] = content
            descriptors.append(content['profile_fd'])
        descriptors.extend(steps.consumer_descriptors(launch, config, role, uid, capability_scope))
        use_mux = mux_socket is not None and not descriptors
        if descriptors and mux_socket is not None:
            # Inherited descriptors require a dedicated subprocess and standalone authority socket.
            target = consumer_target(experiment.root, prefix, role, uid, identifier, socket=None)
            config['socket'] = target['socket']
            sockets = socket_file(target['socket']).parent
        # ADR 0279: the content service's own interpreter. Its environment holds the C build of
        # psycopg 3.3.8, which keeps the GIL off (amendment of 2026-11-11).
        content_python = Path(launch.runtime) / '.venv-content/bin/python'
        content_python = content_python if role == 'content' and content_python.is_file() else None
        threads = dezk_env.get('DEZK_CONTENT_THREADS', environ=os.environ)
        if content_python is not None and threads is not None and type(config.get('effects')) is dict:
            # Only a content environment runs more than the 8 threads of ADR 0056: each takes one of 32 slots.
            from workspaces.runtime_postgresql_primitives import CONTENT_CONNECTION_SLOTS
            if not threads.isdecimal() or not 8 <= int(threads) <= CONTENT_CONNECTION_SLOTS - 4:
                raise ProviderDenied('The content thread count is unavailable.')
            config['effects']['threads'] = int(threads)
        directory.mkdir(mode=0o700)
        os.chown(directory, uid, uid)
        sockets.mkdir(mode=0o750, exist_ok=use_mux)
        os.chown(sockets, uid, experiment.custody_uid)
        path = experiment.root / (prefix + role + '.json')
        private_file(path, json.dumps(config).encode())
        process_name = prefix + 'bot-' + role
        if instance is not None and domains is not None and not descriptors:
            # An instance of a domain process, with the same socket and checks.
            experiment.processes[process_name] = domains.start(*instance, (config, uid, experiment.custody_uid, True))
        else:
            python, environment = launch.python, defer_environment(getattr(experiment, 'args', None))
            if content_python is not None:
                python = str(content_python)
            with service_log(experiment.root / (process_name + '.log')) as log:
                experiment.processes[process_name] = subprocess.Popen(
                    [python, '-m', 'workspaces.bot_authority_service', '--config', str(path),
                     '--uid', str(uid), '--gid', str(experiment.custody_uid), '--initialize'],
                    **({'pass_fds':tuple(dict.fromkeys(descriptors))} if descriptors else {}),
                    **({'env': {**os.environ, **environment}} if environment else {}),
                    cwd=launch.runtime, stdout=log, stderr=log)
    wait_for(lambda: require_endpoint_ready(target['socket']))
    return target


class AlertCompanies:
    """The companies the alert notifier serves (ADR 0097, amendment 2026-10-12).

    Only the launcher builds it, from the world assignments it reads: the
    launch company, every company ready at start, and each company the
    provisioning loop readies while the world runs. It only grows. Once the
    notifier starts, each change replaces its private set file atomically."""

    def __init__(self, path, uid, tenants):
        self.path, self.uid, self.started = Path(path), uid, False
        self.lock = threading.Lock()
        self.tenants = list(dict.fromkeys(str(UUID(str(tenant))) for tenant in tenants))

    @classmethod
    def for_world(cls, path, uid, organizations, world_id):
        """The launch companies, then every company ready in this world now,
        the same set a restart recovers members of (ADR 0107)."""
        import world_launch
        return cls(path, uid, [company.pk for company in (
            *organizations, *world_launch.ready_organizations(world_id, exclude=organizations))])

    def __iter__(self):
        with self.lock:
            return iter(list(self.tenants))

    def add(self, organization_id):
        tenant = str(UUID(str(organization_id)))
        with self.lock:
            if tenant in self.tenants:
                return
            self.tenants.append(tenant)
            if self.started:
                self._write()

    def start(self):
        """Write the set as the notifier starts; return the companies it holds."""
        with self.lock:
            self.started = True
            self._write()
            return list(self.tenants)

    def _write(self):
        replace_private_file(self.path, json.dumps({'tenants': self.tenants}).encode(), self.uid)


def start_alerts(experiment, alerts_uid, *, runtime, python, web_uid, content, tenants, origin='', connectors=(), database_profile=None):
    """Start the alert notifier (ADR 0097) under its own uid; return Django's environment.

    Its private root holds subscriptions and its VAPID key and lives under the
    state root, so both survive a restart. It reads finished turns from the
    content service and serves Django over a socket in the custody group.
    ``tenants`` is a list, or the launcher's ``AlertCompanies`` in node mode."""
    config, descriptor, environment = prepare_alerts(
        experiment, alerts_uid, web_uid=web_uid, content=content, tenants=tenants, origin=origin,
        connectors=connectors, database_profile=database_profile)
    path = experiment.root / 'alert-notifier.json'
    # The notifier reads its configuration after it starts as its own uid.
    private_file(path, json.dumps(config).encode(), alerts_uid)
    with service_log(experiment.root / 'alert-notifier.log') as log:
        experiment.processes['alert-notifier'] = subprocess.Popen(
            [python, '-m', 'workspaces.alert_notifier', '--config', str(path)],
            user=alerts_uid, group=experiment.custody_uid, extra_groups=(), umask=0o077,
            cwd=runtime, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True,
            pass_fds=(() if descriptor is None else (descriptor,)))
    wait_for(Path(config['socket']).stat)
    return environment


def prepare_alerts(experiment, alerts_uid, *, web_uid, content, tenants, origin='', connectors=(),
                   database_profile=None, socket=None, **_unused):
    """The alert notifier's configuration, its database descriptor (or None), and Django's environment.

    ADR 0068 amendment 2026-11-02: with the domain table, the registry domain process
    serves the notifier under the registry account; ``start_alerts`` keeps its own process
    otherwise. The launcher hands the state root and the budget of the selected alert database
    to the notifier's account at each start, as it hands every service its state."""
    root = experiment.state / 'alerts'
    root.mkdir(mode=0o700, exist_ok=True)
    experiment.own(root, alerts_uid)
    root.chmod(0o700)
    own_alert_budget(experiment.state, alerts_uid)
    from workspaces.alert_selection import check_alert_launch, read_launch
    from workspaces.alert_database import alert_descriptor_for_service
    selected_profile = check_alert_launch(experiment.state, database_profile)
    descriptor = None
    if selected_profile is not None:
        descriptor = alert_descriptor_for_service(selected_profile, expected_uid=alerts_uid)
        experiment.cleanup_callbacks.append(lambda fd=descriptor: os.close(fd))
    if socket is None:
        run = experiment.root / 'run' / 'alerts'
        run.mkdir(mode=0o750)
        os.chown(run, alerts_uid, experiment.custody_uid)
        endpoint = str(run / 'alerts.sock')
    else:
        run = socket_file(socket).parent
        if not run.exists():
            run.mkdir(mode=0o750, parents=True)
            os.chown(run, alerts_uid, experiment.custody_uid)
        endpoint = str(socket)
    config = {'root': str(root), 'socket': endpoint,
              # RFC 8292: push services may contact the sender here; an operator
              # address or the public origin, never a member's.
              'contact': os.environ.get('ALERT_CONTACT') or (origin if origin.startswith('https://')
                                                             else 'mailto:operator@example.invalid'),
              'web_uid': web_uid, 'content': {'socket': content['socket'], 'uid': content['uid']},
              'tenants': tenants.start() if isinstance(tenants, AlertCompanies) else list(tenants),
              'gid': experiment.custody_uid, 'interval': 5, 'connectors': list(connectors)}
    if descriptor is not None:
        config.update(database_profile_fd=descriptor, database_selection_sha256=read_launch(experiment.state)['selection_sha256'])
    if isinstance(tenants, AlertCompanies):
        config['companies'] = str(tenants.path)
    return config, descriptor, {'ALERT_NOTIFIER_SOCKET': config['socket'], 'ALERT_NOTIFIER_UID': str(alerts_uid)}


def own_alert_budget(state, alerts_uid):
    """Give the budget directory of the selected alert database to the notifier's account.

    The selection pins the directory's device and inode, not its owner, and the notifier
    requires its own account to own it. Only the directory and its slot files change."""
    import stat
    from workspaces.alert_selection import read_launch
    pin = Path(state) / 'pins' / 'alert-database.json'
    if not pin.exists():
        return
    profile = Path(read_launch(state)['profile_path'])
    info = profile.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ProviderDenied('The alert database profile is not a private root file.')
    budget = Path(json.loads(profile.read_text())['budget_directory'])
    from scripts.current_database_preparation import budget_directory_allowed
    if not budget_directory_allowed(state, budget) or not budget.is_dir():
        raise ProviderDenied('The alert database profile names an unexpected budget directory.')
    for path in (*sorted(budget.iterdir()), budget):
        entry = path.lstat()
        if not (stat.S_ISREG(entry.st_mode) or stat.S_ISDIR(entry.st_mode)) or stat.S_ISREG(entry.st_mode) and entry.st_nlink != 1:
            raise ProviderDenied('The alert database budget holds an unexpected entry.')
        if entry.st_uid != alerts_uid:
            os.chown(path, alerts_uid, alerts_uid, follow_symlinks=False)


def apply_profile(parser, args, demo_mode):
    """An interactive demo starts with every product feature unless one is
    turned off; qualification starts with only what it names. A launch service
    adds the features of its own options after this (the ``compose`` phase).
    The ceiling of a launch service keeps its own declared, narrower launch. The dev world (start with the full
    profile, node authority and a separate state root) is selected by
    :func:`select_dev_composition` instead."""
    args.profile = args.profile or ('full' if starts(demo_mode) else 'minimal')
    full = args.profile == 'full' and not launch_selects('ceiling', args)
    defaulted = {name for name in FULL_PROFILE_FEATURES if getattr(args, name) is None}
    for name in defaulted:
        setattr(args, name, full)
    if full and args.node_authority and args.hostname_egress_mode is None:
        args.hostname_egress_mode = FULL_PROFILE_EGRESS[0]
        if not args.hostname_egress_resolver:
            args.hostname_egress_resolver = [list(item) for item in FULL_PROFILE_EGRESS[1]]


def defer_environment(args):
    """ADR 0243 section 9: every agent starts its computer at the first guest tool, on every
    launch that does not turn this off."""
    return {'DEZK_DEFER_DEFAULT': '1'} if getattr(args, 'defer_default', False) is True else {}


def publisher_expiry_environment(experiment, args):
    """The edge socket on which the publication cycle ends an expired public app link, where one is served."""
    from chat_runtime import app_expiry_socket
    path = app_expiry_socket(experiment.root, args.edition)
    return {} if path is None else {'APP_EXPIRY_SOCKET': str(path)}


def publisher_settings(experiment):
    """The settings that a launch service adds to the publisher's configuration (its part ``publisher_settings``,
    docs/editions.md); the open publisher has none. A commercial tree refuses (``EditionRefused``) a missing part, or
    one that gives no mapping, so it never starts the publisher with the open configuration."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import required_launch_part
    part = required_launch_part('publisher_settings')
    if part is None:
        return {}
    settings = part(experiment)
    if type(settings) is not dict:
        raise EditionRefused('The publisher settings part is malformed.')
    return settings


def publisher_assistant_environment(args):
    """ADR 0209: the publisher builds the node document, which names each member's assistant
    kinds, so it reads the same two settings as the website."""
    admin = getattr(args, 'admin_assistant', False) is True
    bots = admin and getattr(args, 'assistant_bots', False) is True
    return {'ADMIN_ASSISTANT_ENABLED': '1' if admin else '0', 'ASSISTANT_BOTS_ENABLED': '1' if bots else '0'}


def select_dev_composition(parser, args):
    """ADR 0211: build the dev world's closed composition from the operator's
    explicit choices and write the launcher attributes it owns. A refused
    selection stops the launcher before any lock, process or store is touched."""
    # docs/editions.md: the parsed options, so that each launch service reads its own for the features that it adds.
    requested = dict(vars(args))
    try:
        composition = dev_composition(requested, os.environ)
    except CompositionRefused as exc:
        parser.error(str(exc))
    vars(args).update(composition.launcher_values())
    args.composition = composition
    return composition


def uid_range(text):
    """The inclusive uid range ``LOW-HIGH`` of ``--private-uid-exclusion``."""
    low, separator, high = text.partition('-')
    if not separator or not low.isdigit() or not high.isdigit() or int(low) > int(high):
        raise argparse.ArgumentTypeError('Give the range as LOW-HIGH, with LOW not above HIGH.')
    return int(low), int(high)


def add_start_options(parser):
    """The probes that a bounded qualifier start (``qualify-start``) accepts: the uid
    exclusion of a fixture, the cross-company principal, scripted local tools, the
    fixture model and the start options of the launch services."""
    parser.add_argument('--private-uid-exclusion', action='append', default=[], type=uid_range, metavar='LOW-HIGH',
                        help='A private fixture on a host with an install: never reserve a service uid from LOW to '
                             'HIGH (inclusive), so that the fixture keeps clear of the uids that the install can use. '
                             'Repeat for each range.')
    parser.add_argument('--cross-company-principal', action='store_true',
                        help='Add a synthetic second company with one member, synthetic-cross, '
                             'served by this node-mode world on a durable state root.')
    parser.add_argument('--local-tools', action='store_true', help='Use the scripted provider to qualify resident Hermes guest-local terminal, file, and code tools.')
    # ADR 0200 amendment 2026-10-21: a synthetic fixture world registers its own model.
    from fixture_model import add_arguments as add_fixture_model_arguments
    add_fixture_model_arguments(parser)
    add_service_options(parser, 'start')


def add_service_options(parser, group):
    """docs/editions.md (amendment of 2026-11-26): the launch services add their own launcher options: the group ``launch`` of
    every launcher mode, and the group ``start`` of a qualifier start. The open edition has no launch service, so its
    parser knows no option of one and refuses each. An unknown edition adds none here; the check phase refuses it
    after the parse."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_phase
    try:
        options = launch_phase('options')
    except EditionRefused:
        options = ()
    for add_options in options:
        add_options(parser, group)


def parser_options(parser):
    """Keep the argparse action inspection in one place."""
    return tuple(option for action in parser._actions for option in action.option_strings)


def probe_metadata(add):
    parser = argparse.ArgumentParser(add_help=False)
    add(parser)
    return parser_options(parser), vars(parser.parse_args([]))


PROBE_GROUPS = {'start': add_start_options}
PROBE_METADATA = {name: probe_metadata(add) for name, add in PROBE_GROUPS.items()}
START_PROBE_OPTIONS = PROBE_METADATA['start'][0]


def launcher_mode(name):
    fixtures = fixture_modes()
    if name in LAUNCHER_MODES:
        return LAUNCHER_MODES[name]
    if name in fixtures:
        return fixtures[name]
    mode = service_modes().get(name)
    if mode is None:
        raise ValueError(f'Unknown launcher mode {name!r}.')
    return name, mode.probe_groups


def launcher_parser(demo_mode=None):
    return _launcher_parser(*launcher_mode(demo_mode))


def _launcher_parser(effective_mode, probe_groups):
    """Build the parser from the one resolved runtime mode and probe groups."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
        epilog='The qualify-start mode takes the probe options.')
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--state-root', type=Path, default=None,
                        help='ADR 0043: a durable root the stores, database and workspace are reopened from; '
                             'the run root stays fresh per start.')
    parser.add_argument('--controller-database-profile', type=Path,
                        help='Root-private current controller admission and dispatch PostgreSQL profile.')
    parser.add_argument('--alert-database-profile', type=Path, help='Root-private selected alert PostgreSQL profile.')
    parser.add_argument('--observation-database-profile', type=Path,
                        help='Explicit private observation PostgreSQL profile; requires durable source selection.')
    parser.add_argument('--artifacts', type=Path, default=Path('.artifacts/firecracker-smoke'))
    parser.add_argument('--desktop-artifacts', type=Path, default=Path('.artifacts/desktop'))
    parser.add_argument('--desktop-resource-profile', choices=tuple(RESOURCE_PROFILES), default='compact',
        help='Trusted guest sizing; browser is a larger profile, not compact qualification.')
    parser.add_argument('--host-memory-reserve-gib', type=int, default=None, metavar='GIB',
        help='Admit guests while their declared memory fits the guest memory budget of '
             'host memory minus this reserve; a boot that does not fit waits in the queue.')
    parser.add_argument('--guest-disk-root', type=Path,
        help='Trusted host directory containing workspace disk files.')
    parser.add_argument('--require-guest-disk-writeback-isolation', action='store_true',
        help='Deny startup unless the disk root has a qualified host mount profile.')
    parser.add_argument('--model', action='store_true', help='Run model workers with real published content; each turn uses its company\'s registered model.')
    parser.add_argument('--web', action='store_true', help='Exercise the real chat UI and model path with synthetic text.')
    parser.add_argument('--control-plane-db', choices=storage_modes(), default=None,
                        help="The control plane's database. By default the state root's protected PostgreSQL "
                             "selection, or else the host's PostgreSQL (ADR 0027); no SQLite.")
    parser.add_argument('--control-plane-database-profile', type=Path,
                        help='ADR 0166 private operator profile for pre-provisioned install PostgreSQL.')
    parser.add_argument('--service-cpus', type=int, choices=(4, 8),
                        help='Explicit CPU quota for a private service group; shared controllers are untouched.')
    parser.add_argument('--owners', type=int, default=1,
                        help='Owners sharing this world: synthetic, synthetic2, … in one tenant.')
    parser.add_argument('--principal-topology', choices=('single-tenant',), default='single-tenant',
                        help='Trusted fixture topology; the three-principal topology is retired.')
    parser.add_argument('--interactive-seconds', '--duration', type=int, default=0,
        help='Keep the synthetic web fixture open for manual testing for 60–86400 seconds, without running destructive failure probes.')
    parser.add_argument('--port', type=int, default=0,
        help='Use this HTTPS port for the interactive web fixture instead of selecting a free port.')
    parser.add_argument('--listen-address', default='127.0.0.1',
        help='Bind the interactive web fixture to this address.')
    parser.add_argument('--edge-socket', default='',
        help='Serve the chat edge over this Unix domain socket (mode 0660, plain HTTP) instead of loopback TLS.')
    parser.add_argument('--edge-socket-group', default='',
        help='Optional group name or numeric GID for the --edge-socket Unix socket.')
    parser.add_argument('--public-origin', default='',
        help='Also accept browsers at this https origin, reached through a tunnel or proxy to the fixture port.')
    parser.add_argument('--profile', choices=('full', 'minimal'), default=None,
        help='full (the default for start): every product feature below that has no --no- flag given; '
             'minimal (the default for qualify): only what is asked for. Any --no-FEATURE turns one feature off.')
    parser.add_argument('--admin-assistant', action=argparse.BooleanOptionalAction, default=None,
        help='Offer the built-in administrative assistant (ADR 0155) in the Admin drawer where the '
             'administrative round service runs.')
    parser.add_argument('--assistant-bots', action=argparse.BooleanOptionalAction, default=None,
        help='Run the host assistants as bots on the member\'s computer (ADR 0209 phase 2); '
             'needs --admin-assistant. Off by default.')
    parser.add_argument('--defer-default', action=argparse.BooleanOptionalAction, default=True,
        help='Begin every turn with no computer, without the operator list (ADR 0243 section 9). '
             'Typing then does not start a computer. Every launch defaults to on.')
    parser.add_argument('--alerts', action=argparse.BooleanOptionalAction, default=None,
        help='Run the alert notifier (ADR 0097) beside the web chat; members turn alerts on from the account drawer.')
    parser.add_argument('--browser-tools', action=argparse.BooleanOptionalAction, default=None,
        help='Offer the host-relayed browser tools (ADR 0030) to owner-bound bot dispatches; '
             'requires --guest-tools and --node-authority.')
    parser.add_argument('--company-slug', default=None, help='The company of the first administrator, created on its first launch.')
    parser.add_argument('--company-name', default=None)
    parser.add_argument('--administrator', default=None, help='The email of the first administrator of the company.')
    parser.add_argument('--operator-account', default='install-operator',
        help='The staff account in whose name the launcher acts as the operator.')
    parser.add_argument('--guest-tools', action=argparse.BooleanOptionalAction, default=None,
        help='Enable Hermes\'s own terminal, file, and code tools in the guest sandbox beside any connector reads; each shell call is a tool action under the company\'s review mode.')
    parser.add_argument('--skill-runtime-profile', default=None,
        help='Enable verified Skills Hub publication for this exact, synthetic-tested runtime profile.')
    parser.add_argument('--room-admission-bound', type=int, default=None, metavar='N',
                        help='Admit at most N room-turn workspaces at a time on this host (default 2); '
                             'the rest wait in order')
    parser.add_argument('--successor-wait', type=int, default=0, metavar='SECONDS',
                        help='Wait up to this long for the state root that another start holds, instead of '
                             'refusing it at once')
    parser.add_argument('--node-authority', action=argparse.BooleanOptionalAction, default=None,
                        help='Shared node sessions, dispatch, policy and generation networking; '
                             'always on, and --no-node-authority is refused.')
    parser.add_argument('--hostname-egress-mode',
        choices=HOSTNAME_EGRESS_MODES,
        help='Start the ADR 0026 per-generation stack in this host-selected mode.')
    parser.add_argument('--hostname-egress-resolver', action='append', default=[],
        type=parse_resolver_endpoint, metavar='IP[:PORT]',
        help='Use this host-selected numeric recursive DNS endpoint for public hostname egress; repeat for failover.')
    parser.add_argument('--interactive-chat-only', action='store_true',
        help='Keep chat open without the renewable desktop preflight.')
    parser.add_argument('--web-renewable', action='store_true', help='Qualify renewable desktop use alongside private bot chat.')
    add_service_options(parser, 'launch')
    for group, add in PROBE_GROUPS.items():
        if group in probe_groups:
            add(parser)
        else:
            parser.set_defaults(**PROBE_METADATA[group][1])
    if effective_mode is not None:
        parser.set_defaults(web=True, port=8443,
                            desktop_artifacts=Path('.artifacts/labwc-desktop'))
    if effective_mode == 'start':
        # The reserve of the documented example budget for the 61-GiB demo host.
        parser.set_defaults(interactive_seconds=28800, demo_start_only=True, web_renewable=True,
                            desktop_resource_profile='small', host_memory_reserve_gib=29)
    elif effective_mode in service_modes():
        # The defaults of a mode that a launch service registers (:func:`service_modes`).
        parser.set_defaults(**service_modes()[effective_mode].defaults())
    return parser


def launch_edition():
    """The edition of the launch: the edition that ``DEZK_EDITION`` selects, or the tree's own when it names none.
    An open tree has no commercial code, so a selection of the commercial edition there refuses (``EditionRefused``)
    and never reaches a commercial branch of the parse. A tree with extensions refuses a selection of the open
    edition here too, before any effect of the start, so it never runs on the open stand-ins. This is
    an application guard."""
    from workspaces.edition import EditionRefused, OPEN, open_tree, selected_edition
    edition = selected_edition(os.environ)
    tree_open = open_tree()
    if (edition == OPEN) != tree_open:
        raise EditionRefused('An open tree runs only the open edition; DEZK_EDITION must be open or unset.' if tree_open
                             else 'This tree runs only its own edition; DEZK_EDITION must be commercial or unset.')
    return edition


def parse_args(argv=None, *, demo_mode=None):
    requested_mode = demo_mode
    from workspaces.edition import EditionRefused
    # The edition of the launch, read once before any launch service sees the options (its check phase and the
    # options launch): an unknown edition, the commercial edition in an open tree, or the open edition in a tree with
    # extensions, refuses here.
    try:
        edition = launch_edition()
    except EditionRefused as exc:
        argparse.ArgumentParser(allow_abbrev=False).error(str(exc))
    try:
        effective_mode, probe_groups = launcher_mode(demo_mode)
    except EditionRefused as exc:
        # An unknown edition registers no launch service, so the mode of one gets the refusal of the edition.
        argparse.ArgumentParser(allow_abbrev=False).error(str(exc))
    parser = _launcher_parser(effective_mode, probe_groups)
    args, unknown = parser.parse_known_args(argv)
    # The options that a launch service names in its check phase, before any profile default fills them.
    given_service_refused = []
    if unknown:
        named = {item.split('=', 1)[0] for item in unknown}
        hint = ''.join(f'; {option} needs the qualify-start mode'
                       for option in sorted(named & set(START_PROBE_OPTIONS)))
        parser.error('unrecognized arguments: ' + ' '.join(unknown) + hint)
    # The old non-node authority mode is retired; every world runs node authority.
    if args.node_authority is False:
        parser.error('The old non-node authority mode is retired; every world runs node authority.')
    args.node_authority = True
    # docs/editions.md (amendment of 2026-11-26): each launch service checks the options that it adds and sets the launcher
    # attributes that they own; a refused selection or an unknown edition stops the parse. A service also names the
    # options of its own that the command line set and that the service launch refuses.
    from workspaces.edition import EditionRefused
    from workspaces.extensions import launch_phase
    try:
        for check in launch_phase('check'):
            given_service_refused.extend(check(args, demo_mode=demo_mode, effective_mode=effective_mode) or ())
    except (ValueError, EditionRefused) as exc:
        parser.error(str(exc))
    demo_mode = effective_mode
    if args.room_admission_bound is not None:
        from workspaces.room_admission import bound_checked
        try:
            bound_checked(args.room_admission_bound)
        except ValueError as exc:
            parser.error('--room-admission-bound: ' + str(exc))
    args.composition = None
    if dev_selected(demo_mode, args.profile, ceiling=launch_selects('ceiling', args),
                    principal_topology=args.principal_topology, node_authority=args.node_authority,
                    state_root=args.state_root):
        select_dev_composition(parser, args)
    else:
        apply_profile(parser, args, demo_mode)
    # docs/editions.md: a launch service can give the launch of its own options here (part ``options_launch``): an
    # object that adds its features after the egress checks (``compose(args)``) and finishes its desktop selection
    # after the other checks (``finish(args)``), or None. The open edition has none. A refusal stops the parse.
    from workspaces.extensions import required_launch_part
    options_launch = required_launch_part('options_launch')
    options_launch = None if options_launch is None else options_launch(parser, args)
    # ADR 0080 amendment 2026-10-28: a start, and a mode of a launch service that composes a start, always compose
    # web search, and each company's Security control decides. Qualifications compose none.
    args.web_search = starts(demo_mode)
    if args.browser_tools and (not args.guest_tools or not args.node_authority or launch_selects('ceiling', args)):
        parser.error('Browser tools require --guest-tools and --node-authority outside a launch ceiling.')
    if args.hostname_egress_mode is None:
        parser.error('Node authority requires --hostname-egress-mode and one tenant.')
    if args.hostname_egress_resolver and args.hostname_egress_mode is None:
        parser.error('Public hostname DNS requires --hostname-egress-mode.')
    if options_launch is not None:
        options_launch.compose(args)
    # docs/editions.md: the edition of the launch. The open edition runs a single-host world (start, or a
    # qualify-start fixture) with its own state root; a guarded state root of the tree (host_state_roots) refuses.
    from workspaces.edition import OPEN
    args.edition = edition
    if args.edition == OPEN:
        from scripts.state_root_guard import overlaps_guarded_root
        if (requested_mode not in ('start', 'qualify-start')
                or args.state_root is None or overlaps_guarded_root(args.state_root)):
            parser.error('The open edition runs only as a single-host start with its own state root.')
        if args.administrator:
            # The first administrator of an open install, and its company.
            import re
            args.company_name = (args.company_name or '').strip() or 'My company'
            args.company_slug = args.company_slug or re.sub(r'[^a-z0-9]+', '-', args.company_name.lower()).strip('-')[:80] or 'company'
            if len(args.company_name) > 200:
                parser.error('The company name has at most 200 characters.')
    if demo_mode == 'start':
        # Neither start parser registers a web, MCP or generation probe.
        if not args.interactive_seconds or (args.local_tools and not launch_selects('scripted_tools', args)):
            parser.error('A start runs for 60 to 86400 seconds (--duration); a probe needs the qualify-start mode.')
    # The checks of a fixture mode (:func:`fixture_steps`); an open tree has none.
    fixtures = fixture_steps()
    if fixtures is not None:
        fixtures.parsed(parser, args, demo_mode)
    mode = service_modes().get(demo_mode)
    if mode is not None:
        # docs/editions.md: the launch of a mode that a launch service registers, with the options of its own that the
        # command line set and that the mode refuses.
        mode.launch(parser, args, given_options=tuple(given_service_refused), options_launch=options_launch)
    if args.interactive_seconds and not args.interactive_chat_only:
        args.web_renewable = True
    if args.interactive_seconds:
        if not 60 <= args.interactive_seconds <= 86400:
            parser.error('Interactive testing requires 60–86400 seconds.')
        args.web = True
    if not 0 <= args.port <= 65535:
        parser.error('Port must be between 0 and 65535.')
    if args.web_renewable:
        args.web = True
    if args.web:
        args.model = True
    # docs/editions.md: each launch service adds the features of its own options to the launch and checks them: the
    # ``compose`` phase. The open edition has no launch service, so it adds none (decision 2b: no provider connector).
    try:
        vars(args).update(composed(vars(args), os.environ, profile=None, mode=demo_mode))
    except CompositionRefused as exc:
        parser.error(str(exc))
    try:
        diagnostic_operations(args)
    except ProviderDenied as exc:
        parser.error(str(exc))
    # The full interactive profile serves the verified Skills Hub. Its
    # authoring lookup and publication need the same named runtime profile;
    # leaving this unset makes every displayed Add to bot action fail.
    if (starts(demo_mode) and args.profile == 'full'
            and args.skill_runtime_profile is None):
        args.skill_runtime_profile = DEFAULT_SKILL_RUNTIME_PROFILE
    if args.skill_runtime_profile is not None:
        if (not SKILL_RUNTIME_PROFILE.fullmatch(args.skill_runtime_profile)
                or not args.model or not args.web):
            parser.error('Skill runtime profile requires a named verified profile, web, model, and the local catalog registry.')
    if getattr(args, 'alerts', False) and not args.web:
        parser.error('Alerts (ADR 0097) run only beside the web chat.')
    if args.cross_company_principal and (not args.web or options_launch is not None):
        parser.error('The cross-company principal needs node authority, web, no launch options of a launch service, '
                     'and the single-tenant topology.')
    if args.local_tools:
        if args.web and not launch_selects('scripted_tools', args):
            parser.error('Local tool qualification runs separately from web experiments.')
        args.model = True
    if options_launch is not None:
        options_launch.finish(args)
    # Every world runs node authority; a selection without a node
    # composition is refused rather than run in the retired old mode.
    # An internal change retired the non-web handoff; every world serves the web chat.
    if not (args.web and (args.web_renewable or options_launch is not None)):
        parser.error('Node authority requires a renewable web world or the launch options of a launch service; '
                     'the non-web handoff is retired.')
    if args.composition is None:
        args.protected_storage = bool(demo_mode == 'start' and args.profile == 'full' and args.web_renewable)
    start_steps(args)
    from fixture_model import checked as checked_fixture_model
    checked_fixture_model(args, parser, fixture_world=mode is None and options_launch is None)
    return args


def acquire_state_root(state_root, *, wait=0, interval=1.0, clock=time.monotonic, sleep=time.sleep):
    """The state root's lock, or, with ``wait``, the lock once the world that
    holds it has ended. The waiting start holds its own run root and waits
    here, bounded, for the state root; it touches no shared store before."""
    deadline = clock() + max(0, wait)
    announced = False
    while True:
        try:
            return fixture_root_lock(state_root)
        except ProviderDenied:
            if clock() >= deadline:
                raise
            if not announced:
                print('Waiting for the current world to release the state root.', flush=True)
                announced = True
            sleep(interval)


def main(argv=None, *, demo_mode=None):
    return launch_prepared(parse_args(argv, demo_mode=demo_mode))


def launch_prepared(args):
    """Bind an installed selection before the original launcher has effects."""
    if os.geteuid() != 0:
        raise SystemExit('Trusted root invocation required.')
    # Note: a tree with extensions without the record composer of the launch events, a required launch
    # part or a guard hook refuses before the admission, the watch and the locks of the start; :func:`run` checks
    # again. An open tree checks nothing.
    from workspaces.extensions import check_launch_parts
    launch_records()
    check_launch_parts()
    check_launch_classes(args)
    fixture_modes()
    start_steps(args)
    # docs/editions.md: a launch service binds the admitted selection of an install, and it launches the start on
    # it (part ``admitted_launch``, given the launch). Without the service a start has none, and it never ignores
    # one: it refuses an environment or a state root that names one.
    from workspaces.extensions import launch_part
    admission = launch_part('admitted_launch')
    if admission is None:
        refuse_installed_selection(args)
        return _launch_prepared(args)
    return admission()(args, _launch_prepared)


# The settings by which an install launcher names its admitted selection, and the run record that this launcher
# writes (StatePins.record_run). They are stored names of the launch contract.
INSTALLED_SELECTION_SETTINGS = ('DEZK_INSTALLED_ADMISSION_TARGET', 'DEZK_INSTALLED_ADMISSION_PATH',
                                'DEZK_INSTALLED_ADMISSION_SHA256')
OWN_RUN_FIELDS = frozenset({'run', 'cgroup', 'incarnations'})


def refuse_installed_selection(args, environment=None):
    """Refuse (``NotOffered``) a start that names the admitted selection of an install, in an edition with no launch
    service for one: a setting of :data:`INSTALLED_SELECTION_SETTINGS`, a pending run record, or a run record of the
    state root that is not this launcher's own. The launcher's own record must be well formed, as before.
    This is an application guard."""
    from workspaces.extensions import NotOffered
    from workspaces.original_baseline_exclusion import canonical_root
    from workspaces.runtime_postgresql_profile import read_root_record
    from uuid import UUID
    if any(dezk_env.contains(name, environ=environment) for name in INSTALLED_SELECTION_SETTINGS):
        raise NotOffered()
    state = getattr(args, 'state_root', None)
    if state is None:
        return
    location = Path(state) / 'pins/run.json'
    if os.path.lexists(location.with_name(location.name + '.new')):
        raise NotOffered()
    if not os.path.lexists(location):
        return
    record = read_root_record(location)
    if type(record) is not dict or set(record) != OWN_RUN_FIELDS:
        raise NotOffered()
    invalid = ProviderDenied('The run record of the state root is invalid.')
    for name in ('run', 'cgroup'):
        if type(record[name]) is not str or any(ord(character) < 32 for character in record[name]):
            raise invalid
        canonical_root(record[name])
    if type(record['incarnations']) is not dict or len(record['incarnations']) > 64:
        raise invalid
    for consumer, incarnation in record['incarnations'].items():
        for value in (consumer, incarnation):
            try:
                valid = type(value) is str and str(UUID(value)) == value
            except ValueError:
                valid = False
            if not valid:
                raise invalid


def _launch_prepared(args):
    """Launch the existing parser result without a second parse (ADR 0211)."""
    if os.geteuid() != 0:
        raise SystemExit('Trusted root invocation required.')
    from control_plane.database_launch import require_no_database_maintenance
    if args.web or args.interactive_seconds:
        client = Path('.artifacts/desktop-client/noVNC-1.7.0/core/rfb.js')
        if not client.is_file():
            raise SystemExit(
                'Desktop browser client missing. Run .venv/bin/python '
                'scripts/install_desktop_client.py before the start.')
    from scripts.current_database_creation import requested_creation
    creation = requested_creation(args)
    requested = (args.composition.storage if args.composition is not None else
                 requested_storage(vars(args)))
    # A fresh preparation creates the alert and observation stores during
    # experiment setup; run() checks them again once they exist. Before that, a
    # fresh state root holds none, so only a normal launch requires them here.
    checked = check_storage(requested, state_root=getattr(args, 'state_root', None) or args.root,
                            durable_backup=bool(getattr(args, 'protected_storage', False) and creation is None),
                            alerts=args.alerts and creation is None,
                            hostname_egress_mode=None if creation is not None else getattr(args, 'hostname_egress_mode', None))
    vars(args).update({name: getattr(checked, name) for name in storage_fields()})
    if args.composition is not None:
        args.composition = replace(args.composition, storage=checked)
    from workspaces.alert_selection import check_alert_launch
    # One fixture per private root; other roots run concurrently and share only
    # the host model gate. Service uids are reserved, not scanned, so they stay
    # distinct across fixtures.
    if creation is None:
        lock, state_lock = fixture_root_lock(args.root), None
    else:
        lock, state_lock = creation.borrow_launch_locks()
    watch = None
    try:
        watch = launch_watch(args)
        if (state_lock is None and getattr(args, 'state_root', None) is not None
                and args.state_root.resolve() != args.root.resolve()):
            # A watched start can borrow the state lock that an earlier run holds for it.
            state_lock = None if watch is None else watch.state_lock(args.state_root)
            if state_lock is None:
                state_lock = acquire_state_root(args.state_root, wait=getattr(args, 'successor_wait', 0))
        if watch is not None:
            watch.attach(lock, state_lock)
        # Once this start holds the state root, it checks the maintenance marker and the alert selection again.
        require_no_database_maintenance(getattr(args, 'state_root', None) or args.root)
        check_alert_launch(getattr(args,'state_root',None) or args.root, args.alert_database_profile)
        run(args)
    except BaseException:
        if watch is not None:
            watch.abort()
        raise
    finally:
        if state_lock is not None:
            os.close(state_lock)
        os.close(lock)


if __name__ == '__main__':
    dezk_env.migrate()
    main()
