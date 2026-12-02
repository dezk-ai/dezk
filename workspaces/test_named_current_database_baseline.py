"""The component requirements of the serving options, compiled before a manifest is read."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from scripts import current_database_baseline as selection
from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition


class NamedCurrentProfileTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.args = SimpleNamespace(root=self.root / 'next-run', state_root=self.root / 'state',
            model=True, web=True, node_authority=True, alerts=False, browser_tools=False,
            web_search=False, hostname_egress_mode=None, control_plane_db='pilot-postgresql')

    def test_complete_actual_option_set_is_compiled_before_loading(self):
        # docs/editions.md: a launch service gives the member table of its edition (the launch part
        # baseline_members); without the service a start has only the open members.
        with as_open_edition():
            base = selection.named_component_requirements(self.args)
            # Note: the open table has no connector effect journal member.
            self.assertEqual(len(base), 8)
            self.assertNotIn('connector-effect-journal', base)
            self.args.web_search = True
            self.args.browser_tools = self.args.alerts = True
            self.args.hostname_egress_mode = 'observe'
            enabled = selection.named_component_requirements(self.args)
            # Without a launch service a start has only the open serving options.
            self.assertEqual(set(enabled) - set(base), {'connector-web-search', 'browser-execution', 'alert-notifier',
                'hostname-component', 'network-observation'})
            self.assertEqual(enabled['control-plane'].path,
                str(self.args.state_root / 'pins/control-plane-baseline.json'))
            from control_plane.database_launch import launch_path
            self.assertNotEqual(Path(enabled['control-plane'].path), launch_path(self.args.state_root))
            # docs/editions.md: an open-edition world prepares only the open members.
            self.args.edition = 'open'
            opened = selection.named_component_requirements(self.args)
            self.assertEqual(set(opened), {'control-plane', 'model-ledger', 'host-model-gate', 'reviewer-execution',
                'node-process', 'content-service', 'controller-admission', 'connector-mcp',
                'connector-web-search', 'browser-execution', 'alert-notifier', 'hostname-component',
                'network-observation'})
            self.assertEqual(opened, {name: enabled[name] for name in opened})
            self.assertIn('connector-mcp', opened)  # The open connectors keep their call log (docs/editions.md 4a).
            self.assertIn('content-service', opened)
            # docs/editions.md: without a launch service a start has no option of a service.
            del self.args.edition
            for field, invalid in (('model', False), ('browser_tools', 1), ('control_plane_db', 'postgresql')):
                original = getattr(self.args, field)
                setattr(self.args, field, invalid)
                with self.assertRaises(ProviderDenied):
                    selection.named_component_requirements(self.args)
                setattr(self.args, field, original)
            selection.named_component_requirements(self.args)
