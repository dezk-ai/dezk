"""Startup branch regressions with explicit process and selection doubles.

These tests start no service and do not qualify writer exclusion.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from workspaces.test_demo_runtime import demo_runtime
from workspaces.firecracker import ProviderDenied

# docs/editions.md: the identity reservations are the open host harness's.
from scripts.host_experiment import HostExperiment as Experiment
from testing.edition_test_support import as_open_edition


class IndependentAuditIdentityTests(TestCase):
    def test_normal_reservation_uses_host_store_and_refuses_aliases(self):
        from scripts.demo_service_identities import reserve_audit_sink_identity
        source = Mock()
        source.reserve.return_value = [510040]
        self.assertEqual(reserve_audit_sink_identity(source, excluded=(0, 300001, 300002)), 510040)
        source.reserve.assert_called_once_with(range(510000, 520000), 1, tag='security-audit')
        for rejected in ([300001], [0], [True], [], [510040, 510041], '510040'):
            source.reserve.return_value = rejected
            with self.subTest(rejected=rejected), self.assertRaises(ProviderDenied):
                reserve_audit_sink_identity(source, excluded=(0, 300001, 300002))
        # An open start keeps the Community uid layout (from 300100 and 510100), so that an upgrade and a rollback
        # select the uids that the pins name; a private fixture's runner names further ranges to keep clear of.
        experiment = Experiment.__new__(Experiment)
        experiment.root, experiment.reserved_uids, experiment.identities = Path('/run/fixture'), [], Mock()
        experiment.identities.reserve.side_effect = lambda candidates, count, tag: list(candidates)[:count]
        import argparse
        parser = argparse.ArgumentParser()
        demo_runtime.add_start_options(parser)
        for edition, given, chosen in (('commercial', [], [300050, 510050]),
                                       ('commercial', ['300000-300099'], [300100, 510050]),
                                       ('open', [], [300100, 510100]),
                                       ('open', ['300100-300199', '510100-510101'], [300200, 510102])):
            parsed = parser.parse_args([f'--private-uid-exclusion={text}' for text in given])
            experiment.args = SimpleNamespace(edition=edition, private_uid_exclusion=parsed.private_uid_exclusion)
            with self.subTest(edition=edition, given=given):
                self.assertEqual([experiment.reserve([300050, 300100, 300200], 1, tag='custody')[0],
                                  experiment.reserve([510050, 510100, 510101, 510102], 1, tag='chat')[0]], chosen)

    def test_shared_audit_identity_refuses_before_selection_or_process(self):
        import chat_runtime
        # An open launch serves no audit socket and starts no audit service;
        # its records go to the in-process NullAudit. Without the dezk.launch plugin the start refuses.
        from tempfile import TemporaryDirectory
        root = Path(self.enterContext(TemporaryDirectory()))
        experiment = SimpleNamespace(root=root, audit_sink_uid=510040, custody_uid=300002)
        with patch('workspaces.edition.serve_null_audit') as served, patch.object(chat_runtime.os, 'chown') as owned:
            settings = chat_runtime.serve_open_audit_sink(experiment)
        served.assert_not_called()
        owned.assert_not_called()
        self.assertFalse((root / 'run').exists())
        self.assertEqual(settings, {'SECURITY_AUDIT_SOCKET': str(root / 'run/security-audit/audit.sock'),
                                    'SECURITY_AUDIT_UID': '510040'})
        # docs/editions.md (amendment of 2026-11-26): without a launch service that gives the audit service, its start
        # serves the same open settings and starts nothing.
        with as_open_edition(), \
                patch('workspaces.edition.serve_null_audit') as served, patch.object(chat_runtime.os, 'chown') as owned:
            self.assertEqual(chat_runtime.start_audit_sink(experiment, 'python', '.', (510010,)), settings)
        served.assert_not_called()
        owned.assert_not_called()
        # The launcher starts its audit before its own Django in every launch.
        source = Path(demo_runtime.__file__).read_text()
        start = source.index('experiment.audit_sink_web_environment = start_audit_sink(')
        self.assertLess(start, source.index('django.setup()', start))
        self.assertLess(source.index('flush_pending()', start), source.index('refuse_placed_holds()', start))
        # The world readies its launch company (LocalWorld.principals) only after the hold refusal.
        self.assertLess(source.index('refuse_placed_holds()', start), source.index('world.principals(', start))
        self.assertNotIn('        if service:\n            from chat_runtime import start_audit_sink', source)
