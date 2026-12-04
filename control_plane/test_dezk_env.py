"""The DEZK_* settings reader: the former AGENT_PLATFORM_* names are no longer read."""
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from control_plane import dezk_env

ROOT = Path(__file__).resolve().parents[1]


class DezkEnvironmentTests(TestCase):
    def test_only_new_names_are_read_and_a_former_name_alone_is_logged_once(self):
        self.check_python_reader()
        self.check_shell_reader()

    def check_python_reader(self):
        dezk_env._WARNED.difference_update({'AGENT_PLATFORM_FIXTURE_ONE', 'AGENT_PLATFORM_FIXTURE_TWO'})
        environ = {'AGENT_PLATFORM_FIXTURE_ONE': 'old'}
        with self.assertLogs('dezk.settings', 'WARNING') as logged:
            self.assertEqual(dezk_env.get('DEZK_FIXTURE_ONE', 'default', environ=environ), 'default')
            self.assertFalse(dezk_env.contains('DEZK_FIXTURE_ONE', environ=environ))
            with self.assertRaises(KeyError):
                dezk_env.require('DEZK_FIXTURE_ONE', environ=environ)
        self.assertEqual(logged.output, ['WARNING:dezk.settings:Setting AGENT_PLATFORM_FIXTURE_ONE is no longer read; '
                                         'use DEZK_FIXTURE_ONE.'])
        # A former name beside its new name, with any value, is ignored and not logged.
        environ['DEZK_FIXTURE_ONE'] = 'new'
        self.assertEqual((dezk_env.get('DEZK_FIXTURE_ONE', environ=environ),
                          dezk_env.require('DEZK_FIXTURE_ONE', environ=environ)), ('new', 'new'))
        environ.update(AGENT_PLATFORM_FIXTURE_TWO='2', OTHER='x')
        with self.assertLogs('dezk.settings', 'WARNING') as logged:
            self.assertEqual(dezk_env.check(environ), ['AGENT_PLATFORM_FIXTURE_TWO'])
            self.assertEqual(dezk_env.migrate(environ), [])
        self.assertEqual(len(logged.output), 1)
        self.assertEqual(environ, {'AGENT_PLATFORM_FIXTURE_ONE': 'old', 'DEZK_FIXTURE_ONE': 'new',
                                   'AGENT_PLATFORM_FIXTURE_TWO': '2', 'OTHER': 'x'})
        # A writer leaves no former name in a child environment.
        dezk_env.put(environ, 'DEZK_FIXTURE_ONE', 'put')
        self.assertEqual(dezk_env.pop('DEZK_FIXTURE_TWO', 'gone', environ=environ), 'gone')
        self.assertEqual(environ, {'DEZK_FIXTURE_ONE': 'put', 'OTHER': 'x'})
        self.assertEqual(dezk_env.setdefault('DEZK_FIXTURE_ONE', 'other', environ=environ), 'put')
        self.assertEqual(dezk_env.setdefault('DEZK_FIXTURE_FOUR', '4', environ=environ), '4')
        # Filters and guards still match a former name, so a former credential is removed or refused too.
        self.assertEqual(dezk_env.prefixes('DEZK_DB_', 'DEZK_'), ('DEZK_DB_', 'AGENT_PLATFORM_DB_', 'DEZK_',
                                                                  'AGENT_PLATFORM_'))
        self.assertTrue(dezk_env.is_name('AGENT_PLATFORM_DB_PASSWORD', 'DEZK_DB_PASSWORD'))
        self.assertFalse(dezk_env.is_name('PATH', 'DEZK_FIXTURE_ONE'))
        for wrong in ('AGENT_PLATFORM_FIXTURE_ONE', 'DEZK_', 'dezk_lower', None):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                dezk_env.get(wrong, environ={})

    def check_shell_reader(self):
        with TemporaryDirectory() as directory:
            settings = Path(directory) / 'install.env'
            settings.write_text('AGENT_PLATFORM_INSTALL_NAME=fixture\nDEZK_INSTALL_ZONE=a\nAGENT_PLATFORM_INSTALL_ZONE=b\n')
            script = f'''set -eu
. {ROOT}/scripts/dezk_env.sh
export AGENT_PLATFORM_FIXTURE_EXPORTED=1; DEZK_FIXTURE_BOTH=new; AGENT_PLATFORM_FIXTURE_BOTH=old
dezk_env_migrate; dezk_env_migrate
echo "new=${{DEZK_FIXTURE_EXPORTED-unset}} old=$AGENT_PLATFORM_FIXTURE_EXPORTED both=$DEZK_FIXTURE_BOTH"
echo "name=$(dezk_env_file_value {settings} INSTALL_NAME)"; dezk_env_file_value {settings} DEZK_INSTALL_ZONE
'''
            result = subprocess.run(['bash', '-c', script], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['new=unset old=1 both=new', 'name=', 'a'])
        self.assertEqual(result.stderr.splitlines(), [
            'Setting AGENT_PLATFORM_FIXTURE_EXPORTED is no longer read; use DEZK_FIXTURE_EXPORTED.',
            f'Setting AGENT_PLATFORM_INSTALL_NAME in {settings} is no longer read; use DEZK_INSTALL_NAME.'])
