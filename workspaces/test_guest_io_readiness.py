"""Application failure injection for host setup; not OS or VM qualification."""
import copy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
import os

from scripts.prepare_guest_io import LinuxGuestIoHost, prepare, main
from workspaces.firecracker import ProviderDenied
from workspaces.firecracker_host import guest_io_readiness


def profile():
    return {'schema': 1, 'parent': '/sys/fs/cgroup/agent-platform-m1', 'device': 7, 'inode': 19,
            'root_io_enabled': True, 'available_controllers': ['cpu','io','memory','pids'],
            'enabled_controllers': ['cpu','memory','pids'], 'ready': False}


class FakeHost:
    def __init__(self):
        self.value = profile(); self.writes = []
    def snapshot(self): return copy.deepcopy(self.value)
    def enable_io(self, observed):
        self.writes.append(observed)
        self.value['enabled_controllers'].append('io')
        self.value['ready'] = True


class GuestIoSetupTests(TestCase):
    def test_inspection_is_read_only_and_enable_is_additive_and_idempotent(self):
        host = FakeHost()
        result = prepare(host)
        self.assertFalse(result['passed']); self.assertEqual(host.writes, [])
        result = prepare(host, enable=True)
        self.assertTrue(result['passed']); self.assertTrue(result['write_completed'])
        self.assertEqual(len(host.writes), 1)
        self.assertEqual(set(result['after']['enabled_controllers']), {'cpu','memory','pids','io'})
        self.assertTrue(prepare(host, enable=True)['passed'])
        self.assertEqual(len(host.writes), 1)

    def test_missing_host_prerequisite_never_requests_a_write(self):
        for field, value in (('root_io_enabled', False), ('available_controllers', ['cpu','memory','pids'])):
            host = FakeHost(); host.value[field] = value
            result = prepare(host, enable=True)
            self.assertFalse(result['passed']); self.assertFalse(result['write_requested'])
            self.assertEqual(host.writes, [])

    def test_write_and_post_observation_failures_do_not_rollback_or_claim_success(self):
        host = FakeHost(); host.enable_io = Mock(side_effect=OSError('private canary'))
        result = prepare(host, enable=True)
        self.assertFalse(result['passed']); self.assertTrue(result['write_requested'])
        self.assertFalse(result['write_completed']); self.assertEqual(result['error_class'], 'OSError')
        self.assertNotIn('private canary', str(result))
        for after in (ProviderDenied('gone'), {**profile(), 'ready': True, 'inode': 20},
                      {**profile(), 'ready': True, 'enabled_controllers': ['io']}):
            host = Mock(); host.snapshot.side_effect = [profile(), after]
            result = prepare(host, enable=True)
            self.assertFalse(result['passed']); self.assertTrue(result['write_completed'])
            host.enable_io.assert_called_once()

    def test_linux_write_is_one_additive_operation_bound_to_directory_identity(self):
        opened = []
        def open_file(path, flags, **kwargs):
            opened.append((path, flags, kwargs)); return 10 if len(opened)==1 else 11
        directory = Mock(st_dev=7, st_ino=19)
        control = Mock(st_mode=0o100644, st_dev=7)
        with patch('scripts.prepare_guest_io.os.open', side_effect=open_file), \
             patch('scripts.prepare_guest_io.os.fstat', side_effect=[directory, control]), \
             patch('scripts.prepare_guest_io.os.write', return_value=3) as write, \
             patch('scripts.prepare_guest_io.os.close'):
            LinuxGuestIoHost().enable_io(profile())
            write.assert_called_once_with(11, b'+io')
            self.assertEqual(opened[1][0], 'cgroup.subtree_control')
            self.assertEqual(opened[1][2], {'dir_fd': 10})
            self.assertTrue(all(flags & os.O_NOFOLLOW for _, flags, _ in opened))
        with patch('scripts.prepare_guest_io.os.open', return_value=10), \
             patch('scripts.prepare_guest_io.os.fstat', return_value=Mock(st_dev=7, st_ino=20)), \
             patch('scripts.prepare_guest_io.os.write') as write, \
             patch('scripts.prepare_guest_io.os.close'):
            with self.assertRaises(ProviderDenied): LinuxGuestIoHost().enable_io(profile())
            write.assert_not_called()

    def test_existing_report_refuses_before_any_host_observation_or_effect(self):
        with TemporaryDirectory() as name:
            report = Path(name)/'report.json'; report.write_text('preserve')
            with patch('scripts.prepare_guest_io.os.geteuid', return_value=0), \
                 patch('scripts.prepare_guest_io.LinuxGuestIoHost') as host:
                with self.assertRaises(FileExistsError): main(['--enable','--report',str(report)])
                host.assert_not_called()
            self.assertEqual(report.read_text(), 'preserve')


class GuestIoReadinessTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(); self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root/'cgroup.controllers').write_text('cpu io memory pids')
        (self.root/'cgroup.subtree_control').write_text('cpu io memory pids')
        self.parent = self.root/'agent-platform-m1'; self.parent.mkdir()
        (self.parent/'cgroup.controllers').write_text('cpu io memory pids')
        (self.parent/'cgroup.subtree_control').write_text('cpu memory pids')
        device = self.root.stat().st_dev
        self.mount = f'17 1 {os.major(device)}:{os.minor(device)} / {self.root} rw - cgroup2 cgroup rw\n'
    def read(self): return guest_io_readiness(self.root, mountinfo=self.mount)

    def test_readiness_distinguishes_available_from_delegated_without_writes(self):
        result = self.read()
        self.assertFalse(result['ready']); self.assertTrue(result['root_io_enabled'])
        self.assertIn('io', result['available_controllers'])
        self.assertEqual((self.parent/'cgroup.subtree_control').read_text(), 'cpu memory pids')
        (self.parent/'cgroup.subtree_control').write_text('cpu io memory pids')
        self.assertTrue(self.read()['ready'])
        (self.root/'cgroup.subtree_control').write_text('cpu memory pids')
        self.assertFalse(self.read()['ready'])
