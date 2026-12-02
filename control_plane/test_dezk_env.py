"""The DEZK_* settings reader and its fallback to the former AGENT_PLATFORM_* names."""
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from control_plane import dezk_env

ROOT = Path(__file__).resolve().parents[1]


class DezkEnvironmentTests(TestCase):
    def test_new_names_win_former_names_fall_back_once_and_conflicts_refuse(self):
        self.check_python_reader()
        self.check_shell_reader()

    def check_python_reader(self):
        dezk_env._WARNED.difference_update({'AGENT_PLATFORM_FIXTURE_ONE', 'AGENT_PLATFORM_FIXTURE_TWO',
                                           'AGENT_PLATFORM_FIXTURE_THREE'})
        environ = {'AGENT_PLATFORM_FIXTURE_ONE': 'old'}
        with self.assertLogs('dezk.settings', 'WARNING') as logged:
            self.assertEqual(dezk_env.get('DEZK_FIXTURE_ONE', environ=environ), 'old')
            self.assertEqual(dezk_env.require('DEZK_FIXTURE_ONE', environ=environ), 'old')
            self.assertTrue(dezk_env.contains('DEZK_FIXTURE_ONE', environ=environ))
        self.assertEqual(len(logged.output), 1)
        self.assertIn('AGENT_PLATFORM_FIXTURE_ONE is deprecated; use DEZK_FIXTURE_ONE', logged.output[0])
        self.assertEqual(dezk_env.get('DEZK_FIXTURE_TWO', 'default', environ=environ), 'default')
        self.assertFalse(dezk_env.contains('DEZK_FIXTURE_TWO', environ=environ))
        with self.assertRaises(KeyError):
            dezk_env.require('DEZK_FIXTURE_TWO', environ=environ)
        environ['DEZK_FIXTURE_ONE'] = 'old'
        self.assertEqual(dezk_env.get('DEZK_FIXTURE_ONE', environ=environ), 'old')
        environ['DEZK_FIXTURE_ONE'] = 'new'
        for read in (dezk_env.get, dezk_env.require, dezk_env.contains, dezk_env.check):
            with self.subTest(read=read.__name__), self.assertRaises(dezk_env.SettingsConflict):
                read(environ=environ) if read is dezk_env.check else read('DEZK_FIXTURE_ONE', environ=environ)
        with self.assertRaises(dezk_env.SettingsConflict):
            dezk_env.migrate(environ)
        self.assertEqual(environ, {'AGENT_PLATFORM_FIXTURE_ONE': 'old', 'DEZK_FIXTURE_ONE': 'new'})
        dezk_env.put(environ, 'DEZK_FIXTURE_ONE', 'put')
        self.assertEqual(environ, {'DEZK_FIXTURE_ONE': 'put'})
        environ.update(AGENT_PLATFORM_FIXTURE_TWO='2', AGENT_PLATFORM_FIXTURE_THREE='3', OTHER='x')
        with self.assertLogs('dezk.settings', 'WARNING'):
            self.assertEqual(dezk_env.migrate(environ), ['DEZK_FIXTURE_THREE', 'DEZK_FIXTURE_TWO'])
        self.assertEqual(environ, {'DEZK_FIXTURE_ONE': 'put', 'DEZK_FIXTURE_TWO': '2', 'DEZK_FIXTURE_THREE': '3',
                                   'OTHER': 'x'})
        environ['AGENT_PLATFORM_FIXTURE_TWO'] = '2'
        self.assertEqual(dezk_env.pop('DEZK_FIXTURE_TWO', environ=environ), '2')
        self.assertEqual(dezk_env.pop('DEZK_FIXTURE_TWO', 'gone', environ=environ), 'gone')
        self.assertEqual(dezk_env.setdefault('DEZK_FIXTURE_ONE', 'other', environ=environ), 'put')
        self.assertEqual(dezk_env.setdefault('DEZK_FIXTURE_FOUR', '4', environ=environ), '4')
        self.assertEqual(dezk_env.prefixes('DEZK_DB_', 'DEZK_'), ('DEZK_DB_', 'AGENT_PLATFORM_DB_', 'DEZK_',
                                                                  'AGENT_PLATFORM_'))
        self.assertTrue(dezk_env.is_name('AGENT_PLATFORM_FIXTURE_ONE', 'DEZK_FIXTURE_ONE'))
        self.assertFalse(dezk_env.is_name('PATH', 'DEZK_FIXTURE_ONE'))
        for wrong in ('AGENT_PLATFORM_FIXTURE_ONE', 'DEZK_', 'dezk_lower', None):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                dezk_env.get(wrong, environ={})

    def check_shell_reader(self):
        with TemporaryDirectory() as directory:
            settings = Path(directory) / 'install.env'
            settings.write_text('AGENT_PLATFORM_INSTALL_NAME=fixture\nDEZK_INSTALL_ZONE=a\nAGENT_PLATFORM_INSTALL_ZONE=a\n')
            script = f'''set -eu
. {ROOT}/scripts/dezk_env.sh
export AGENT_PLATFORM_FIXTURE_EXPORTED=1; AGENT_PLATFORM_FIXTURE_LOCAL=x
dezk_env_migrate; dezk_env_migrate
bash -c 'echo "child=${{DEZK_FIXTURE_EXPORTED-}} local=${{DEZK_FIXTURE_LOCAL-unset}} old=${{AGENT_PLATFORM_FIXTURE_EXPORTED-unset}}"'
echo "here=$DEZK_FIXTURE_LOCAL"
dezk_env_file_value {settings} INSTALL_NAME; dezk_env_file_value {settings} DEZK_INSTALL_ZONE
echo AGENT_PLATFORM_INSTALL_ZONE=b >> {settings}
dezk_env_file_value {settings} INSTALL_ZONE || echo file-refused
DEZK_FIXTURE_LOCAL=y; AGENT_PLATFORM_FIXTURE_LOCAL=x
dezk_env_migrate || echo refused
'''
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['child=1 local=unset old=unset', 'here=x', 'fixture', 'a',
                                                      'file-refused', 'refused'])
        self.assertEqual(result.stderr.count('AGENT_PLATFORM_FIXTURE_EXPORTED is deprecated'), 1)
        self.assertIn('Setting AGENT_PLATFORM_FIXTURE_EXPORTED is deprecated; use DEZK_FIXTURE_EXPORTED.',
                      result.stderr.splitlines())
        self.assertIn(f'Setting AGENT_PLATFORM_INSTALL_NAME in {settings} is deprecated; use DEZK_INSTALL_NAME.',
                      result.stderr.splitlines())
        self.assertIn('both set with different values', result.stderr)
