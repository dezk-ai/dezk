"""Controlled desktop provider with explicit ADR 0020 renewal enrollment."""
import json
from pathlib import Path
import logging
import os
from os import fstat as _profile_fstat
import stat
import time
from uuid import UUID, uuid4

from .firecracker import ProviderDenied, console_scan, durable_json
from .browser_provider import BrowserBackend
from .encrypted_disks import EncryptedJailerBackend
from .desktop_handoff_contract import BROWSER_FENCE_REQUEST
from .edition import COMMERCIAL, OPEN, own_edition
from . import browser_network
from .metric_hooks import backend_start_observed


def private_regular(path, read_contents=True):
    """Read a bounded root-owned mode-0600 file without following a symlink."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            metadata = _profile_fstat(descriptor)
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != 0 or stat.S_IMODE(metadata.st_mode) != 0o600:
                raise ProviderDenied('Desktop renewal configuration is not private and host-owned.')
            return os.read(descriptor, 65537) if read_contents else b''
        finally:
            os.close(descriptor)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProviderDenied('Desktop renewal configuration is unavailable.') from exc


def renewal_configuration(root, owner):
    """Missing configuration retains fixed mode; any other than node enrollment denies boot.

    An internal issue removed the old per-consumer enrollment (``public_key``); its file now denies boot.
    """
    from .desktop_authority import decode_envelope
    raw = private_regular(Path(root) / 'renewal-config.json')
    if raw is None:
        return None
    try:
        value = decode_envelope(raw)
        if isinstance(value, dict) and set(value) == {'node_sessions', 'supervisor_ids'}:
            from .desktop_node_authority import NodeDesktopAuthority
            from .node_authority_runtime import current_company_binding
            reader = NodeDesktopAuthority(value['node_sessions'])
            # ADR 0107: the owner's company must be one this node serves.
            current_company_binding(reader.path, launch=reader.binding, server_uid=reader.server_uid,
                                    tenant=owner['tenant'], refusal='Invalid desktop renewal enrollment.')
            consumer = value['supervisor_ids'][owner['workspace']]
            if str(UUID(consumer)) != consumer:
                raise ValueError
            return {'node_sessions': value['node_sessions'], 'consumer_id': consumer,
                    'incarnation': str(uuid4())}
        raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ProviderDenied('Invalid desktop renewal enrollment.') from exc


# Trusted host sizing per profile: guest memory, guest vCPUs, host cgroup
# memory ceiling and CPU quota. `small` is ADR 0139's smallest member computer;
# `browser` is ADR 0031's demo profile that it replaces; `compact` is ADR 0025's
# qualification profile.
RESOURCE_PROFILES = {
    'compact': {'guest_mib': 480, 'vcpus': 2, 'host_mib': 512, 'cpu_max': '200000 100000'},
    'browser': {'guest_mib': 1024, 'vcpus': 2, 'host_mib': 1536, 'cpu_max': '200000 100000'},
    'small': {'guest_mib': 4096, 'vcpus': 4, 'host_mib': 4608, 'cpu_max': '400000 100000'},
}
# The one profile move an operator may request at start (ADR 0139): a
# workspace then cold-boots at the new size under a new compatibility label.
PROFILE_MIGRATIONS = {('browser', 'small')}
# ADR 0139 member computer sizes. A provider started at `small` runs each
# member at the size the trusted control plane assigns; the size is bound into
# the workspace's image label.
# The host overhead above guest memory is 512 MiB for every size until it is
# measured per size (ADR 0139 open decision).
# Each size also names its workspace disk (ADR 0139 amendment 2026-10-15). A
# cold boot grows a smaller disk to it; a disk never shrinks.
MEMBER_SIZES = {
    'small': {**RESOURCE_PROFILES['small'], 'disk_gib': 20},
    'medium': {'guest_mib': 8192, 'vcpus': 4, 'host_mib': 8704, 'cpu_max': '400000 100000',
               'disk_gib': 40},
    'large': {'guest_mib': 16384, 'vcpus': 8, 'host_mib': 16896, 'cpu_max': '800000 100000',
              'disk_gib': 80},
}
SIZE_LABEL = ':resource-{}-adr0139'
# A member computer's balloon, for free page reporting only.
BALLOON = {'amount_mib': 0, 'deflate_on_oom': True, 'stats_polling_interval_s': 0, 'free_page_reporting': True}
# The guest reports free pages in blocks of one page, not the default 2 MiB, so a dropped cache returns to the host.
REPORTING_ORDER = 'page_reporting.page_reporting_order=0'
# ADR 0157 item 3: the one per-generation package signal on the kernel command
# line. Its absence keeps the ADR 0090 durable install target.
PACKAGES_OFF = 'agent_platform.packages=off'
# docs/editions.md decision 2b: the open edition's signal to the guest. Kept for one release because the
# Community roots before 2beeb6b9 read it; the current root does not. Remove it when no release that an install
# can boot or roll back to pins an earlier Community root.
EDITION_OPEN = 'agent_platform.edition=open'


def desktop_resource_profile(root, requested=None):
    """Resolve trusted host sizing without accepting caller-supplied byte counts."""
    from .desktop_authority import decode_envelope
    if requested is not None and requested not in RESOURCE_PROFILES:
        raise ProviderDenied('Unknown desktop resource profile.')
    # Do not use a root *.json name: those are ownership journals whose presence
    # must prevent LocalWorkspaceStore from replacing a missing manifest key.
    path = Path(root) / 'desktop-resource-profile'
    raw = private_regular(path)
    if raw is None:
        selected = requested or 'compact'
        if requested is not None:
            if (Path(root) / 'manifest.key').exists() and selected != 'compact':
                raise ProviderDenied('Existing desktop resources require explicit migration.')
            durable_json(path, {'schema': 1, 'profile': selected})
        return selected
    try:
        value = decode_envelope(raw)
        if (set(value) != {'schema', 'profile'} or type(value['schema']) is not int
                or value['schema'] != 1 or value['profile'] not in RESOURCE_PROFILES):
            raise ValueError
        if requested is not None and requested != value['profile']:
            if (value['profile'], requested) not in PROFILE_MIGRATIONS:
                raise ValueError
            durable_json(path, {'schema': 1, 'profile': requested})
            return requested
        return value['profile']
    except (ValueError, TypeError, KeyError) as exc:
        raise ProviderDenied('Invalid or conflicting desktop resource profile.') from exc


def host_memory_gib():
    """The whole GiB of this host's memory, as the fixed host report counts it."""
    try:
        with open('/proc/meminfo') as meminfo:
            for line in meminfo:
                name, value, unit = (line.split() + [''])[:3]
                if name == 'MemTotal:' and unit == 'kB':
                    return int(value) // 1024 ** 2
    except (OSError, ValueError) as exc:
        raise ProviderDenied('Host memory unavailable.') from exc
    raise ProviderDenied('Host memory unavailable.')


def desktop_host_memory_reserve(root, requested=None):
    """The host memory reserve of a provider root, or None for no budget.

    A requested reserve is recorded in the root, so every process that boots
    guests from it counts the same budget.
    """
    from .desktop_authority import decode_envelope
    if requested is not None and (type(requested) is not int or not 1 <= requested <= 65536):
        raise ProviderDenied('Invalid host memory reserve.')
    # Not a root *.json name: those are ownership journals.
    path = Path(root) / 'desktop-host-memory-reserve'
    if requested is not None:
        durable_json(path, {'schema': 1, 'reserve_gib': requested})
        return requested
    raw = private_regular(path)
    if raw is None:
        return None
    try:
        value = decode_envelope(raw)
        if (set(value) != {'schema', 'reserve_gib'} or type(value['schema']) is not int
                or value['schema'] != 1 or type(value['reserve_gib']) is not int
                or not 1 <= value['reserve_gib'] <= 65536):
            raise ValueError
        return value['reserve_gib']
    except (ValueError, TypeError, KeyError) as exc:
        raise ProviderDenied('Invalid host memory reserve.') from exc


# The guardian is a spawned interpreter that imports the platform before it
# listens; on a loaded host that took longer than the five-second default and
# every other demo start failed readiness. Readiness still fails closed.
GUARDIAN_READINESS_SECONDS = 30


# Each of these slowed every boot. Nothing here runs a Python .pyc directly (binfmt, 1.0 s)
# or uses LVM snapshots (e2scrub_reap, 0.5 s). The serial console took about 480 lines per boot;
# errors still reach it, and a repair boot keeps these same arguments.
QUIET_BOOT_ARGUMENTS = ('quiet systemd.show_status=error systemd.mask=systemd-binfmt.service '
                        'systemd.mask=e2scrub_reap.service')


def desktop_image_revision(root_sha, kernel_sha):
    """The revision of a desktop image, named by its root and kernel pins."""
    return f'fc-1.17.0:overlayfs-v1:ubuntu-2604-v1:root-{root_sha[:16]}:kernel-{kernel_sha[:16]}-v1'


class DesktopBackend(BrowserBackend):
    # The disk of a workspace outside member sizing, and of every member
    # workspace created before ADR 0139's disk sizes (amendment 2026-10-15).
    # Member sizing creates and grows disks to the size's own bytes instead; a
    # disk only grows, offline at a cold boot, with a record reservation.
    DISK_BYTES = 1024 * 1024 * 1024
    # Linux 6.18.69 of the Amazon microVM source, with the configuration of the 6.18.44 kernel that it
    # replaces (scripts/build_guest_kernel.py). The file keeps its historical name vmlinux-6.18.44.
    KERNEL_SHA = 'dd1bc4d08d945806d4082ce0a39ec3e977c3de38338d8c7a159d56e022825bf9'
    # docs/editions.md: the root image of the open edition. scripts/build_desktop_image_2604.sh builds it from a dezk
    # export, so it has no guest overlay. An extension gives the root image of its own edition, with the history of
    # its pins (the providers part image_roots); edition_root selects the root of the process's edition.
    COMMUNITY_ROOT_SHA = 'ba53bd07eafa29af1a7cc4ccda408b3160e1b8613a464c486fc9fac5fa3e7667'
    # ADR 0231: the computer image runs Ubuntu 26.04 with Python 3.14 and Hermes 0.22.5.
    # A stopped 24.04 workspace moves through Repair system before its next cold boot.
    BASE_SERIES = 'ubuntu-26.04'
    root_filename = 'desktop.squashfs'
    # The revision names its two pins, so it changes with each new root or kernel and never grows.
    # Host code reads a computer's guest features through workspaces.image_features, which gives each root its
    # labels; a new root pin adds a row there. The label chain of the images up to 2026-11-18 is
    # image_features.CHAIN. select_edition_root sets ROOT_SHA, the root that a process boots, and this revision for
    # the process's edition when the module loads.
    image_revision = desktop_image_revision(COMMUNITY_ROOT_SHA, KERNEL_SHA)
    resource_profile = 'compact'
    # Shared by personal and room boots in one provider root, independently
    # of room admission.
    startup_preparation_limit = 2
    # None, or the guest memory MiB of a configured host reserve.
    guest_memory_budget_mib = None
    # docs/editions.md: this backend's ComputerDensity; None is the density of the density extension point, or
    # DeclaredDensity when none is registered. An open launch sets DeclaredDensity.
    density = None
    # ADR 0157 item 3: an optional trusted callable(owner) -> bool that replaces
    # the node read in tests and fixtures; None reads the node enrollment.
    package_policy = None

    @classmethod
    def open_existing_retirement(cls, root):
        """Resolve only existing metadata and actual retirement observations."""
        if cls is not DesktopBackend:
            raise ProviderDenied('Exact existing desktop retirement view required.')
        return _ExistingDesktopRetirement(root)

    def __init__(self, *args, resource_profile=None, browser_fence_flush=None, size_for=None,
                 host_memory_reserve_gib=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.resource_profile = desktop_resource_profile(self.root, resource_profile)
        # Hardware memory minus the host
        # reserve bounds the declared memory of this root's guests.
        reserve = desktop_host_memory_reserve(self.root, host_memory_reserve_gib)
        if reserve is not None:
            from .guest_memory_budget import fixed_guest_memory_budget
            available = host_memory_gib() - reserve
            budget_fn = getattr(self.computer_density(), 'budget_mib', None)
            budget = (budget_fn(available) if callable(budget_fn)
                      else (fixed_guest_memory_budget(available) * 1024 if available > 0 else 0))
            if budget < min(size['guest_mib'] for size in MEMBER_SIZES.values()):
                raise ProviderDenied('The host memory reserve leaves no guest memory.')
            self.guest_memory_budget_mib = budget
        # ADR 0139: a trusted adapter names each member's size; until one is
        # configured every member computer runs at `small`.
        if size_for is not None and not callable(size_for):
            raise ProviderDenied('Invalid member size source.')
        self.size_for = size_for or (lambda owner: 'small')
        if browser_fence_flush is None:
            from .browser_console import relay_rpc
            browser_fence_flush = relay_rpc
        if not callable(browser_fence_flush):
            raise ProviderDenied('Browser fence flush unavailable.')
        self.browser_fence_flush = browser_fence_flush
        if self.resource_profile == 'browser':
            # Bind sizing into the existing authenticated compatibility label.
            # The image bytes and pinned digest are unchanged.
            self.image_revision += ':resource-browser-adr0031'
        elif self.resource_profile == 'small':
            self.image_revision += SIZE_LABEL.format('small')

    @property
    def member_sizing(self):
        return self.resource_profile == 'small'

    def image_revision_for(self, owner):
        """The pinned label for this owner's next cold boot: its assigned size.
        A missing or unknown size fails closed; it never falls back."""
        if not self.member_sizing:
            return self.image_revision
        size = self.size_for(owner)
        if type(size) is not str or size not in MEMBER_SIZES:
            raise ProviderDenied('Member computer size unavailable.')
        base = self.image_revision[:-len(SIZE_LABEL.format('small'))]
        return base + SIZE_LABEL.format(size)

    def size_of(self, state):
        """The sizing bound into a workspace's authenticated image label."""
        if not self.member_sizing:
            return RESOURCE_PROFILES[self.resource_profile]
        image = state.get('image') if type(state) is dict else None
        for size, limits in MEMBER_SIZES.items():
            if type(image) is str and image.endswith(SIZE_LABEL.format(size)):
                return limits
        raise ProviderDenied('Member computer size unavailable.')

    def guest_mib_of(self, state, strict=False):
        """The declared guest memory of a state's sizing.

        A guest that already runs without a known size counts at the largest
        size, never at none; a new boot needs its exact size.
        """
        try:
            return self.size_of(state)['guest_mib']
        except ProviderDenied:
            if strict:
                raise
            return max(size['guest_mib'] for size in (*MEMBER_SIZES.values(), *RESOURCE_PROFILES.values()))

    def charged_mib(self, state):
        """The admission charge of a starting, running or stopping computer, in MiB, from this backend's
        ``ComputerDensity``: the declared memory in the open edition."""
        return self.computer_density().charge_mib(state)

    def boot_charge_mib(self, state):
        """The admission charge of a booting computer's image, in MiB, from this backend's
        ``ComputerDensity``: the declared guest memory when the density gives none."""
        boot_charge = getattr(self.computer_density(), 'boot_charge_mib', None)
        if callable(boot_charge):
            return boot_charge(state)
        return self.guest_mib_of(state, strict=True)

    def computer_density(self):
        """This backend's ``ComputerDensity``: the one a launch set, or else the density of the density extension
        point (``computer_density.host_density``); a commercial edition that registers none, or whose density lacks a
        member of ``ComputerDensity``, refuses. With none
        registered, as in the open edition, it is ``DeclaredDensity`` with no demand: the declared charge,
        no rest, the root drive of each computer and the Green level."""
        if self.density is not None:
            return self.density
        from .computer_density import host_density
        return host_density(self)

    def new_disk_bytes(self, state):
        """The bytes of a disk created for this state: its size's disk in member
        sizing. Provisioning keeps the default label, so a new member disk is
        the small size's, and its first cold boot grows it to the member's size."""
        if not self.member_sizing:
            return self.DISK_BYTES
        return self.size_of(state)['disk_gib'] * 1024 ** 3

    def disk_sizes(self):
        """Every byte count a disk of this provider may have."""
        if not self.member_sizing:
            return frozenset({self.DISK_BYTES})
        return frozenset({self.DISK_BYTES, *(size['disk_gib'] * 1024 ** 3 for size in MEMBER_SIZES.values())})

    def disk_bytes_for(self, state):
        """The disk this boot's size gives; the store grows a smaller disk to it."""
        return self.new_disk_bytes(state)

    def disk_audit(self, request):
        """The provider's record sink: reserve before a disk grow, then finish
        with its exact outcome."""
        from .service_rpc import rpc
        return rpc(self.audit_socket, request)

    def package_installs_for(self, state):
        """ADR 0157 item 3: whether this generation gets the durable package
        install target, read from the owner's published node policy at boot.

        A host with no node enrollment has no published policy for any owner,
        so no company package policy reaches it, and it keeps the ADR 0090 target.
        With node enrollment, a missing owner, a failed or conflicting read, or
        any value other than an explicit allowance turns the target off,
        because the host cannot tell a restricted company from an ordinary one
        without the read. Only the boolean reaches the guest.
        This is an application convenience, not a control.
        """
        source = getattr(self, 'package_policy', None)
        root = getattr(self, 'root', None)
        if source is None and root is None:
            return True
        owner = state.get('owner') if type(state) is dict else None
        try:
            if owner is None:
                raise ProviderDenied('Generation owner unavailable.')
            if source is not None:
                allowed = source(owner)
            else:
                enrollment = renewal_configuration(root, owner)
                if enrollment is None or 'node_sessions' not in enrollment:
                    return True
                from .desktop_node_authority import node_package_installs
                allowed = node_package_installs(enrollment['node_sessions'], owner)
        except (ProviderDenied, OSError, ValueError, KeyError, TypeError, TimeoutError):
            logging.getLogger(__name__).warning('Package policy unavailable; install target off.')
            return False
        return allowed is True

    def configure(self, state, config):
        mode = state.get('boot_mode', 'desktop')
        if type(mode) is not str or mode not in ('desktop', 'automated'):
            raise ProviderDenied('Invalid host-selected desktop boot mode.')
        boot_source = config.setdefault('boot-source', {})
        boot_args = boot_source.setdefault('boot_args', '')
        if not isinstance(boot_args, str):
            raise ProviderDenied('Invalid guest boot arguments.')
        arguments = boot_args.split()
        if any(part.startswith('agent_platform.mode') for part in arguments):
            raise ProviderDenied('Conflicting guest boot mode argument.')
        if any(part.startswith('init=') for part in arguments):
            raise ProviderDenied('Conflicting guest init argument.')
        repair_mode = state.get('repair_mode')
        if repair_mode is not None and repair_mode != 'system-v1':
            raise ProviderDenied('Invalid host-selected repair mode.')
        if any(part.startswith('agent_platform.repair') for part in arguments):
            raise ProviderDenied('Conflicting guest repair mode argument.')
        repair_argument = (
            ' agent_platform.repair=system-v1' if repair_mode == 'system-v1' else ''
        )
        if any(part.startswith('agent_platform.packages') for part in arguments):
            raise ProviderDenied('Conflicting guest package argument.')
        if any(part.startswith('agent_platform.lower') for part in arguments):
            raise ProviderDenied('Conflicting guest lower image argument.')
        if any(part.startswith('agent_platform.edition') for part in arguments):
            raise ProviderDenied('Conflicting guest edition argument.')
        # docs/editions.md decision 2b: an open launcher still sends EDITION_OPEN, for the earlier Community roots.
        edition_argument = (' ' + EDITION_OPEN if repair_mode is None and getattr(self, 'open_edition', False) is True
                            else '')
        # ADR 0294: the guest clears its writable system layer when this image differs
        # from the image that last prepared it, so an upper file never hides a patched file.
        lower = (state.get('storage_profile') or {}).get('lower_digest')
        if lower is not None and (type(lower) is not str or len(lower) != 64
                                  or lower.strip('0123456789abcdef')):
            raise ProviderDenied('Invalid guest lower image digest.')
        lower_argument = '' if lower is None else ' agent_platform.lower=' + lower
        # ADR 0157 item 3: the guest launcher omits its durable install target
        # for this generation. A repair boot runs no agent and reads no policy.
        packages_argument = (
            '' if repair_mode is None and self.package_installs_for(state)
            else ' ' + PACKAGES_OFF
        )
        boot_source['boot_args'] = (boot_args +
            ' ' + QUIET_BOOT_ARGUMENTS +
            ' init=/opt/desktop/overlay_init.py agent_platform.mode=' + mode +
            repair_argument + packages_argument + lower_argument + edition_argument).strip()
        if repair_mode == 'system-v1':
            config['machine-config'] = {
                'vcpu_count': 1,
                'mem_size_mib': 480,
                'smt': False,
            }
        else:
            super().configure(state, config)
        size = self.size_of(state)
        config['machine-config']['mem_size_mib'] = size['guest_mib']
        config['machine-config']['vcpu_count'] = size['vcpus']
        if repair_mode != 'system-v1':
            # Free page reporting: the guest kernel reports its free pages, and the host takes them back. Without a
            # balloon a microVM keeps each page that it ever touched, so a computer held almost all of its
            # declared memory soon after its first boot. The balloon asks for no memory of its own
            # (`amount_mib` 0) and deflates when the guest runs short of memory. No statistics are polled: the
            # launch has no API socket to read them from.
            config['balloon'] = BALLOON
            if any(part.startswith('page_reporting.') for part in boot_args.split()):
                raise ProviderDenied('Conflicting guest page reporting argument.')
            boot_source['boot_args'] += ' ' + REPORTING_ORDER
            # The ComputerDensity can change the root of this boot. DeclaredDensity changes nothing, so each computer
            # boots its own root drive.
            self.computer_density().configure_root(state, config)

    def jailer_arguments(self, state):
        if state.get('repair_mode') == 'system-v1':
            return []
        return super().jailer_arguments(state)

    def launch_prefix(self, state):
        if state.get('repair_mode') == 'system-v1':
            return EncryptedJailerBackend.launch_prefix(self, state)
        return super().launch_prefix(state)

    def storage_profile(self, state):
        return {**super().storage_profile(state), 'format': 'overlayfs-v1'}

    @staticmethod
    def _limits(size):
        return {'memory.max': str(size['host_mib'] * 1024 * 1024), 'memory.swap.max': '0',
                'pids.max': '128', 'cpu.max': size['cpu_max']}

    def resource_limits(self):
        """The provider's default limits: the smallest member size in member sizing."""
        return self._limits(RESOURCE_PROFILES[self.resource_profile])

    def resource_limits_for(self, state):
        """The cgroup limits for this generation, from its bound size."""
        return self._limits(self.size_of(state))

    def retirement_confirmed(self, state, generation):
        """Reconcile an old placement against the authenticated current journal.

        A later prepared guest need not be stopped to prove the old one retired.
        Journal progress alone is insufficient while old host resources remain.
        """
        if not 1 <= generation <= state.get('last_fenced_generation', 0) < state['generation']:
            return False
        old = {**state, 'generation': generation}
        return (not self.running(old)
                and not Path('/run/netns', browser_network.namespace(old)).exists()
                and not Path('/dev/mapper', self.mapping_name(old)).exists()
                and not self.guard_socket(old).exists())

    def unstarted_retirement_confirmed(self, state, generation):
        """Prove local absence for the exact next, never-started generation.

        A prepared guardian or leftover jail prevents this observation.
        """
        if (type(generation) is not int or state.get('state') != 'stopped'
                or generation != state.get('generation', -2) + 1):
            return False
        old = {**state, 'generation': generation}
        paths = (self.cgroup(old), self.jail(old).parent, self.guard_socket(old),
                 Path('/run/netns', browser_network.namespace(old)),
                 Path('/dev/mapper', self.mapping_name(old)))
        return all(not path.exists() and not path.is_symlink() for path in paths)

    @backend_start_observed
    def start(self, state):
        from .desktop_preparation import placement_path, record_placement
        if state.get('repair_mode') == 'system-v1':
            # A repair boot has no supervisor placement. An earlier record would name a generation before
            # the repair's, and the install upgrade's writer-exclusion check then refused every activation.
            placement_path(self, state['owner']).unlink(missing_ok=True)
            EncryptedJailerBackend.start(self, state)
            self.wait_console(state, 'OVERLAY_REPAIR_READY', timeout=35)
            return
        # One closed line with the seconds of each boot step.
        steps, started = {}, time.monotonic()

        def step(name):
            steps[name] = round(time.monotonic() - started - sum(steps.values()), 3)

        authority_config = renewal_configuration(self.root, state['owner'])
        if authority_config is not None:
            record_placement(self, state, authority_config)
        self.jail(state).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        step('placement')
        fixture = Path(__file__).resolve().parents[1] / 'scripts/browser_fixture_site.py'
        network_options = {}
        private_handles = getattr(self, 'network_fixture_processes', None)
        if private_handles is not None:
            if type(private_handles) is not dict:
                raise ProviderDenied('Private fixture process registry conflicts.')
            network_options['on_started'] = lambda process: private_handles.__setitem__(self.jail_id(state), process)
        browser_network.create_network(
            state,
            self.fixture_log(state),
            fixture,
            fixture_dns=getattr(self, 'hostname_egress', None) is None,
            **network_options,
        )
        step('network')
        if getattr(self, 'hostname_egress', None) is not None:
            self.hostname_egress.start(state)
        step('egress')
        EncryptedJailerBackend.start(self, state)
        step('vm_start')
        if state.get('boot_mode') != 'automated':
            self.wait_console(state, 'DESKTOP_RELAY_READY', timeout=35, probe=lambda: self.relay_listens(state, 5900))
        step('desktop_relay')
        self.wait_console(state, 'BROWSER_RELAY_READY', timeout=35, probe=lambda: self.relay_listens(state, 5000))
        step('browser_relay')
        def retain(process):
            # Failed readiness must retain the original child handle so
            # generation fencing can independently confirm its retirement.
            self.guardians[self.jail_id(state)] = process
        process = browser_network.start_guardian(state, self.root, self.audit_socket, self.guard_socket(state),
                                                  on_started=retain,
                                                  authority_config=authority_config,
                                                  mandatory_routes=self.mandatory_routes,
                                                  route_authority=self.route_authority,
                                                  readiness_timeout=GUARDIAN_READINESS_SECONDS,
                                                  hostname_egress_config=(
                                                      self.hostname_egress.guardian_configuration(state)
                                                      if getattr(self, 'hostname_egress', None) is not None
                                                      else None))
        self.guardians[self.jail_id(state)] = process
        step('guardian')

        # docs/editions.md: an extension may add start work of its own to a started computer (``computer.started``).
        # Such work is optional: its hook reports its own failure, and it does not prevent an authorized boot.
        from .extensions import run
        run('computer.started', backend=self, state=state)
        step('started_hooks')
        logging.getLogger(__name__).warning('Boot steps: generation=%s %s', state.get('generation'),
                                            json.dumps(steps, separators=(',', ':')))

    def relay_listens(self, state, port):
        """Whether a relay of the guest accepts a connection on its fixed port. The guest writes the console marker
        too, so this answer is worth the same: a readiness hint, never an authority."""
        from .unix_peer import connect_jail_socket
        try:
            with connect_jail_socket(self.jail(state) / 'browser.vsock', timeout=2) as connection:
                connection.sendall(f'CONNECT {port}\n'.encode())
                return connection.recv(3) == b'OK '
        except (OSError, ProviderDenied):
            return False

    def prepare_stop(self, state):
        """Flush browser UX state while the current journal still reads running."""
        # docs/editions.md: an extension may withdraw work of its own before the stop (``computer.stopping``). Its hook
        # reports its own failure, and it does not obstruct the operating-system fence.
        from .extensions import run
        run('computer.stopping', backend=self, state=state)
        self.flush_browser(state)

    def flush_browser(self, state):
        """Ask the guest's browser controller to close Chromium and keep its selected page.

        Before a fence it keeps browser UX state, and the controller starts Chromium again at its next command.
        True when the guest said it flushed. A guest UX request, never a control: a failure obstructs neither the fence nor a rest."""
        console = self.jail(state).parent / 'console.log'
        if (state.get('repair_mode') == 'system-v1' or not console.exists()
                or not console_scan(console, ('BROWSER_RELAY_READY',))[0]
                or not self.running(state)):
            return False
        try:
            reply = self.browser_fence_flush(self.jail(state) / 'browser.vsock', dict(BROWSER_FENCE_REQUEST))
            if reply != {'flushed': True}:
                raise ProviderDenied('Guest browser flush unavailable.')
            return True
        except Exception as exc:
            logging.getLogger(__name__).warning('Browser flush unavailable: %s', type(exc).__name__)
            return False


def edition_root(edition):
    """docs/editions.md amendment of 2026-11-25: the root image that an edition boots. The open edition boots only the
    Community root, and the commercial edition only the root of its providers part ``image_roots``. A tree
    without the part, and any other value, refuse."""
    if edition == OPEN:
        return DesktopBackend.COMMUNITY_ROOT_SHA
    if edition == COMMERCIAL:
        from .edition import EDITION_ENVIRONMENT, EditionRefused
        from .extensions import provided
        try:
            roots = provided('image_roots', {EDITION_ENVIRONMENT: COMMERCIAL})
        except EditionRefused:
            roots = None
        if roots is None:
            raise ProviderDenied('This edition has no root image.')
        return roots.ROOT_SHA
    raise ProviderDenied('Unknown edition.')


def select_edition_root(edition):
    """Pin the desktop backend of this process to the root image of ``edition`` (:func:`edition_root`), and its
    revision with it. The provider stages, checks and boots only the artifact whose SHA-256 is ``ROOT_SHA``, so a
    process of one edition refuses the root of the other. This is an application guard on the image choice."""
    DesktopBackend.ROOT_SHA = edition_root(edition)
    DesktopBackend.image_revision = desktop_image_revision(DesktopBackend.ROOT_SHA, DesktopBackend.KERNEL_SHA)


# The edition of this tree, never of DEZK_EDITION: a commercial tree boots its own root also when
# DEZK_EDITION=open is set by hand, and the dezk tree boots the Community root.
select_edition_root(own_edition())


class _ExistingDesktopRetirement:
    """Only leaf observations; no backend construction or effect capability."""
    from .firecracker import JailerBackend as _Jailer
    jail_id = _Jailer.jail_id
    jail = _Jailer.jail
    cgroup = _Jailer.cgroup
    running = _Jailer.running
    del _Jailer
    mapping_name = EncryptedJailerBackend.mapping_name
    retirement_confirmed = DesktopBackend.retirement_confirmed
    unstarted_retirement_confirmed = DesktopBackend.unstarted_retirement_confirmed

    def __init__(self, root):
        from .original_baseline_exclusion import canonical_root, private_directory, private_file
        if os.geteuid() != 0:
            raise ProviderDenied('Root existing retirement reader required.')
        self.root = canonical_root(root)
        self._root_identity = private_directory(self.root)
        self.guard_parent = self.root.parent / 'run'
        self._guard_identity = private_directory(self.guard_parent)
        profile = self.root / 'desktop-resource-profile'
        before = private_file(profile) if os.path.lexists(profile) else None
        self._resource_identity = before
        self._resource_bytes = private_regular(profile)
        selected = desktop_resource_profile(self.root)
        after = private_file(profile) if os.path.lexists(profile) else None
        if before != after:
            raise ProviderDenied('Existing resource profile changed.')
        self.image_revision = DesktopBackend.image_revision
        if selected == 'browser':
            self.image_revision += ':resource-browser-adr0031'
        elif selected == 'small':
            self.image_revision += SIZE_LABEL.format('small')
        self.check()

    def check(self):
        from .original_baseline_exclusion import private_directory, private_file
        profile = self.root / 'desktop-resource-profile'
        resource_identity = private_file(profile) if os.path.lexists(profile) else None
        if (os.geteuid() != 0 or private_directory(self.root) != self._root_identity
                or private_directory(self.guard_parent) != self._guard_identity
                or resource_identity != self._resource_identity
                or private_regular(profile) != self._resource_bytes):
            raise ProviderDenied('Existing retirement paths changed.')

    def guard_socket(self, state):
        self.check()
        return self.guard_parent / f"guard-{state['uid']}-{state['generation']}.sock"

    def storage_profile(self, state):
        raise ProviderDenied('Existing recorded storage profile required.')
