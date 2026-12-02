"""Persistent launch selection checks, fixed refusals, and startup delivery.

These tests write the selection record directly.
"""
import hashlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))

from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .network_observation_fence import marker_path
from .network_observation_launch import check_observation_launch, launch_path, REFUSAL
from .current_leaf_selection import current_binding
from .network_observation_selection import canonical, publish_record
from .test_network_observation_database import ObservationProfileFixture, synthetic_root_metadata


class ObservationLaunchFixture(ObservationProfileFixture):
    """A selected observation store with a private profile."""

    def setUp(self):
        super().setUp()
        parent = self.root / 'hostname-egress'
        parent.mkdir(mode=0o700)
        self.source = parent / 'network-observations.sqlite3'
        self.source.mkdir(mode=0o700)
        self.receipt = self.selection_receipt()
        publish_record(marker_path(self.source), self.receipt)
        publish_record(self.source / 'selection.json', self.receipt)

    def selection_receipt(self):
        """The schema 3 receipt of a fresh selection of this profile; an extension's fixture gives a further schema."""
        return {'schema': 3, 'service': 'network-observation', 'backend': 'postgresql', 'source': str(self.source),
            'binding': current_binding(SimpleNamespace(**self.document), 'network-observation'),
            'operator': 'operator:fixture',
            'fresh': {'profile_sha256': hashlib.sha256(self.profile_path.read_bytes()).hexdigest(),
                      'bootstrap': {'attempt': str(self.root / 'bootstrap'), 'request_sha256': 'a' * 64,
                                    'outcome_sha256': 'b' * 64}}}

    def host(self):
        self.enterContext(synthetic_root_metadata(self.root))
        self.enterContext(patch('os.geteuid', return_value=0))
        store = self.enterContext(patch('workspaces.network_observation_launch.open_observation_store', return_value=Mock()))
        return store

    def select(self):
        """The selection record of this profile."""
        path = launch_path(self.root)
        publish_record(path, {'schema': 1, 'service': 'network-observation', 'profile_path': str(self.profile_path),
                              'selection_sha256': hashlib.sha256(canonical(self.receipt)).hexdigest(),
                              'operator': 'operator:fixture'})
        return path


class ObservationLaunchTests(ObservationLaunchFixture, SimpleTestCase):
    def test_selection_check_returns_the_exact_profile_and_refuses_another(self):
        store = self.host()
        path = self.select()
        before = path.read_bytes()
        self.assertNotIn(self.document['password'].encode(), before)
        self.assertEqual(check_observation_launch(self.root), self.profile_path)
        self.assertEqual(check_observation_launch(self.root, self.profile_path), self.profile_path)
        self.assertEqual(store.return_value.close.call_count, 2)
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root, self.root / 'other-profile')
        self.assertEqual(path.read_bytes(), before)

    def test_missing_invalid_private_profile_and_database_failure_refuse(self):
        store = self.host()
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        path = self.select()
        for change in ({'schema': True}, {'extra': 1}, {'selection_sha256': '0' * 64}):
            original = path.read_bytes()
            path.write_bytes(canonical(json.loads(original) | change))
            with self.subTest(change=change), self.assertRaisesMessage(ProviderDenied, REFUSAL):
                check_observation_launch(self.root)
            path.write_bytes(original)
        self.profile_path.chmod(0o644)
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        self.profile_path.chmod(0o600)
        store.side_effect = ProviderDenied('private connection detail')
        with self.assertRaisesMessage(ProviderDenied, REFUSAL) as error:
            check_observation_launch(self.root)
        self.assertNotIn('private connection detail', str(error.exception))
        self.assertNotIn(self.document['password'], str(error.exception))

    def test_symlink_public_selection_and_changed_receipt_refuse(self):
        self.host()
        path = self.select()
        path.chmod(0o644)
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        path.chmod(0o600)
        moved = path.with_name('other.json')
        path.rename(moved)
        path.symlink_to(moved)
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        path.unlink(); moved.rename(path)
        self.receipt['binding']['capacity'] += 1
        marker_path(self.source).write_bytes(canonical(self.receipt))
        (self.source / 'selection.json').write_bytes(canonical(self.receipt))
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)

    def test_unselected_sqlite_refuses_profiles_and_stale_or_partial_selection(self):
        self.host()
        self.select()
        marker_path(self.source).unlink()
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        (self.source / 'selection.json').unlink(); self.source.rmdir()
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root)
        launch_path(self.root).unlink()
        self.assertIsNone(check_observation_launch(self.root))
        with self.assertRaisesMessage(ProviderDenied, REFUSAL):
            check_observation_launch(self.root, self.profile_path)

    def test_persistent_startup_supplies_profile_without_repeated_wrapper_argument(self):
        import demo_runtime
        from runtime_storage import storage_fields
        self.host()
        self.select()
        args = SimpleNamespace(**dict.fromkeys(storage_fields()),
            root=self.root / 'run', state_root=self.root, web=False, interactive_seconds=0,
            composition=None, alerts=False,
            hostname_egress_mode='allow-all')
        observed = []
        def run(actual):
            observed.append(actual.observation_database_profile)
        def lock(*args, **kwargs):
            return os.open(self.profile_path, os.O_RDONLY)
        with patch.object(demo_runtime, 'parse_args', return_value=args), \
                patch.object(demo_runtime, 'fixture_root_lock', side_effect=lock), \
                patch.object(demo_runtime, 'acquire_state_root', side_effect=lock), \
                patch.object(demo_runtime, 'run', side_effect=run):
            demo_runtime.main([], demo_mode='service')
        self.assertEqual(observed, [self.profile_path])
        marker_path(self.source).unlink()
        with patch.object(demo_runtime, 'parse_args', return_value=args), \
                patch.object(demo_runtime, 'run') as start, \
                self.assertRaisesMessage(ProviderDenied, REFUSAL):
            demo_runtime.main([], demo_mode='service')
        start.assert_not_called()
