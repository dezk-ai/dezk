"""The shared web worker process of the assistant routine worker; nothing is run."""
from contextlib import redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from testing.edition_test_support import as_open_edition

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import assistant_routines_runtime
import web_workers


class AssistantRoutinesRuntimeTests(TestCase):
    def test_the_open_process_runs_the_routines_alone(self):
        release, calls = threading.Event(), []
        self.addCleanup(release.set)

        def command(name, *arguments):
            calls.append((name, arguments))
            release.wait(5)
        # docs/editions.md decision 1: the open edition has only the routine scheduler. A launch service gives each
        # other worker and its option, so the open edition refuses that option before it starts any worker.
        with patch('django.setup'), patch('django.core.management.call_command', side_effect=command), \
                as_open_edition(), redirect_stderr(StringIO()) as refused, \
                self.assertRaises(SystemExit) as stopped:
            web_workers.main(['--billing-ready-file', '/run/billing/ready', '--routines-ready-file', '/run/routines/ready'])
        self.assertEqual((stopped.exception.code, calls), (2, []))
        self.assertIn('unrecognized arguments: --billing-ready-file', refused.getvalue())
        # The process also runs the hourly member and share sweep, once, whatever workers it runs.
        release.set()
        for services in (None, tuple):
            with self.subTest(services=services), patch('django.setup'), \
                    patch('django.core.management.call_command', side_effect=command), \
                    patch('workspaces.service_domain.prefix_instance_lines'), \
                    patch('workspaces.extensions.launch_part', return_value=services), \
                    patch('tenancy.member_deletion.start_hourly_sweep') as sweep, redirect_stderr(StringIO()), \
                    self.assertRaises(SystemExit):
                web_workers.main(['--routines-ready-file', '/run/routines/ready'])
            self.assertEqual(sweep.call_count, 1)
        self.assertEqual(calls, [('run_assistant_routines', ('--watch', '--ready-file', '/run/routines/ready'))] * 2)
        # The open launcher starts it as the web uid with the web environment and no billing socket, only where
        # the Admin assistant is on, and restarts a stopped worker with bounded backoff.
        for enabled in (False, True):
            with self.subTest(enabled=enabled), TemporaryDirectory() as temporary:
                root = Path(temporary)
                experiment = SimpleNamespace(root=root, custody_uid=os.getuid(), processes={})
                worker = Mock()
                worker.poll.return_value = None
                spawn = Mock(side_effect=lambda *args, _root=root, _worker=worker, **kwargs: (_root / 'assistant-routines/ready').touch(mode=0o600)
                             or _worker)
                environment = {'ADMIN_ASSISTANT_ENABLED': '1' if enabled else '0', 'ADMIN_ROUND_SOCKET': '/round.sock',
                               'SECURITY_AUDIT_SOCKET': '/null-audit.sock'}
                with patch('subprocess.Popen', spawn), \
                        patch('control_plane.database_profile.inherited_descriptors', return_value=(73,)):
                    report = assistant_routines_runtime.start_routine_worker(
                        experiment, SimpleNamespace(python='/own/python', runtime='/own/runtime'), os.getuid(), environment)
                self.assertEqual(report, {'enabled': enabled})
                if not enabled:
                    spawn.assert_not_called()
                    self.assertEqual(experiment.processes, {})
                    continue
                args, config = spawn.call_args
                self.assertEqual(args[0], ['/own/python', 'scripts/web_workers.py', '--routines-ready-file',
                                           str(root / 'assistant-routines/ready')])
                self.assertEqual((config['env'], config['user'], config['pass_fds']), (environment, os.getuid(), (73,)))
                self.assertEqual(experiment.processes, {'web-workers': worker})
                worker.poll.return_value = 1
                restarted = experiment.routine_services['web-workers']['spawn'] = Mock(return_value=Mock())
                for now in (100, 104):
                    with patch('time.monotonic', return_value=now):
                        assistant_routines_runtime.tick(experiment)
                restarted.assert_not_called()
                with patch('time.monotonic', return_value=105):
                    assistant_routines_runtime.tick(experiment)
                self.assertIs(experiment.processes['web-workers'], restarted.return_value)
                self.assertEqual(experiment.routine_services['web-workers']['delay'], 10)
