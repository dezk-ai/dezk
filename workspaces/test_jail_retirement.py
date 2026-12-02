"""Jail reclamation guards for a journal-confirmed retired generation."""

from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.test import SimpleTestCase

from .browser_provider import BrowserBackend
from .firecracker import JailerBackend, LocalWorkspaceStore, Owner, ProviderDenied


class RetirementHost(JailerBackend):
    image_revision = 'test-image'

    def __init__(self, root):
        self.root = Path(root)
        self.live = set()
        self.block_retirement = False

    def allocate_uid(self):
        return 100001

    def create_disk(self, state):
        return {'test_disk': state['owner']['workspace']}

    def start(self, state):
        self.live.add(state['generation'])

    def running(self, state):
        return state['generation'] in self.live

    def fence(self, state):
        self.live.discard(state['generation'])

    def jail_resources_absent(self, state):
        return not self.block_retirement and not self.running(state)


class JailRetirementTests(SimpleTestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.host = RetirementHost(self.temporary.name)
        self.store = LocalWorkspaceStore(self.temporary.name, self.host)
        self.owner = Owner(uuid4(), uuid4(), uuid4())
        self.store.provision(self.owner, uuid4())

    def boot_with_jail(self):
        state = self.store.boot(self.owner, uuid4(), 0)
        jail = self.host.jail(state)
        jail.mkdir(parents=True)
        (jail / 'rootfs').write_bytes(b'linked image')
        return state, jail.parent

    def test_stop_reclaims_jail_and_keeps_a_generation_reuse_marker(self):
        state, jail = self.boot_with_jail()
        stopped = self.store.stop(self.owner, state['generation'])
        self.assertEqual(stopped['last_fenced_generation'], state['generation'])
        self.assertFalse(jail.exists())
        self.assertEqual(self.host.retired_jail_generation(state), state['generation'])
        with self.assertRaisesRegex(ProviderDenied, 'already has host resources'):
            JailerBackend.start(self.host, state)

    def test_restart_reconciles_only_fenced_jails(self):
        state, jail = self.boot_with_jail()
        LocalWorkspaceStore(self.temporary.name, self.host)
        self.assertTrue(jail.exists())
        self.store.stop(self.owner, state['generation'])
        jail.mkdir(parents=True)
        (jail / 'console.log').write_text('old diagnostic')
        LocalWorkspaceStore(self.temporary.name, self.host)
        self.assertFalse(jail.exists())

    def test_attached_resource_defers_cleanup_until_restart(self):
        state, jail = self.boot_with_jail()
        self.host.block_retirement = True
        with self.assertLogs('workspaces.firecracker', level='WARNING'):
            self.store.stop(self.owner, state['generation'])
        self.assertTrue(jail.exists())
        self.assertEqual(self.host.retired_jail_generation(state), 0)
        self.host.block_retirement = False
        LocalWorkspaceStore(self.temporary.name, self.host)
        self.assertFalse(jail.exists())

    def test_guardian_socket_prevents_browser_jail_retirement(self):
        backend = BrowserBackend.__new__(BrowserBackend)
        backend.root = Path(self.temporary.name)
        state = {'owner': self.owner.fields(), 'uid': 100001, 'generation': 1}
        guard = backend.guard_socket(state)
        guard.write_bytes(b'live channel')
        jail = backend.jail(state).parent
        jail.mkdir(parents=True)
        with self.assertRaisesRegex(ProviderDenied, 'resources remain attached'):
            backend.retire_jail(state)
        self.assertTrue(jail.exists())
        guard.unlink()
        backend.retire_jail(state)
        self.assertFalse(jail.exists())
