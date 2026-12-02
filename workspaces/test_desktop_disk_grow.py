"""Workspace disk by computer size, grown only on an upgrade (ADR 0139 amendment 2026-10-15).

These are application-guard tests with synthetic disks and a recorded audit
service. They do not qualify dm-crypt, ext4 resizing, or guest isolation.
"""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.test import SimpleTestCase

from .browser_provider import BrowserBackend
from .desktop_provider import MEMBER_SIZES, DesktopBackend
from .encrypted_disks import DiskGrowFailed
from .firecracker import LocalWorkspaceStore, Owner, ProviderDenied

GIB = 1024 ** 3
LEGACY = 1 * GIB
DISKS = {'small': 20 * GIB, 'medium': 40 * GIB, 'large': 80 * GIB}
MARKER = b'member data kept across a disk grow'


class RecordedAudit:
    """The audit sink's reserve and finish contract, recorded."""

    def __init__(self):
        self.events = {}
        self.calls = []
        self.available = True

    def __call__(self, request):
        self.calls.append(request)
        if not self.available:
            raise ProviderDenied('Audit capacity unavailable.')
        if request['action'] == 'reserve':
            old = self.events.get(request['event'])
            if old is not None and old['metadata'] != request['metadata']:
                raise ProviderDenied('Conflicting audit reservation.')
            self.events.setdefault(request['event'], {'metadata': request['metadata'], 'outcome': 'reserved'})
            return request['event']
        if request['action'] == 'finish':
            old = self.events.get(request['event'])
            if old is None or old['outcome'] not in ('reserved', request['outcome']):
                raise ProviderDenied('Unknown or conflicting reservation.')
            old['outcome'] = request['outcome']
            return True
        raise AssertionError(request)


class SizedDiskBackend:
    """A provider test double with sparse files for disks. It shares the
    desktop provider's disk sizes; it is not an isolation boundary."""
    image_revision = 'disk-grow-image:resource-small-adr0139'

    def __init__(self, root, sizes, audit):
        self.root = Path(root)
        self.sizes = sizes
        self.audit = audit
        self.grows = []
        self.fail = None
        self.live = set()

    def image_revision_for(self, owner):
        return f"disk-grow-image:resource-{self.sizes.get(owner['subject'], 'small')}-adr0139"

    def size(self, state):
        return state['image'].rsplit(':resource-', 1)[1].split('-')[0]

    def allocate_uid(self):
        return 100000

    def storage_profile(self, state):
        return {'schema': 1, 'format': 'overlayfs-v1', 'lower_digest': '11' * 32,
                'architecture': 'x86_64', 'kernel_digest': '22' * 32, 'cpu_template': 'none',
                'owner': state['owner'], 'disk_generation': state['disk_generation']}

    def disk(self, state):
        return self.root / 'disks' / f"{state['owner']['workspace']}-{state['disk_generation']}.crypt"

    def new_disk_bytes(self, state):
        return DISKS[self.size(state)]

    def disk_bytes_for(self, state):
        return self.new_disk_bytes(state)

    def create_disk(self, state, size=None):
        path = self.disk(state)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        with path.open('wb') as out:
            out.write(MARKER)
            out.truncate(self.new_disk_bytes(state) if size is None else size)
        path.chmod(0o600)
        return self.disk_identity(state)

    def disk_identity(self, state):
        info = self.disk(state).stat()
        return {'device': info.st_dev, 'inode': info.st_ino, 'bytes': info.st_size}

    def disk_audit(self, request):
        return self.audit(request)

    def grow_disk(self, state, old_bytes, new_bytes):
        reserved = [call for call in self.audit.calls if call['action'] == 'reserve']
        assert reserved and reserved[-1]['metadata']['new_bytes'] == new_bytes, 'audit before effect'
        self.grows.append((old_bytes, new_bytes))
        path = self.disk(state)
        with path.open('r+b') as out:
            out.truncate(new_bytes)
        if self.fail is not None:
            rolled_back, self.fail = self.fail, None
            if rolled_back:
                with path.open('r+b') as out:
                    out.truncate(old_bytes)
            raise DiskGrowFailed('Disk grow failed.', rolled_back=rolled_back)
        return self.disk_identity(state)

    def start(self, state):
        self.live.add(state['generation'])

    def running(self, state):
        return state['generation'] in self.live

    def fence(self, state):
        self.live.discard(state['generation'])


class _StoreDiskGrowFixture:
    """A local workspace store whose backend grows a sized disk under a recorded audit."""

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / 'provider'
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.sizes = {}
        self.audit = RecordedAudit()
        self.backend = SizedDiskBackend(self.root, self.sizes, self.audit)
        self.store = LocalWorkspaceStore(self.root, self.backend)
        self.state = self.store.provision(self.owner, uuid4())

    def resize(self, size):
        self.sizes[str(self.owner.subject)] = size

    def cold_boot(self):
        state = self.store.inspect(self.owner)
        state = self.store.boot(self.owner, uuid4(), state['generation'])
        return self.store.stop(self.owner, state['generation'])

    def disk_bytes(self):
        return self.backend.disk(self.state).stat().st_size

    def data_kept(self):
        with self.backend.disk(self.state).open('rb') as source:
            return source.read(len(MARKER)) == MARKER

    def outcomes(self):
        return [(event['metadata']['old_bytes'], event['metadata']['new_bytes'], event['outcome'])
                for event in self.audit.events.values()]


class StoreDiskGrowTests(_StoreDiskGrowFixture, SimpleTestCase):
    # An extension tests its own pending grow (docs/editions.md).

    def test_an_upgrade_grows_once_with_an_audit_record_and_keeps_the_data(self):
        self.resize('medium')
        state = self.cold_boot()
        self.assertEqual(self.backend.grows, [(DISKS['small'], DISKS['medium'])])
        self.assertEqual(state['disk_identity']['bytes'], DISKS['medium'])
        self.assertNotIn('disk_grow', state)
        self.assertEqual(self.outcomes(), [(DISKS['small'], DISKS['medium'], 'created')])
        event = next(iter(self.audit.events.values()))['metadata']
        self.assertEqual((event['owner'], event['disk_generation']), (self.owner.fields(), 1))
        self.cold_boot()
        self.cold_boot()
        self.assertEqual(len(self.backend.grows), 1)
        self.assertEqual(len(self.audit.events), 1)
        self.assertTrue(self.data_kept())

    def test_a_downgrade_keeps_the_larger_disk(self):
        self.resize('large')
        self.cold_boot()
        for size in ('medium', 'small'):
            self.resize(size)
            state = self.cold_boot()
            self.assertEqual(state['disk_identity']['bytes'], DISKS['large'])
        self.assertEqual(self.disk_bytes(), DISKS['large'])
        self.assertEqual(self.backend.grows, [(DISKS['small'], DISKS['large'])])
        self.assertEqual(len(self.audit.events), 1)

    def test_a_rolled_back_grow_boots_the_old_disk_and_records_the_failure(self):
        self.resize('medium')
        self.backend.fail = True
        state = self.store.boot(self.owner, uuid4(), 0)
        self.assertEqual(state['state'], 'running')
        self.assertEqual(state['disk_identity']['bytes'], DISKS['small'])
        self.assertEqual(self.disk_bytes(), DISKS['small'])
        self.assertTrue(self.data_kept())
        self.assertNotIn('disk_grow', self.store.inspect(self.owner))
        self.assertEqual(self.outcomes(), [(DISKS['small'], DISKS['medium'], 'denied')])
        # The next cold boot tries again under its own audit event.
        self.store.stop(self.owner, state['generation'])
        state = self.cold_boot()
        self.assertEqual(state['disk_identity']['bytes'], DISKS['medium'])
        self.assertEqual(sorted(outcome for *_, outcome in self.outcomes()), ['created', 'denied'])
        self.assertTrue(self.data_kept())

    def test_a_grow_that_cannot_roll_back_refuses_the_boot_and_resumes_next_time(self):
        self.resize('medium')
        self.backend.fail = False
        with self.assertRaises(DiskGrowFailed):
            self.store.boot(self.owner, uuid4(), 0)
        state = self.store.inspect(self.owner)
        self.assertEqual(state['state'], 'stopped')
        self.assertEqual(state['generation'], 0)
        self.assertEqual(state['disk_grow']['to'], DISKS['medium'])
        self.assertEqual(self.outcomes(), [(DISKS['small'], DISKS['medium'], 'reserved')])
        self.assertEqual(self.backend.live, set())
        # The same pending grow and audit event finish on the next attempt,
        # even after the administrator moved the member back down.
        self.resize('small')
        state = self.store.boot(self.owner, uuid4(), 0)
        self.assertEqual(state['disk_identity']['bytes'], DISKS['medium'])
        self.assertEqual(self.outcomes(), [(DISKS['small'], DISKS['medium'], 'created')])
        self.assertTrue(self.data_kept())


    def test_a_conflicting_grow_record_fails_closed(self):
        state = self.store._load(self.owner)
        for record in ({'event': str(uuid4()), 'from': LEGACY, 'to': DISKS['medium']},
                       {'event': str(uuid4()), 'from': DISKS['small'], 'to': DISKS['small']},
                       {'event': str(uuid4()), 'from': DISKS['small'], 'to': DISKS['large'], 'failed': False},
                       {'event': str(uuid4()), 'from': DISKS['small'], 'to': DISKS['large'], 'extra': 1}):
            with self.subTest(record=record):
                self.store._save(self.owner, {**state, 'disk_grow': record})
                with self.assertRaises(ProviderDenied):
                    self.store.boot(self.owner, uuid4(), 0)
        self.assertEqual(self.backend.grows, [])


class DesktopDiskBytesTests(SimpleTestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        fstat = os.fstat
        owner = patch('workspaces.desktop_provider._profile_fstat',
                      side_effect=lambda fd: SimpleNamespace(st_uid=0, st_mode=fstat(fd).st_mode))
        owner.start()
        self.addCleanup(owner.stop)

        def parent_init(backend, root, *args, **kwargs):
            backend.root = Path(root)
        initializer = patch.object(BrowserBackend, '__init__', autospec=True, side_effect=parent_init)
        initializer.start()
        self.addCleanup(initializer.stop)

    def test_each_size_names_its_disk_and_other_profiles_keep_one_gib(self):
        sized = DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile='small')
        base = sized.image_revision[:-len(':resource-small-adr0139')]
        for size, expected in DISKS.items():
            with self.subTest(size=size):
                state = {'image': f'{base}:resource-{size}-adr0139'}
                self.assertEqual(sized.new_disk_bytes(state), expected)
                self.assertEqual(sized.disk_bytes_for(state), expected)
                self.assertEqual(MEMBER_SIZES[size]['disk_gib'] * GIB, expected)
        self.assertEqual(sized.disk_sizes(), frozenset({LEGACY, *DISKS.values()}))
        with self.assertRaises(ProviderDenied):
            sized.disk_bytes_for({'image': base + ':resource-tiny-adr0139'})
        compact = DesktopBackend(self.root / 'compact', '/artifacts', None, '/audit')
        self.assertEqual(compact.disk_bytes_for({}), LEGACY)
        self.assertEqual(compact.disk_sizes(), frozenset({LEGACY}))

    def test_the_audit_goes_to_the_providers_audit_service(self):
        backend = DesktopBackend(self.root, '/artifacts', None, '/audit', resource_profile='small')
        backend.audit_socket = '/audit'
        with patch('workspaces.service_rpc.rpc', return_value=True) as rpc:
            self.assertIs(backend.disk_audit({'action': 'finish'}), True)
        rpc.assert_called_once_with('/audit', {'action': 'finish'})
