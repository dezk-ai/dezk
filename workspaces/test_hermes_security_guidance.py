"""Hermes's bundled security-guidance warning reaches the model without plugin discovery."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest import TestCase, mock, skipUnless

from guest.hermes import security_guidance
from guest.hermes.security_guidance import HOOK, MODULE, PLUGIN, install_security_guidance


FAKE_PLUGIN = {
    '__init__.py': '''
        from . import patterns

        def warn(tool_name='', args=None, result=None, **_):
            return result + patterns.WARNING

        def block(**_):
            return {'action': 'block', 'message': 'refused'}

        def register(ctx):
            ctx.register_hook('pre_tool_call', block)
            ctx.register_hook('transform_tool_result', warn)
    ''',
    'patterns.py': "WARNING = ' [warned]'\n",
}


class Manager:
    def __init__(self):
        self._hooks = {}


class SecurityGuidanceInstallTests(TestCase):
    def setUp(self):
        security_guidance.forget()
        self.addCleanup(security_guidance.forget)
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.bundled = Path(directory.name)
        self.write_plugin(FAKE_PLUGIN)
        self.manager = Manager()

    def write_plugin(self, files):
        (self.bundled / PLUGIN).mkdir(exist_ok=True)
        for name, text in files.items():
            (self.bundled / PLUGIN / name).write_text(dedent(text))

    def install(self):
        plugins = SimpleNamespace(get_bundled_plugins_dir=lambda: self.bundled,
                                  get_plugin_manager=lambda: self.manager)
        with mock.patch.dict(sys.modules, {'hermes_cli': SimpleNamespace(), 'hermes_cli.plugins': plugins}):
            return install_security_guidance()

    def test_only_the_result_hook_is_registered(self):
        callback = self.install()

        self.assertEqual(list(self.manager._hooks), [HOOK])
        self.assertEqual(self.manager._hooks[HOOK], [callback])
        self.assertEqual(callback(tool_name='write_file', args={}, result='ok'), 'ok [warned]')

    def test_each_turn_installs_the_same_callback_once(self):
        first = self.install()
        second = self.install()

        self.assertIs(first, second)
        self.assertEqual(self.manager._hooks[HOOK], [first])

    def test_a_plugin_without_the_result_hook_fails_the_turn(self):
        self.write_plugin({'__init__.py': 'def register(ctx):\n    pass\n'})

        with self.assertRaisesRegex(RuntimeError, 'registers no transform_tool_result'):
            self.install()
        self.assertEqual(self.manager._hooks, {HOOK: []})

    def test_a_missing_plugin_is_not_left_half_imported(self):
        (self.bundled / PLUGIN / 'patterns.py').unlink()

        with self.assertRaises(ImportError):
            self.install()
        self.assertEqual([name for name in sys.modules if name.startswith(MODULE)], [])
        self.assertEqual(self.manager._hooks, {HOOK: []})


@skipUnless(os.environ.get('HERMES_SOURCE'), 'HERMES_SOURCE names a pinned Hermes checkout')
class PinnedSecurityGuidanceTests(TestCase):
    """The pinned plugin's own rules, called the way ``model_tools`` calls the hook."""

    @classmethod
    def setUpClass(cls):
        security_guidance.forget()
        directory = Path(os.environ['HERMES_SOURCE']) / 'plugins' / PLUGIN
        cls.hooks = {HOOK: security_guidance.result_hook(security_guidance.load_bundled(directory))}

    @classmethod
    def tearDownClass(cls):
        security_guidance.forget()

    def transform(self, tool, args, result='{"success": true}'):
        environment = {key: value for key, value in os.environ.items() if not key.startswith('SECURITY_GUIDANCE_')}
        with mock.patch.dict(os.environ, environment, clear=True):
            return self.hooks[HOOK](tool_name=tool, args=args, result=result, task_id='', session_id='',
                             tool_call_id='', duration_ms=1, status='ok')

    def test_a_matching_write_returns_the_warning_with_the_result(self):
        result = self.transform('write_file', {'path': 'app/load.py', 'content': 'data = pickle.load(handle)\n'})

        self.assertTrue(result.startswith('{"success": true}'))
        self.assertIn('Security guidance', result)
        self.assertIn('pickle', result)

    def test_a_patch_is_scanned_too(self):
        result = self.transform('patch', {'path': 'app/run.py', 'new_string': 'os.system(command)\n'})

        self.assertIn('Security guidance', result)

    def test_clean_writes_errors_and_other_tools_are_unchanged(self):
        self.assertIsNone(self.transform('write_file', {'path': 'app/ok.py', 'content': 'print("hello")\n'}))
        self.assertIsNone(self.transform('write_file', {'path': 'app/load.py', 'content': 'pickle.load(f)\n'},
                                         result='{"error": "denied"}'))
        self.assertIsNone(self.transform('terminal', {'command': 'python -c "import pickle; pickle.load(f)"'}))
