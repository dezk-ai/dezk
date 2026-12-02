"""Closed storage input and trusted preflight fake; no live profile or service."""
from dataclasses import FrozenInstanceError, replace
from pathlib import Path, PureWindowsPath
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from runtime_storage import STORAGE_MODES, StorageSelection, selection_class, storage_profile_fields
from testing.edition_test_support import as_open_edition


class FakeStoragePreflight:
    """The closed caller seam before the production selector or caller is wired."""

    def __init__(self, result, error=None):
        self.result, self.error, self.calls = result, error, []

    def __call__(self, selection, *, state_root, durable_backup, alerts, hostname_egress_mode):
        self.calls.append((selection, state_root, durable_backup, alerts, hostname_egress_mode))
        if self.error is not None:
            raise self.error
        return self.result


class StorageSelectionTests(TestCase):


    def test_checked_result_is_distinct_and_replace_keeps_validation(self):
        requested = StorageSelection()
        checked = replace(requested, control_plane_db='pilot-postgresql',
                          control_plane_database_profile=Path('/private/selected-profile'))
        self.assertEqual(requested, StorageSelection())
        self.assertEqual(checked.control_plane_database_profile, Path('/private/selected-profile'))
        with self.assertRaises(FrozenInstanceError):
            checked.control_plane_db = 'postgresql'
        with self.assertRaisesRegex(ValueError, 'storage selection'):
            replace(checked, control_plane_db='fallback')


class StoragePreflightTests(TestCase):
    def setUp(self):
        from contextlib import ExitStack
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.order = []
        targets = {
            'maintenance': 'control_plane.database_launch.require_no_database_maintenance',
            'control': 'control_plane.database_launch.check_control_plane_launch',
            'alerts': 'workspaces.alert_selection.check_alert_launch',
            'observation': 'workspaces.network_observation_launch.check_observation_launch',
        }
        self.selectors = {}
        for name, target in targets.items():
            selector = self.stack.enter_context(patch(target))
            selector.side_effect = lambda *args, name=name: self.order.append((name, args))
            self.selectors[name] = selector
        self.root = Path('/synthetic/state')
        self.options = dict(state_root=self.root, durable_backup=True, alerts=True,
                            hostname_egress_mode='none')

    def call(self, selection=None, **options):
        from runtime_storage import check_storage
        return check_storage(selection or selection_class()(), **{**self.options, **options})

    def selected(self, name, result):
        def select(*args):
            self.order.append((name, args))
            return result
        self.selectors[name].side_effect = select


    def test_early_refusals_preserve_message_and_stop_later_selectors(self):
        cases = [
            (selection_class()(control_plane_db='postgresql'), 'control', {},
             'The protected control-plane selection conflicts with the launch mode.', ['maintenance', 'control']),
            (selection_class()(control_plane_db='pilot-postgresql'), None, {},
             'The configured PostgreSQL requires its protected launch selection.', ['maintenance', 'control']),
            (selection_class()(), 'alerts', {'alerts': False},
             'Selected alert storage requires the alert service.', ['maintenance', 'control', 'alerts']),
            (selection_class()(), None, {},
             'Member notifications need their PostgreSQL profile; the alert service does not start without it.',
             ['maintenance', 'control', 'alerts']),
        ]
        self.refusal_checks(cases)
        # docs/editions.md: the storage member of a launch service checks after the alerts; the open edition has none.
        # The suite of an extension checks the order with its members.
        with as_open_edition():
            self.observation_order_checks(())
        # docs/editions.md: the fresh leaf selection reads the added members from the part leaves;
        # without an extension it has only the members of the core, so it refuses each other service.
        from workspaces import current_leaf_selection
        self.stack.close()  # The selectors of the cases above are patches; these calls are the real ones.
        with patch('workspaces.extensions.provided', return_value=None) as provided:
            self.assertEqual(set(current_leaf_selection._leaves()), {'network-observation'})
        provided.assert_called_once_with('leaves')

    def refusal_checks(self, cases):
        """Each case ``(requested, selected, options, message, order)`` refuses with exactly ``message`` after the
        selectors of ``order``, and the selector ``selected`` gives a selection."""
        from workspaces.firecracker import ProviderDenied
        for requested, selected, options, message, order in cases:
            with self.subTest(message=message):
                self.order.clear()
                for name in set(self.selectors) - {'maintenance'}:  # also a member that an extension's suite adds
                    self.selected(name, Path('selected') if name == selected else None)
                with self.assertRaises(ProviderDenied) as caught:
                    self.call(requested, **options)
                self.assertEqual(str(caught.exception), message)
                self.assertEqual([name for name, _ in self.order], order)

    def observation_order_checks(self, members):
        """An observation selection without the hostname egress world refuses after the selectors of the launch
        service storage ``members``."""
        self.refusal_checks([(selection_class()(), 'observation', {'hostname_egress_mode': None, 'alerts': False},
                              'Observation PostgreSQL requires the hostname egress world.',
                              ['maintenance', 'control', 'alerts', *members, 'observation'])])


class LauncherStorageTests(TestCase):
    def run_launcher(self, argv, fake):
        from contextlib import ExitStack
        import demo_runtime
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target in ('control_plane.database_launch.require_no_database_maintenance',
                       'workspaces.alert_selection.check_alert_launch'):
            stack.enter_context(patch(target))
        stack.enter_context(patch.object(demo_runtime.os, 'geteuid', return_value=0))
        stack.enter_context(patch.object(Path, 'is_file', return_value=True))
        stack.enter_context(patch.object(demo_runtime.os, 'close'))
        stack.enter_context(patch.dict('os.environ', {}, clear=True))
        stack.enter_context(patch.object(demo_runtime, 'check_storage', fake))
        lock = stack.enter_context(patch.object(demo_runtime, 'fixture_root_lock', return_value=100))
        state_lock = stack.enter_context(patch.object(demo_runtime, 'acquire_state_root', return_value=101))
        run = stack.enter_context(patch.object(demo_runtime, 'run'))
        return demo_runtime, lock, state_lock, run

    def test_supported_dev_start_uses_fake_and_applies_only_storage_result(self):
        argv = ['--root', '/synthetic/run', '--state-root', '/synthetic/state']
        checked = selection_class()(control_plane_db='pilot-postgresql',
                                    control_plane_database_profile=Path('/synthetic/selected'))
        fake = FakeStoragePreflight(checked)
        runtime, lock, state_lock, run = self.run_launcher(argv, fake)
        before = runtime.parse_args(argv, demo_mode='start')
        runtime.main(argv, demo_mode='start')
        after = run.call_args.args[0]
        self.assertEqual(fake.calls, [(before.composition.storage, Path('/synthetic/state'), True, True, 'allow-all')])
        self.assertEqual(after.composition, replace(before.composition, storage=checked))
        for name in storage_profile_fields():
            self.assertEqual(getattr(after, name), getattr(checked, name))
        self.assertEqual(after.control_plane_db, 'pilot-postgresql')
        lock.assert_called_once_with(Path('/synthetic/run'))
        state_lock.assert_called_once_with(Path('/synthetic/state'), wait=0)


    def test_preflight_refusal_precedes_every_lock_and_runtime_call(self):
        argv = ['--root', '/synthetic/run', '--state-root', '/synthetic/state']
        error = RuntimeError('protected selection refused')
        fake = FakeStoragePreflight(None, error)
        runtime, lock, state_lock, run = self.run_launcher(argv, fake)
        with self.assertRaises(RuntimeError) as caught:
            runtime.main(argv, demo_mode='start')
        self.assertIs(caught.exception, error)
        lock.assert_not_called()
        state_lock.assert_not_called()
        run.assert_not_called()
