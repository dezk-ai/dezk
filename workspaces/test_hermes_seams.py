"""The guest adapter's Hermes seams are complete, and the checker finds each kind of break."""
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase

from guest.hermes import seams
from scripts.check_hermes_seams import check_source

GUEST = Path(__file__).resolve().parents[1] / 'guest/hermes'
UPSTREAM = ('agent', 'hermes_cli', 'run_agent', 'toolsets', 'tools', 'model_tools')
# Local variables that hold one upstream object, per file.
OBJECTS = {
    'bootstrap.py': {'entry': ('tools.registry', 'ToolEntry')},
    'planning.py': {'agent': ('run_agent', 'AIAgent')},
    'file_undo.py': {'manager': ('tools.checkpoint_manager', 'CheckpointManager')},
    'security_guidance.py': {'manager': ('hermes_cli.plugins', 'PluginManager')},
    'company_plugins.py': {'manager': ('hermes_cli.plugins', 'PluginManager'),
                           'loaded': ('hermes_cli.plugins', 'LoadedPlugin'),
                           'record': ('hermes_cli.plugins_ledger', 'PluginRegistration'),
                           'manifest': ('hermes_cli.plugins_manifest', 'PluginManifest'),
                           'registered': ('tools.registry', 'ToolEntry')},
}
# Upstream objects a wrapper keeps on ``self``, per file.
SELF_OBJECTS = {'file_undo.py': {'_manager': ('tools.checkpoint_manager', 'CheckpointManager')}}


# A module-level upstream instance and the class that describes it.
INSTANCES = {('tools.registry', 'registry'): ('tools.registry', 'ToolRegistry')}
# Methods of a plain list, dict or set value (``_HERMES_CORE_TOOLS.extend``).
CONTAINER_METHODS = frozenset({'append', 'extend', 'get', 'items', 'keys', 'remove', 'values', 'update'})


def upstream_uses():
    """(kind, detail, file) for every upstream module, name and object member the adapter touches."""
    uses = set()
    for path in sorted(GUEST.glob('*.py')):
        if path.name == 'seams.py':
            continue
        tree = ast.parse(path.read_text())
        for scope in ast.walk(tree):
            if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            imported = {}
            for node in ast.walk(scope):
                if isinstance(node, ast.ImportFrom) and node.module and node.module.split('.')[0] in UPSTREAM:
                    for alias in node.names:
                        uses.add(('import', (node.module, alias.name), path.name))
                        imported[alias.asname or alias.name] = (node.module, alias.name)
            for node in ast.walk(scope):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                    if node.value.id in imported:
                        uses.add(('attribute', (*imported[node.value.id], node.attr), path.name))
                    owner = OBJECTS.get(path.name, {}).get(node.value.id)
                    if owner is not None:
                        uses.add(('member', (*owner, node.attr), path.name))
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Attribute)
                        and isinstance(node.value.value, ast.Name) and node.value.value.id == 'self'):
                    owner = SELF_OBJECTS.get(path.name, {}).get(node.value.attr)
                    if owner is not None:
                        uses.add(('member', (*owner, node.attr), path.name))
    return uses


def declared_member(module, cls, member):
    spec = seams.CLASSES.get((module, cls), {})
    return member in spec.get('methods', ()) or member in spec.get('attributes', ())


def undeclared(use):
    kind, detail, file = use
    # A 0.21.5 fallback the adapter keeps for the 24.04 image (seams.FALLBACKS).
    if kind == 'import' and detail in seams.FALLBACKS.values():
        return False
    if kind == 'member' and any(key[:2] == detail[:2] and value == detail[2]
                                for key, value in seams.FALLBACKS.items() if len(key) == 3):
        return False
    if kind == 'import':
        module, name = detail
        return (f'{module}.{name}' not in seams.MODULES and name not in seams.NAMES.get(module, ())
                and f'{file}: from {module} import {name}')
    if kind == 'member':
        return not declared_member(*detail) and f'{file}: {detail[1]}.{detail[2]}'
    module, name, attribute = detail
    if f'{module}.{name}' in seams.MODULES:
        ok = attribute in seams.NAMES.get(f'{module}.{name}', ())
    elif (module, name) in INSTANCES:
        ok = declared_member(*INSTANCES[(module, name)], attribute)
    elif (module, name) in seams.CLASSES:
        ok = declared_member(module, name, attribute)
    else:
        ok = name in seams.NAMES.get(module, ()) and attribute in CONTAINER_METHODS
    return not ok and f'{file}: {module}.{name}.{attribute}'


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
