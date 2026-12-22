"""Closed argv/environment cases, not native root or service qualification."""
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, TestResult, case
from unittest.mock import patch

from testing.host_commands import HostCommandGuard, HostCommandRefused, host_command
from testing.postgresql_test_support import root_python_command


class RootPythonCommandTests(TestCase):
    def command(self, uid, *arguments):
        with patch('testing.postgresql_test_support.os.geteuid', return_value=uid), \
                patch('testing.postgresql_test_support.sys.executable', '/fixture/python'):
            return root_python_command(*arguments)

    def test_root_keeps_the_python_flags_without_needing_sudo(self):
        command, environment = self.command(0, '-B', '-I', '-c', 'fixture program')
        self.assertEqual(command, ['/fixture/python', '-B', '-I', '-c', 'fixture program'])
        self.assertEqual(environment, {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'})

    def test_unprivileged_keeps_authenticated_noninteractive_sudo(self):
        command, environment = self.command(1234, '-B', '/fixture/driver.py')
        self.assertEqual(command, ['sudo', '-n', '/fixture/python', '-B', '/fixture/driver.py'])
        self.assertEqual(environment, self.command(0)[1])
        self.check_host_commands(command, environment)

    def check_host_commands(self, fixture, environment):
        # The test process permits this fixture and refuses a host command, so a missing patch stops no service.
        self.assertIsNone(host_command(fixture, env=environment))
        self.assertIsNone(host_command(['sudo', '-n', '--', '/usr/bin/env', '-i', 'A=b', '/fixture/python3', '-c', '']))
        for tool in ('systemctl', 'sudo', 'psql'):
            with self.subTest(tool=tool), TemporaryDirectory() as stubs:
                stub = Path(stubs, tool)
                stub.write_text('#!/bin/sh\n')
                stub.chmod(0o755)
                self.assertIsNone(host_command([tool, '--version'], env={'PATH': stubs + ':/usr/bin'}))
                self.assertIsNone(host_command([str(stub)]))
                # With no PATH in its environment a command runs from the system's path, not from the stub's.
                # The tool need not be installed: the lookup is stubbed, and the test checks the path that it reads.
                with patch.dict(os.environ, {'PATH': stubs}), \
                        patch('testing.host_commands.shutil.which', return_value='/usr/bin/' + tool) as which:
                    self.assertEqual(host_command([tool], env={}), [tool])
                which.assert_called_once_with(tool, path=os.defpath)
                self.assertEqual(host_command(['/usr/bin/' + tool, '-u', 'x']), ['/usr/bin/' + tool, '-u', 'x'])
                # The child looks up a relative path from its own directory.
                for cwd, words in (('/usr/bin', ['./' + tool]), ('/usr', ['bin/' + tool])):
                    self.assertEqual(host_command(words, cwd=cwd), words)
                self.assertIsNone(host_command(['./' + tool], cwd=stubs))
                self.assertIsNone(host_command([tool], env={'PATH': '.'}, cwd=stubs))
                # A tool that is not installed is refused too, so a missing patch also fails in CI.
                self.assertEqual(host_command([tool], env={'PATH': stubs + '/none'}), [tool])
                with patch('testing.host_commands.shutil.which', return_value='/usr/bin/' + tool) as which:
                    self.assertEqual(host_command([tool], env={'PATH': 'bin'}, cwd='/usr'), [tool])
                which.assert_called_once_with(tool, path='/usr/bin')
        # The test runner holds the guard for each test.
        self.assertEqual(subprocess.Popen.__init__.__module__, 'testing.host_commands')
        guard, result = HostCommandGuard(), TestResult()
        guard.install()
        try:
            # Code that catches the refusal still fails its test, once for each command.
            for _ in range(2):
                with self.assertRaises(HostCommandRefused):
                    subprocess.run(['/usr/bin/systemctl', '--version'], capture_output=True)
            with self.assertRaises(HostCommandRefused):
                subprocess.Popen(['fixture', '--version'], -1, '/usr/bin/systemctl')
            self.assertEqual(subprocess.run(iter([sys.executable, '-c', ''])).returncode, 0)
            self.assertEqual(subprocess.run((sys.executable, '-c', '')).args, (sys.executable, '-c', ''))
        finally:
            guard.uninstall()
        # A failure of a subtest that names the command is the report of it.
        result.failures.append((case._SubTest(self, 'fixture', {}), guard.refused[-1]))
        guard.report(result, self)
        guard.report(result, self)
        self.assertEqual(len(result.failures), 2)
        self.assertIn('Patch it in the test: /usr/bin/systemctl --version', result.failures[1][1])

    def test_ambient_database_and_deployment_selectors_are_not_forwarded(self):
        with patch.dict(os.environ, {'PGPASSWORD': 'synthetic-ambient-marker',
                'DEZK_DB_ENGINE': 'unexpected', 'PYTHONPATH': '/unexpected'}):
            for uid in (0, 1234):
                with self.subTest(uid=uid):
                    _, environment = self.command(uid, '-I', '-c', 'fixture program')
                    self.assertEqual(set(environment), {'PATH', 'LANG'})

    def test_callers_cannot_mutate_a_later_command_or_environment(self):
        command, environment = self.command(0, '-I')
        command.append('unexpected')
        environment['PGHOST'] = 'unexpected'
        self.assertEqual(self.command(0, '-I'), (['/fixture/python', '-I'],
            {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}))
