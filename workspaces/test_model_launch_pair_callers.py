"""Pre/post extraction behavior of original configured launchers.

Real protected pair readers run on private root-owned files.
Service constructors, profile admission and probes are explicit synthetic adapters.
"""
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, skipUnless
from unittest.mock import patch

from .operator_records import digest
from .firecracker import ProviderDenied


@skipUnless(os.geteuid() == 0, 'Configured launchers require private root-owned pins.')
class ConfiguredModelLaunchPairTests(TestCase):
    # The configured launchers that these cases check; a subclass checks its own.
    SERVICES = ('model-ledger', 'host-model-gate', 'reviewer-execution')

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = Path(self.directory.name)
        (self.state / 'pins').mkdir(mode=0o700)
        self.runtime_profile = self.state / 'runtime-profile'
        self.operator_profile = self.state / 'operator-profile'
        for path in (self.runtime_profile, self.operator_profile):
            path.touch(mode=0o600)
        self.allocation = self.state / 'allocation'
        self.allocation.mkdir(mode=0o700)
        self.effects = []

    def value(self, service):
        value = dict(schema=1, service=service, runtime_profile=str(self.runtime_profile),
                     binding={'fixture': 'service checks are synthetic'}, operator='operator:fixture')
        if service == 'model-ledger':
            value.update(operator_profile=str(self.operator_profile), allocation_root=str(self.allocation))
        else:
            value['profile_sha256'] = 'a' * 64
        if service == 'reviewer-execution':
            value['operator_profile'] = str(self.operator_profile)
        return value

    def files(self, service):
        return self.state / 'pins' / (service + '-database.json'), self.state / (service + '.postgresql-required.json')

    def write(self, service, value):
        pin, marker = self.files(service)
        for path, data in ((pin, value), (marker, dict(schema=value['schema'], service=service, launch_sha256=digest(value)))):
            path.write_text(json.dumps(data))
            path.chmod(0o600)
        return pin, marker

    def launchers(self):
        """The (module, class name) of each launcher service class that a configured launcher constructs."""
        from scripts import model_ledger_launcher as ledger
        from scripts import host_model_gate_launcher as gate
        from scripts import reviewer_database_launcher as reviewer
        return [(gate, 'HostGateLauncher'), (ledger, 'ModelLedgerLauncher'), (reviewer, 'ReviewerDatabaseLauncher')]

    def configured(self, service):
        """The configured launcher of ``service`` on this state root."""
        from scripts import model_ledger_launcher as ledger
        from scripts import host_model_gate_launcher as gate
        from scripts import reviewer_database_launcher as reviewer
        if service == 'host-model-gate':
            return gate.configured_host_gate_launcher(self.state, service_uid=12345)
        if service == 'model-ledger':
            return ledger.configured_model_ledger_launcher(self.state, runtime=self.state, python='unused', service_uid=12345)
        return reviewer.configured_reviewer_database_launcher(self.state, runtime=self.state, python='unused')

    def configure(self, service):
        from scripts import model_ledger_launcher as ledger
        effects = self.effects
        class Service:
            def __init__(inner, *args, **kwargs):
                effects.append(('constructor', service, args, kwargs))
            @contextmanager
            def turn(inner):
                effects.append(('probe', service))
                yield None
            process = turn
        def descriptor(*args, **kwargs):
            effects.append(('profile', service))
            return os.open(self.runtime_profile, os.O_RDONLY)
        class LedgerFactory:
            profile = object()
            def __init__(inner, *args, **kwargs):
                effects.append(('factory', service))
            def probe(inner):
                effects.append(('probe', service))
            def close(inner):
                effects.append(('close', service))
        with ExitStack() as stack:
            for module, name in self.launchers():
                stack.enter_context(patch.object(module, name, Service))
            stack.enter_context(patch.object(ledger, 'model_ledger_descriptor_for_service', side_effect=descriptor))
            stack.enter_context(patch('workspaces.model_ledger_database.ModelLedgerConnectionFactory', LedgerFactory))
            stack.enter_context(patch('workspaces.alert_selection.profile_binding', return_value=self.value(service)['binding']))
            stack.enter_context(patch.object(ledger.subprocess, 'run', return_value=SimpleNamespace(stdout=b'b' * 40)))
            return self.configured(service)

    def test_original_four_entrypoints_accept_complete_pairs_and_keep_service_checks(self):
        for service in self.SERVICES:
            with self.subTest(service=service):
                self.write(service, self.value(service))
                self.effects.clear()
                self.assertIsNotNone(self.configure(service))
                self.assertEqual(sum(event[0] == 'constructor' for event in self.effects), 1)
                self.assertTrue(any(event[0] == 'probe' for event in self.effects))
                self.assertEqual(sum(event[0] == 'profile' for event in self.effects), int(service == 'model-ledger'))

    def test_absent_partial_and_changed_marker_reach_no_constructor_profile_or_probe(self):
        for service in self.SERVICES:
            with self.subTest(service=service):
                self.effects.clear()
                self.assertIsNone(self.configure(service))
                self.assertEqual(self.effects, [])
                pin, marker = self.write(service, self.value(service))
                marker.unlink()
                with self.assertRaises(ProviderDenied):
                    self.configure(service)
                self.assertEqual(self.effects, [])
                marker.write_text(json.dumps(dict(schema=1, service=service, launch_sha256='f' * 64)))
                marker.chmod(0o600)
                with self.assertRaises(ProviderDenied):
                    self.configure(service)
                self.assertEqual(self.effects, [])
                pin.unlink()
                marker.unlink()

    def test_invalid_actor_extra_field_and_malformed_json_keep_refusal_before_service(self):
        for service in self.SERVICES:
            for value in (self.value(service) | {'operator': ''}, self.value(service) | {'unexpected': 1}):
                with self.subTest(service=service, value=value):
                    self.write(service, value)
                    self.effects.clear()
                    with self.assertRaises(ProviderDenied):
                        self.configure(service)
                    self.assertEqual(self.effects, [])
            pin, _ = self.write(service, self.value(service))
            pin.write_text('{"schema":1,"schema":1}')
            self.effects.clear()
            with self.assertRaises(ProviderDenied):
                self.configure(service)
            self.assertEqual(self.effects, [])
