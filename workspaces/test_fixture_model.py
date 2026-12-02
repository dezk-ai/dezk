"""ADR 0200 amendment 2026-10-21: a synthetic fixture world registers its own model.

These tests check the launcher flags and the registration command. They run
no world, reach no model server, and read no key file.
"""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import demo_runtime  # noqa: E402
import fixture_model  # noqa: E402
from workspaces.firecracker import ProviderDenied  # noqa: E402


def parse(*flags, demo_mode='qualify-start', environment=None):
    with patch.dict(os.environ, environment or {}), contextlib.redirect_stderr(io.StringIO()):
        return demo_runtime.parse_args(['--root', '/var/test-fixture-model', '--state-root', '/var/test-fixture-state',
                                        '--interactive-seconds', '60', '--profile', 'minimal',
                                        '--hostname-egress-mode', 'none', *flags],
                                       demo_mode=demo_mode)


class FixtureModelFlagTests(TestCase):


    def test_incomplete_unkeyed_or_unset_flags_are_refused(self):
        for flags, environment in (
                (('--fixture-model-kind', 'ollama'), {}),
                (('--fixture-model-key-env', 'FIXTURE_MODEL_KEY'), {'FIXTURE_MODEL_KEY': 'k'}),
                (('--fixture-model-loopback-ollama', '--fixture-model-kind', 'ollama'), {}),
                (('--fixture-model-loopback-ollama', '--fixture-model-key-env', 'FIXTURE_MODEL_KEY'),
                 {'FIXTURE_MODEL_KEY': 'k'}),
                (('--fixture-model-kind', 'anthropic', '--fixture-model-base-url', 'https://api.anthropic.com',
                  '--fixture-model', 'claude-haiku-4-5-20251001'), {}),
                (('--fixture-model-kind', 'openai', '--fixture-model-base-url', 'https://models.example.test',
                  '--fixture-model', 'm', '--fixture-model-key-env', 'FIXTURE_MODEL_KEY'), {}),
                (('--fixture-model-kind', 'ollama', '--fixture-model-base-url', 'http://8.8.8.8:11434',
                  '--fixture-model', 'm'), {}),
                (('--fixture-model-loopback-ollama', '--fixture-model-context', '1024'), {})):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                parse(*flags, environment=environment)

    def test_a_served_world_never_takes_a_fixture_model(self):
        args = SimpleNamespace(fixture_model_loopback_ollama=True, fixture_model_kind=None,
                               fixture_model_base_url=None, fixture_model_name=None, fixture_model_key_env=None,
                               fixture_model_context=65536, fixture_model_max_output=1024,
                               model=True, web=True)

        class Parser:
            def error(self, message):
                raise SystemExit(message)
        with self.assertRaisesRegex(SystemExit, 'synthetic fixture worlds only'):
            fixture_model.checked(SimpleNamespace(**vars(args)), Parser(), fixture_world=False)
        with self.assertRaisesRegex(SystemExit, 'model workers and the web shell'):
            fixture_model.checked(SimpleNamespace(**{**vars(args), 'web': False}), Parser(), fixture_world=True)


class FixtureModelRegistrationTests(TestCase):
    SPEC = {'kind': 'openai', 'base_url': 'https://models.example.test', 'model': 'qwen3.8-flash-next',
            'context_tokens': 131072, 'max_output_tokens': 4096, 'key_env': 'FIXTURE_MODEL_KEY'}

    def register(self, returncode=0):
        calls = []

        def run(command, **options):
            calls.append((command, options))
            return subprocess.CompletedProcess(command, returncode)
        with contextlib.redirect_stderr(io.StringIO()):
            fixture_model.register(self.SPEC, company='bot-handoff', python='/runtime/.venv/bin/python',
                                   runtime='/runtime', environment={'SECURITY_AUDIT_SOCKET': '/run/audit.sock'},
                                   uid=510000, groups=(300007,), pass_fds=(), log_path=os.devnull, run=run,
                                   launcher_environment={'FIXTURE_MODEL_KEY': 'sk-synthetic', 'OTHER': 'x'})
        return calls

    def test_the_audited_step_runs_as_the_web_identity_with_the_key_by_name(self):
        [(command, options)] = self.register()
        self.assertEqual(command[:3], ['/runtime/.venv/bin/python', 'scripts/company_model_setup.py',
                                       '--configured-database'])
        self.assertEqual(command[command.index('--actor') + 1], fixture_model.ACTOR)
        # Members see the model's name, not the fixed registration label.
        self.assertEqual(command[command.index('--display-name') + 1], command[command.index('--model') + 1])
        self.assertEqual(command[command.index('--key-env') + 1], 'FIXTURE_MODEL_KEY')
        self.assertNotIn('sk-synthetic', command)
        self.assertEqual((options['user'], options['group'], options['extra_groups'], options['cwd']),
                         (510000, 510000, (300007,), '/runtime'))
        self.assertEqual(options['env'], {'SECURITY_AUDIT_SOCKET': '/run/audit.sock',
                                          'FIXTURE_MODEL_KEY': 'sk-synthetic'})

    def test_a_refused_registration_stops_the_start(self):
        with self.assertRaisesRegex(ProviderDenied, 'fixture model was not registered'):
            self.register(returncode=1)
