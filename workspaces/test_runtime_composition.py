"""ADR 0211 dev runtime composition: selection, closed fields and refusals.

These are Application guard tests of launcher selection.
They start no guest, model, or service and qualify no boundary.
"""
from contextlib import redirect_stderr
from dataclasses import FrozenInstanceError, asdict, replace
from io import StringIO
from pathlib import Path, PureWindowsPath
import os
import sys
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import demo_runtime
from demo_runtime import parse_args
from runtime_storage import selection_class, storage_fields
from runtime_composition import (DEPLOYMENT_FIELDS, DESKTOP_RESOURCE_PROFILES, CompositionRefused,
                                 Deployment, Egress, Features, RuntimeComposition, composed,
                                 dev_composition)
from testing.edition_test_support import as_open_edition


# The command line of the dev restart script, with example paths.
DEV_START = ['--root', '/var/lib/dev/run-1', '--state-root', '/var/lib/dev/state',
             '--port', '8443', '--listen-address', '0.0.0.0', '--public-origin', 'https://dev.example.test',
             '--duration', '86400',
             '--desktop-artifacts', '/var/lib/dev/artifacts',
             '--hostname-egress-mode', 'defaults-plus-team', '--hostname-egress-resolver', '1.1.1.1:53',
             '--successor-wait', '900']
# The deployment selection of DEV_START, as the launcher parses it.
DEPLOYMENT = dict(root=Path('/var/lib/dev/run-1'), state_root=Path('/var/lib/dev/state'),
                  artifacts=Path('.artifacts/firecracker-smoke'), desktop_artifacts=Path('/var/lib/dev/artifacts'),
                  interactive_seconds=86400, port=8443, listen_address='0.0.0.0',
                  public_origin='https://dev.example.test', desktop_resource_profile='small',
                  host_memory_reserve_gib=29, room_admission_bound=None, successor_wait=900)

STORAGE = asdict(selection_class()())


def dev(**changes):
    features = dict(alerts=True,
                    guest_tools=True, browser_tools=True, node_authority=True, admin_assistant=True,
                    assistant_bots=False, web_search=True, skill_runtime_profile='desktop-v1')
    egress = changes.pop('egress', Egress('allow-all', (('1.1.1.1', 53),)))
    members = changes.pop('members', {})
    features.update({name: changes.pop(name) for name in list(changes) if name in features})
    # docs/editions.md: the features that the launch services of this edition add to the selection; the open edition
    # has no launch service and adds none. ``members`` replaces a value.
    features['members'] = tuple(sorted({**dict(composed(features, {}, profile='dev', mode='start')), **members}.items()))
    deployment = Deployment(**{**DEPLOYMENT, **{name: changes.pop(name) for name in list(changes)
                                                if name in DEPLOYMENT}})
    values = dict(profile='dev', web_renewable=True, durable_backup=True, deployment=deployment,
                  storage=selection_class()())
    values.update(changes)
    return RuntimeComposition(features=Features(**features), egress=egress, **values)


def refused(argv, *, demo_mode='start', environ={}):
    with patch.dict('os.environ', environ, clear=True), redirect_stderr(StringIO()) as error, \
            TestCase().assertRaises(SystemExit):
        parse_args(argv, demo_mode=demo_mode)
    return error.getvalue()


# A start with a separate state root; without one, start is a fixture.
ROOTS = ['--root', '/r', '--state-root', '/s']


class DevSelectionTests(TestCase):


    def test_guest_tools_off_turns_defaulted_browser_tools_off(self):
        with patch.dict('os.environ', {}, clear=True):
            features = parse_args([*ROOTS, '--no-guest-tools'], demo_mode='start').composition.features
        self.assertFalse(features.guest_tools or features.browser_tools)
        self.assertTrue(features.node_authority)
        # docs/editions.md: the launch services of the edition add their features; the open edition adds none.
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(features.members, composed(features.values(), None, profile='dev', mode='start'))
        with as_open_edition():
            self.assertEqual(composed(features.values(), None, profile='dev', mode='start'), ())
        with self.assertRaises(AttributeError):
            features.no_such_feature


    def test_the_edge_and_the_composition_share_one_origin_rule(self):
        from runtime_composition import public_origin_allowed_host
        for origin, host in (('', ''), ('https://dev.example.test', 'dev.example.test'),
                             ('https://dev.example.test:8443', 'dev.example.test'),
                             ('https://192.0.2.1', '192.0.2.1'), ('https://[::1]:8443', '[::1]')):
            with self.subTest(origin):
                self.assertEqual(public_origin_allowed_host(origin), host)
        for origin in ('http://a', 'https://a/', 'https://a/p', 'https://a?b', 'https://a#b', 'https://a?',
                       'https://u:p@a', 'https://a:x', 'https://', 'a', 'https://a b',
                       # Values that would change Django host validation.
                       'https://*', 'https://*:8443', 'https://.example.com', 'https://a,b', 'https://a\\b',
                       'https://a_b', 'https://a%2eb', 'https://a;b',
                       # Forms that differ from the browser Origin header.
                       'https://a:', 'https://a:443', 'https://a:08443', 'https://a:0', 'https://Dev.example.test',
                       'https://[::0001]', 'https://[0:0:0:0:0:0:0:1]:8443',
                       # Hosts that the browser reads as IPv4 or refuses, and IPv6 zone or mapped forms.
                       'https://127.1', 'https://0x7f.1', 'https://01.2.3.4', 'https://4294967295',
                       'https://1.2.3', 'https://1.2.3.256', 'https://a.0x1', 'https://[fe80::1%25eth0]',
                       'https://[::ffff:1.2.3.4]', 'https://-a-', 'https://a-.b'):
            with self.subTest(origin), self.assertRaises(ValueError):
                public_origin_allowed_host(origin)
        for value in (None, 0, False):
            with self.subTest(value), self.assertRaises(ValueError):
                public_origin_allowed_host(value)
        self.assertEqual(public_origin_allowed_host('https://a1.b-2.example'), 'a1.b-2.example')


    def test_edge_uses_the_one_origin_rule_and_maps_its_refusal(self):
        from chat_runtime import edge_allowed_host
        from runtime_composition import ORIGIN_MESSAGE
        from workspaces.firecracker import ProviderDenied
        self.assertEqual(edge_allowed_host('https://pilot.example:8443'), 'pilot.example')
        self.assertEqual(edge_allowed_host('https://app.dezk.ai'), 'app.dezk.ai')
        # ADR 0211 section 21: the service edge no longer keeps the looser released rule.
        for origin in ('https://Piloti.example:443', 'http://pilot.example'):
            with self.subTest(origin=origin), self.assertRaises(ProviderDenied) as refused:
                edge_allowed_host(origin)
            self.assertEqual(str(refused.exception), ORIGIN_MESSAGE)
        # The edge allows loopback and the public host; a launch service may give further hosts.
        from chat_runtime import edge_allowed_hosts
        self.assertEqual(edge_allowed_hosts(), '127.0.0.1,localhost')
        self.assertEqual(edge_allowed_hosts('https://app.dezk.ai'), '127.0.0.1,localhost,app.dezk.ai')
        from types import SimpleNamespace
        from chat_runtime import web_debug
        # S-h of audit 14: args with no edition take the tree's own edition, never the commercial arm.
        for tree_open, expected in ((False, 'true'), (True, 'false')):
            with self.subTest(tree_open=tree_open), patch('workspaces.edition.open_tree', return_value=tree_open):
                self.assertEqual(web_debug(SimpleNamespace(public_origin=None)), expected)
        # docs/editions.md: a Community Edition start, with no public origin, serves no debug pages.
        self.assertEqual(web_debug(SimpleNamespace(public_origin=None, edition='open')), 'false')
        self.assertEqual(web_debug(SimpleNamespace(public_origin='https://dev.example')), 'false')
        # ADR 0167 and the owner decision of 2026-11-25: a Community Edition start serves the public pages only when
        # the operator sets the switch; any other start serves them only when a launch service says so.
        from chat_runtime import public_pages
        on, off = {'DEZK_PUBLIC_PAGES': '1'}, {'DEZK_PUBLIC_PAGES': 'true'}
        for args, environ, expected in (
                (SimpleNamespace(edition='open'), on, True), (SimpleNamespace(edition='open'), off, False),
                (SimpleNamespace(edition='open'), {}, False), (SimpleNamespace(edition='commercial'), on, False),
                (SimpleNamespace(), on, False)):
            with self.subTest(args=args, environ=environ), patch('workspaces.edition.open_tree', return_value=False):
                self.assertIs(public_pages(args, environ=environ), expected)
        with patch('workspaces.edition.open_tree', return_value=True):
            self.assertIs(public_pages(SimpleNamespace(), environ=on), True)


    def test_start_accepts_the_web_options_and_composes_web_search(self):
        with patch.dict('os.environ', {}, clear=True):
            args = parse_args([*DEV_START, '--web-renewable'], demo_mode='start')
        # A start accepts the web options, and always composes web search.
        self.assertIs(args.web_renewable, True)
        self.assertIs(args.web_search, True)
        # An internal change retired every web probe option, so only these remain.
        self.assertEqual({name for name in vars(args) if name.startswith('web_')}, {'web_renewable', 'web_search'})


    def test_interactive_startup_rounds_is_removed(self):
        # ADR 0211 slice 6c: a launcher passes no such option (owner check, 2026-11-09).
        self.assertIn('unrecognized arguments',
                      refused(['--root', '/r', '--hostname-egress-mode', 'none',
                               '--interactive-startup-rounds', '4'], demo_mode='qualify-start'))

    def test_refused_dev_selection_touches_no_lock_or_store(self):
        with patch.dict('os.environ', {}, clear=True), patch.object(demo_runtime, 'fixture_root_lock') as lock, \
                patch.object(demo_runtime, 'run') as run, redirect_stderr(StringIO()), \
                self.assertRaises(SystemExit):
            demo_runtime.main(ROOTS, demo_mode='start')
        lock.assert_not_called()
        run.assert_not_called()


# A value for each probe option that takes one (ADR 0211).
PROBE_VALUES = {
    '--private-uid-exclusion': '10-20', '--fixture-model-kind': 'ollama',
    '--fixture-model-base-url': 'http://127.0.0.1:11434', '--fixture-model': 'm', '--fixture-model-context': '8192',
    '--fixture-model-max-output': '512', '--fixture-model-key-env': 'KEY',
}


def probe_argv(option):
    # docs/editions.md: a launch service adds its own probes; one that takes a value gets its first choice or a path.
    action = next(item for item in demo_runtime.launcher_parser('qualify-start')._actions
                  if option in item.option_strings)
    if action.nargs == 0:
        return [option]
    return [option, PROBE_VALUES.get(option) or (str(action.choices[0]) if action.choices else '/private/value')]


def registered(mode):
    return set(demo_runtime.parser_options(demo_runtime.launcher_parser(mode)))


class ProbeOptionTests(TestCase):
    """ADR 0211: the dev start parses no failure or qualification probe."""


    def test_each_probe_set_is_exactly_its_parser_group(self):
        start = set(demo_runtime.START_PROBE_OPTIONS)
        self.assertEqual(len(start), len(demo_runtime.START_PROBE_OPTIONS))
        dev = registered('start')
        self.assertFalse(dev & start)
        # docs/editions.md: a mode that a launch service registers, and a fixture mode, take the same start probes.
        for mode in ('qualify-start', *demo_runtime.fixture_modes(), *demo_runtime.service_modes()):
            self.assertEqual(registered(mode) - dev, start, mode)
        # docs/editions.md: a launch service adds its probes to this group; the open edition has only these.
        self.assertLessEqual(set(PROBE_VALUES), start)
        self.assertLessEqual(set(PROBE_VALUES), {option for option in start if len(probe_argv(option)) == 2})

    def test_start_refuses_every_probe(self):
        for option in demo_runtime.START_PROBE_OPTIONS:
            with self.subTest(option):
                error = refused([*DEV_START, *probe_argv(option)])
                self.assertIn('unrecognized arguments', error)
                self.assertIn(f'{option} needs the qualify-start mode', error)
                joined = '='.join(probe_argv(option))
                self.assertIn(f'{option} needs the qualify-start mode', refused([*DEV_START, joined]))


    def test_an_unknown_launcher_mode_is_refused(self):
        with self.assertRaisesRegex(ValueError, 'Unknown launcher mode'):
            parse_args(['--root', '/r'], demo_mode='fixture')


def harness_start(**settings):
    """The chat_demo arguments and the systemd-run command line of a crash matrix world start with ``settings``."""
    import qualify_crash_matrix
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    with TemporaryDirectory() as tmp, patch.object(qualify_crash_matrix.subprocess, 'run') as run, \
            patch.object(qualify_crash_matrix, 'check_inputs'):
        run.return_value = SimpleNamespace(returncode=1, stderr='stopped by the test')
        args = SimpleNamespace(report=Path(tmp) / 'report.json', env_file=[], src=Path('/src'),
                               state_root=Path('/s'), port=8443, public_origin='https://dev.example.test',
                               desktop_artifacts='/a', **settings)
        try:
            qualify_crash_matrix.Demo(args, 'test')._start()
        except RuntimeError as error:
            assert 'systemd-run failed' in str(error), error
        else:
            raise AssertionError('The world start did not stop at systemd-run.')
    command = run.call_args.args[0]
    assert 'start' not in command
    return command[command.index('qualify-start') + 1:], command


class DemoHarnessTests(TestCase):
    def test_a_harness_feature_off_reaches_the_dev_start(self):
        # docs/editions.md: the open edition has no crash_qualification launch part, so its harness unsets nothing.
        with as_open_edition():
            argv, command = harness_start()
        self.assertFalse(any(value.startswith('UnsetEnvironment=') for value in command))
        with patch.dict('os.environ', {}, clear=True):
            features = parse_args(argv, demo_mode='qualify-start').composition.features
        self.assertTrue(features.guest_tools and features.browser_tools)
        # Guest tools off turns browser tools off too, so the start is not refused.
        argv, _ = harness_start(guest_tools=False)
        self.assertIn('--no-guest-tools', argv)
        self.assertIn('--no-browser-tools', argv)
        with patch.dict('os.environ', {}, clear=True):
            features = parse_args(argv, demo_mode='qualify-start').composition.features
        self.assertFalse(features.guest_tools or features.browser_tools)


class CompositionContractTests(TestCase):
    def test_direct_construction_refuses_each_conflict(self):
        cases = {
            'Unknown runtime composition': dict(profile='pilot'),
            'requires node authority': dict(node_authority=False, browser_tools=False),
            # docs/editions.md: a member that no launch service of the edition composes, or a missing one.
            'features are explicit': dict(members={'no_such_feature': True}),
            'Browser tools require': dict(guest_tools=False),
            'Node authority requires': dict(egress=Egress(None, ())),
            'Unknown hostname egress': dict(egress=Egress('open', ())),
            'explicit selections': dict(alerts=1),
            'backup selection of the start': dict(durable_backup=False),
            'Skill runtime profile requires': dict(skill_runtime_profile='Bad Name'),
            'Assistant bots require': dict(assistant_bots=True, admin_assistant=False),
            'separate directories': dict(state_root=Path('/var/lib/dev/run-1/')),
            'start roots are host paths': dict(root='/var/lib/dev/run-1'),
            'roots are host paths': dict(artifacts=PureWindowsPath('C:/artifacts')),
            'runs for 60 to 86400 seconds': dict(interactive_seconds=True),
            'Port must be between': dict(port='8443'),
            'numeric IP address': dict(listen_address=None),
            'Public origin must be': dict(public_origin='https://dev.example.test/path'),
            'Unknown desktop resource profile': dict(desktop_resource_profile='large'),
            'Invalid host memory reserve': dict(host_memory_reserve_gib=65537),
            'room admission bound': dict(room_admission_bound=0),
            'successor wait': dict(successor_wait=990.0),
        }
        for message, changes in cases.items():
            with self.subTest(message), self.assertRaisesRegex(CompositionRefused, message):
                dev(**changes)
        for resolvers in ((['1.1.1.1', 53],), (('not-an-ip', 53),), (('1.1.1.1', 99999),),
                          (('1.1.1.1', 0),), (('0.0.0.0', 53),), (('1.1.1.1', True),), (('1.1.1.1',),)):
            with self.subTest(resolvers), self.assertRaisesRegex(CompositionRefused, 'Unknown hostname egress'):
                dev(egress=Egress('allow-all', resolvers))
        # Direct construction with a resolver and no mode gets the launcher's message.
        with self.assertRaisesRegex(CompositionRefused, 'Public hostname DNS requires'):
            dev(egress=Egress(None, (('1.1.1.1', 53),)))
        for value in ('yes', 1, 0, 1.0, None):
            with self.subTest(value), self.assertRaisesRegex(CompositionRefused, 'explicit selections'):
                dev(assistant_bots=value)
        for value in ('yes', 1, None):
            with self.subTest(value), self.assertRaisesRegex(CompositionRefused, 'explicit selections'):
                dev(web_search=value)

    def test_replace_revalidates(self):
        with self.assertRaisesRegex(CompositionRefused, 'Browser tools require'):
            replace(dev(), features=replace(dev().features, guest_tools=False))
        with self.assertRaisesRegex(CompositionRefused, 'successor wait'):
            replace(dev(), deployment=replace(dev().deployment, successor_wait=-1))
        with self.assertRaisesRegex(CompositionRefused, 'deployment selection'):
            replace(dev(), deployment=None)


    def test_selector_refuses_a_missing_deployment_name(self):
        for name in DEPLOYMENT_FIELDS:
            requested = {key: value for key, value in DEPLOYMENT.items() if key != name}
            with self.subTest(name), self.assertRaisesRegex(CompositionRefused, 'deployment selection: ' + name):
                dev_composition(requested, {})

    def test_selector_passes_non_bool_values_to_the_check(self):
        for name, value, message in (
                ('assistant_bots', 1, 'explicit selections'), ('web_renewable', 1, 'explicit selections'),
                ('alerts', 0, 'explicit selections'),
                ('hostname_egress_resolver', [['1.1.1.1', '53']], 'Unknown hostname egress'),
                ('hostname_egress_resolver', ['1.1.1.1'], 'Unknown hostname egress'),
                ('hostname_egress_resolver', 5, 'Unknown hostname egress'),
                ('hostname_egress_resolver', False, 'Unknown hostname egress'),
                ('hostname_egress_resolver', '', 'Unknown hostname egress')):
            with self.subTest(name=name, value=value), self.assertRaisesRegex(CompositionRefused, message):
                dev_composition({**DEPLOYMENT, **STORAGE, name: value}, {})
        self.assertEqual(dev_composition({**DEPLOYMENT, **STORAGE, 'hostname_egress_resolver': [['9.9.9.9', 53]]}, {}).egress,
                         Egress('allow-all', (('9.9.9.9', 53),)))


class StorageCompositionTests(TestCase):

    def test_missing_or_invalid_storage_is_a_composition_refusal(self):
        requested = {**DEPLOYMENT, **STORAGE}
        for name in storage_fields():
            with self.subTest(name=name), self.assertRaisesRegex(CompositionRefused, 'needs its storage selection'):
                dev_composition({key: value for key, value in requested.items() if key != name}, {})
        with self.assertRaisesRegex(CompositionRefused, 'profile paths'):
            dev_composition({**requested, 'alert_database_profile': '/untyped/path'}, {})
        with self.assertRaisesRegex(CompositionRefused, 'needs its storage selection'):
            replace(dev(), storage=None)
        with self.assertRaises(FrozenInstanceError):
            dev().storage.control_plane_db = 'postgresql'
