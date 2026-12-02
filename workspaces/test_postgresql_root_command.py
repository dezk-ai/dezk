"""Closed argv/environment cases, not native root or service qualification."""
import os
from unittest import TestCase
from unittest.mock import patch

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
