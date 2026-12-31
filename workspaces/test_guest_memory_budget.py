"""Default-profile guests are admitted under a host guest memory budget.

The store counts declared guest memory from the trusted image size label, or measured use where the
provider measures it (ADR 0287 rule 1, read here from a fake cgroup directory).
The simulated host is an application test double, not microVM qualification.
It does not measure resident memory or enforce a cgroup limit.
"""
import hashlib
import json
import os
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from django.test import SimpleTestCase

from .browser_provider import BrowserBackend
from .desktop_provider import (
    MEMBER_SIZES, SIZE_LABEL, DesktopBackend, desktop_host_memory_reserve,
)
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied, StartupCapacityUnavailable
from .test_firecracker import SimulatedHost

SMALL, MEDIUM, LARGE = (MEMBER_SIZES[size]['guest_mib'] for size in ('small', 'medium', 'large'))


class SizedHost(SimulatedHost):
    """Boot each owner at its assigned member size; no guest runs."""

    image_revision = 'test-image' + SIZE_LABEL.format('small')
    startup_preparation_limit = DesktopBackend.startup_preparation_limit
    guest_mib_of = DesktopBackend.guest_mib_of

    def __init__(self, budget):
        super().__init__()
        self.guest_memory_budget_mib = budget
        self.sizes = {}
        self.started = []

    def image_revision_for(self, owner):
        return 'test-image' + SIZE_LABEL.format(self.sizes.get(owner['workspace'], 'small'))

    def size_of(self, state):
        return DesktopBackend.size_of(SimpleNamespace(member_sizing=True), state)

    def storage_profile(self, state):
        # One root image under every size label, as the desktop provider has.
        return {'schema': 1, 'format': 'immutable-root-v1',
                'lower_digest': hashlib.sha256(b'test-root').hexdigest(),
                'architecture': 'unknown', 'kernel_digest': hashlib.sha256(b'test-kernel').hexdigest(),
                'cpu_template': 'none', 'owner': state['owner'], 'disk_generation': state['disk_generation']}

    def start(self, state):
        self.started.append(state['owner']['workspace'])
        super().start(state)


class StoreBudgetTests(SimpleTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.host = SizedHost(3 * SMALL)
        self.store = LocalWorkspaceStore(directory.name, self.host)

    def member(self, size='small'):
        owner = Owner(uuid4(), uuid4(), uuid4())
        self.host.sizes[str(owner.workspace)] = size
        self.store.provision(owner, uuid4())
        return owner

    def boot(self, owner, mode='desktop'):
        return self.store.boot(owner, uuid4(), self.store.inspect(owner)['generation'], boot_mode=mode)


    def test_the_advisory_check_does_not_count_the_owners_own_guest(self):
        """A room workspace's prepared guest is stopped before its turn boot."""
        owners = [self.member() for _ in range(3)]
        for owner in owners:
            self.boot(owner)
        before = self.store.inspect(owners[0])
        self.store.check_startup_capacity(owners[0])
        self.assertEqual(self.store.inspect(owners[0]), before)
        with self.assertRaises(StartupCapacityUnavailable):
            self.store.check_startup_capacity(self.member())
        self.host.guest_memory_budget_mib = None
        self.store.check_startup_capacity(self.member('large'))
        # ADR 0287 rule 1: a provider that measures its guests charges their measured use,
        # and can charge a custom boot_charge_mib for unmeasured boots.
        self.host.guest_memory_budget_mib = 3 * SMALL
        self.host.charged_mib = lambda state: SMALL // 4
        self.store.check_startup_capacity(self.member())
        self.host.boot_charge_mib = lambda state: 3 * SMALL
        with self.assertRaises(StartupCapacityUnavailable):
            self.store.check_startup_capacity(self.member())
        self.host.boot_charge_mib = None
        # ADR 0287 rule 4: at Red the host starts no computer although the charges fit;
        # below Red, and on a host that reads no level, the charges decide again.
        from .computer_density import ORANGE, RED
        level = [RED]
        self.host.computer_density = lambda: SimpleNamespace(level=lambda: level[0])
        with self.assertRaises(StartupCapacityUnavailable):
            self.store.check_startup_capacity(self.member())
        level[0] = ORANGE
        self.store.check_startup_capacity(self.member())
        # A density that holds its level gives its last reading for a start, in both directions.
        for held, read in ((RED, ORANGE), (ORANGE, RED)):
            self.host.computer_density = Mock(return_value=SimpleNamespace(
                level=Mock(return_value=held), start_level=Mock(return_value=read)))
            with self.assertRaises(StartupCapacityUnavailable) if read == RED else nullcontext():
                self.store.check_startup_capacity(self.member())
        self.host.computer_density = None
        self.store.check_startup_capacity(self.member())
        # docs/editions.md decision 2e: the open density charges the declared memory, rests nothing, boots the
        # squashfs, and is Red when the declared charges leave no space for one more small computer.
        from .computer_density import DeclaredDensity
        from .computer_density import GREEN
        clock = [0.0]
        density = DeclaredDensity(self.host, self.store.declared_demand_mib, clock=lambda: clock[0])
        self.host.computer_density = lambda: density
        self.assertEqual((density.charge_mib(self.store.inspect(owners[0])), density.rest(RED, True),
                          density.configure_root(before, {})), (SMALL, None, None))
        self.assertEqual(self.store.declared_demand_mib(), 3 * SMALL)
        with self.assertRaises(StartupCapacityUnavailable):
            self.store.check_startup_capacity(self.member())
        self.host.guest_memory_budget_mib, clock[0] = 5 * SMALL, 5
        self.assertEqual(density.level(), GREEN)
        density.demand, clock[0] = Mock(side_effect=ProviderDenied('Startup inventory unavailable.')), 10
        self.assertEqual(density.level(), GREEN)  # An unreadable demand keeps the last level.


    def test_an_invalid_budget_denies_every_boot(self):
        owner = self.member()
        for value in (0, -1, True, 4096.0, '4096'):
            self.host.guest_memory_budget_mib = value
            with self.assertRaises(ProviderDenied) as caught:
                self.boot(owner)
            self.assertNotIsInstance(caught.exception, StartupCapacityUnavailable)
        self.assertEqual(self.host.started, [])


class ProviderBudgetTests(SimpleTestCase):
    def setUp(self):
        from .computer_density import DeclaredDensity
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = self.root / 'desktop-host-memory-reserve'
        self.fstat = os.fstat
        for target in (
                patch('workspaces.desktop_provider._profile_fstat', side_effect=self.root_owned),
                patch('workspaces.desktop_provider.host_memory_gib', return_value=61),
                patch('workspaces.computer_density.host_density',
                      side_effect=lambda backend, reader=None: DeclaredDensity(backend)),
                patch.object(BrowserBackend, '__init__', autospec=True,
                             side_effect=lambda backend, root, *args, **kwargs: setattr(backend, 'root', Path(root)))):
            target.start()
            self.addCleanup(target.stop)

    def root_owned(self, descriptor):
        info = self.fstat(descriptor)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

    def backend(self, reserve=None):
        return DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile='small',
                              host_memory_reserve_gib=reserve)


    def test_the_managed_wake_rule_sets_the_budget_for_every_process_on_the_root(self):
        # 61 GiB minus 29 GiB, charged at the small size's 4,608/4,096 ratio, is 28 GiB.
        self.assertEqual(self.backend(29).guest_memory_budget_mib, 28 * 1024)
        self.assertEqual(self.backend().guest_memory_budget_mib, 28 * 1024)
        self.assertEqual(self.backend(13).guest_memory_budget_mib, 42 * 1024)
        self.assertEqual(desktop_host_memory_reserve(self.root), 13)
        # A density that measures cgroup use can override budget_mib (no /1.125 double count).
        measured = SimpleNamespace(
            charge_mib=lambda state: SMALL // 2,
            boot_charge_mib=lambda state: MEMBER_SIZES['small']['host_mib'],
            budget_mib=lambda available_gib: available_gib * 1024,
            level=lambda: 0,
            rest=lambda level, background: None,
            configure_root=lambda state, config: None,
        )
        with patch.object(DesktopBackend, 'computer_density', return_value=measured):
            self.assertEqual(self.backend(5).guest_memory_budget_mib, 56 * 1024)
            self.assertEqual(self.backend(5).boot_charge_mib({'image': 'test' + SIZE_LABEL.format('small')}),
                             MEMBER_SIZES['small']['host_mib'])

    def test_a_reserve_that_leaves_less_than_one_small_guest_refuses_the_provider(self):
        for reserve in (57, 61, 90):
            with self.assertRaisesMessage(ProviderDenied, 'leaves no guest memory'):
                self.backend(reserve)
        self.assertEqual(self.backend(56).guest_memory_budget_mib, 4 * 1024)

    def test_invalid_requests_and_records_fail_closed(self):
        for reserve in (0, -1, 65537, True, 29.0, '29'):
            with self.assertRaises(ProviderDenied):
                self.backend(reserve)
        for value in ({'schema': 1}, {'schema': 2, 'reserve_gib': 29},
                      {'schema': 1, 'reserve_gib': 0}, {'schema': 1, 'reserve_gib': '29'},
                      {'schema': 1, 'reserve_gib': 29, 'extra': 1}, []):
            self.config.write_text(json.dumps(value))
            self.config.chmod(0o600)
            with self.assertRaises(ProviderDenied):
                self.backend()

    def test_guest_size_comes_from_the_authenticated_label(self):
        backend = self.backend(29)
        for size, limits in MEMBER_SIZES.items():
            state = {'image': backend.image_revision_for(Owner(uuid4(), uuid4(), uuid4()))[:-len(
                SIZE_LABEL.format('small'))] + SIZE_LABEL.format(size)}
            self.assertEqual(backend.guest_mib_of(state, strict=True), limits['guest_mib'])
        unlabeled = {'image': DesktopBackend.image_revision}
        self.assertEqual(backend.guest_mib_of(unlabeled), LARGE)
        with self.assertRaises(ProviderDenied):
            backend.guest_mib_of(unlabeled, strict=True)
        # docs/editions.md decision 2e: the open DeclaredDensity charges the declared memory of a running computer, which
        # is never less than its use. The backend holds it here in every tree; an extension tests its own charge.
        from .computer_density import DeclaredDensity
        backend.density = DeclaredDensity(backend)
        group = self.root / 'cgroup'
        group.mkdir()
        mib = 2**20
        (group / 'memory.current').write_text(str(1000 * mib))
        (group / 'memory.swap.current').write_text(str(200 * mib))
        (group / 'memory.stat').write_text(f'anon {800 * mib}\nfile {400 * mib}\nkernel 0\n')
        running = {'state': 'running', 'image': DesktopBackend.image_revision + SIZE_LABEL.format('small')}
        booted = group.stat().st_ctime
        with patch.object(DesktopBackend, 'cgroup', return_value=group), \
                patch('workspaces.desktop_provider.time.time', return_value=booted + 59):
            self.assertEqual(backend.charged_mib(running), SMALL)
        with patch.object(DesktopBackend, 'cgroup', return_value=group), \
                patch('workspaces.desktop_provider.time.time', return_value=booted + 61):
            self.assertEqual(backend.charged_mib(running), SMALL)
