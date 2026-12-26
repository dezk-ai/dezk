"""Tests that check_source reports broken Hermes seams and hermes_runtime.prepare gates on it."""
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from scripts.check_hermes_seams import check_source


def tree(files):
    directory = TemporaryDirectory()
    root = Path(directory.name)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(dedent(text))
    return directory, root


SPEC = SimpleNamespace(
    MODULES=('pkg.core', 'pkg.config'),
    NAMES={'pkg.core': ('Agent', 'helper', 'TABLE'), 'pkg.config': ('DEFAULTS',)},
    CLASSES={('pkg.core', 'Agent'): {
        'methods': ('run', 'close'), 'attributes': ('tools', 'store'),
        'parameters': {'run': ('history',)}, 'initializers': {'pkg.init': 'agent'}}},
    FUNCTION_PARAMETERS={('pkg.core', 'helper'): ('limit',)},
    DEFAULTS=('pkg.config', 'DEFAULTS'),
    CONFIG_KEYS=(('agent', 'retries'), ('hooks',)),
    READ_KEYS={('plugins', 'enabled'): 'pkg.discovery'},
    CALL_STRINGS=((('SAFE_MODE',), 'pkg.discovery'),),
)
GOOD = {
    'pkg/__init__.py': '',
    'pkg/base.py': '''
        class Base:
            def close(self):
                self.tools = []
    ''',
    'pkg/core.py': '''
        from .base import Base
        from pkg.table import TABLE
        class Agent(Base):
            def run(self, text, *, history=None):
                return text
        def helper(value, limit=3):
            return value
    ''',
    'pkg/table.py': 'TABLE = {}\n',
    'pkg/init.py': '''
        def init_agent(agent):
            agent.store = {}
    ''',
    'pkg/config.py': "DEFAULTS = {'agent': {'retries': 1}, 'hooks': {}}\n",
    'pkg/discovery.py': (
        "def enabled(cfg):\n    return not env('SAFE_MODE') and cfg_get(cfg, 'plugins', 'enabled')\n"),
}


class HermesSeamCheckerTests(SimpleTestCase):
    def check(self, **changes):
        files = {**GOOD, **changes}
        directory, root = tree(files)
        self.addCleanup(directory.cleanup)
        return check_source(root, spec=SPEC)

    def test_a_complete_tree_passes_through_bases_imports_and_initializers(self):
        self.assertEqual(self.check(), [])

    def test_each_kind_of_break_is_reported(self):
        cases = {
            'pkg/table.py': ('TABLE_V2 = {}\n', 'pkg.core.TABLE is not defined'),
            'pkg/base.py': ('class Base:\n    pass\n', 'pkg.core.Agent.close() is not defined'),
            'pkg/init.py': ('def init_agent(agent):\n    agent.cache = {}\n', 'pkg.core.Agent.store is never assigned'),
            'pkg/config.py': ("DEFAULTS = {'agent': {}, 'hooks': {}}\n", 'configuration key agent.retries is not a Hermes default'),
            'pkg/discovery.py': ("def enabled(cfg):\n    return cfg_get(cfg, 'plugins')\n",
                                 'configuration key plugins.enabled is no longer read in pkg.discovery'),
        }
        problems = self.check(**{'pkg/discovery.py': "def enabled(cfg):\n    return cfg_get(cfg, 'plugins', 'enabled')\n"})
        self.assertIn("pkg.discovery no longer passes 'SAFE_MODE' to a call", problems)
        for name, (text, problem) in cases.items():
            with self.subTest(file=name):
                self.assertIn(problem, self.check(**{name: text}))
        renamed = GOOD['pkg/core.py'].replace('history=None', 'messages=None').replace('limit=3', 'bound=3')
        problems = self.check(**{'pkg/core.py': renamed})
        self.assertIn('pkg.core.Agent.run() no longer accepts history', problems)
        self.assertIn('pkg.core.helper() no longer accepts limit', problems)

    def test_a_missing_module_is_reported_once(self):
        files = {key: value for key, value in GOOD.items() if key != 'pkg/config.py'}
        directory, root = tree(files)
        self.addCleanup(directory.cleanup)
        problems = check_source(root, spec=SPEC)
        self.assertIn('module pkg.config is missing', problems)


class HermesRuntimeSeamGateTests(SimpleTestCase):
    def test_prepare_refuses_a_revision_whose_seams_changed(self):
        from scripts import hermes_runtime
        with mock.patch.object(hermes_runtime, 'load_metadata', return_value={}), \
                mock.patch.object(hermes_runtime, 'pin_for', return_value=hermes_runtime.PINS['ubuntu-26.04']), \
                mock.patch.object(hermes_runtime.subprocess, 'check_output',
                                  side_effect=[hermes_runtime.PINS['ubuntu-26.04']['commit'],
                                               hermes_runtime.PINS['ubuntu-26.04']['tree'], '']), \
                mock.patch('scripts.check_hermes_seams.check_source', return_value=['tools.registry.registry is not defined']), \
                mock.patch.object(hermes_runtime, 'verify_wheels') as wheels:
            with self.assertRaisesRegex(ValueError, 'seams changed'):
                hermes_runtime.prepare('/source', '/wheels', '/output', '/metadata')
            wheels.assert_not_called()
