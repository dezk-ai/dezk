"""Source tests for B resource setup. Native filesystem proof is separate."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from guest.browser import downloads
from guest.desktop import overlay_init
from . import browser_download_capacity_contract as contract


class DownloadBudgetTests(TestCase):
    def test_closed_transport_rejects_missing_duplicate_and_client_fields(self):
        budget = contract.default_budget(contract.GIB)
        arg = contract.BUDGET_KEY + '=' + contract.encode_budget(budget)
        self.assertEqual(contract.decode_budget('root=/dev/vda ' + arg), budget)
        for command in ('', arg + ' ' + arg, contract.BUDGET_KEY, arg + '!'):
            with self.subTest(command=command), self.assertRaises(ValueError):
                contract.decode_budget(command)
        for change in ({'schema': True}, {'workspace_disk_bytes': True}, {'tenant': 'client'},
                       {'downloads_allocation_bytes': contract.GIB}, {'layout_revision': 'new'}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                contract.checked_budget({**contract.budget_mapping(budget), **change})

    def test_host_projects_only_fixed_budget_and_requires_existing_owner(self):
        state = {'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
                 'disk_identity': {'bytes': 20 * contract.GIB}}
        config = {'boot-source': {'boot_args': 'console=ttyS0'}}
        contract.add_budget_argument(state, config)
        decoded = contract.decode_budget(config['boot-source']['boot_args'])
        self.assertEqual(decoded.downloads_allocation_bytes, contract.GIB)
        self.assertFalse(any(value in config['boot-source']['boot_args'] for value in state['owner'].values()))
        for bad in ({**state, 'owner': {}}, {**state, 'disk_identity': {'bytes': 19 * contract.GIB}}):
            with self.assertRaises(ValueError):
                contract.add_budget_argument(bad, {})
        with self.assertRaises(ValueError):
            contract.add_budget_argument(state, config)


class DownloadPreservationTests(TestCase):


    def test_wrong_or_missing_mount_refuses_chrome(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary); target = root / 'Downloads'; target.mkdir()
            budget = contract.default_budget(contract.GIB)
            status = root / 'status'
            status.write_text(json.dumps({'result': {'outcome': 'ready', 'disk_identity': {'uuid': str(uuid4()), 'bytes': budget.workspace_disk_bytes}, 'budget_digest': contract.budget_digest(budget),
                'layout_revision': budget.layout_revision}, 'layout': {'desktop': False, 'budget': contract.budget_mapping(budget),
                'device': target.stat().st_dev, 'byte_capacity': budget.downloads_allocation_bytes, 'inode_capacity': 4096}}))
            # Ownership is supplied by this source fake, not a qualified guest mount.
            original = downloads.os.fstat
            def root_owned(fd):
                value = original(fd)
                return SimpleNamespace(st_mode=value.st_mode, st_uid=0)
            with mock.patch.object(downloads.os, 'fstat', side_effect=root_owned), self.assertRaises(downloads.Refused):
                downloads.verify_before_chrome(status, target)
            status.unlink()
            with self.assertRaises(OSError):
                downloads.verify_before_chrome(status, target)

    def test_desktop_refusal_keeps_home_access_and_precedes_recursive_alias(self):
        operations = overlay_init.SystemOperations(); events = []
        operations._existing_directory = lambda path: events.append(('directory', str(path)))
        operations._command = lambda *command: events.append(('bind', command))
        with mock.patch.object(overlay_init.subprocess, 'run', side_effect=lambda *a, **kw: events.append(('prepare', a, kw))):
            operations.bind_home()
        self.assertEqual(events[-2][0], 'prepare')
        self.assertIs(events[-2][2]['check'], False)
        self.assertEqual(events[-1], ('bind', ('/usr/bin/mount', '--rbind', '/run/workspace/home', '/home/ubuntu')))


class DownloadLaunchTests(TestCase):
    def test_failed_storage_guard_precedes_profile_and_chrome_effects(self):
        from testing.browser_chrome_test_support import load_relay
        relay = load_relay()
        browser = relay.Browser()
        with mock.patch.object(relay, 'verify_download_storage', side_effect=RuntimeError('refused')), \
                mock.patch.object(relay, 'clear_stale_profile_lock') as locks, \
                mock.patch.object(relay.os, 'pipe') as pipes, \
                mock.patch.object(relay.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, 'refused'):
                browser.start()
            locks.assert_not_called(); pipes.assert_not_called(); launch.assert_not_called()
