"""Synthetic named-profile call seam; no deployment or model turn."""
from argparse import Namespace


class FakeRuntimeLauncher:
    """The closed adapter before production producer and caller wiring."""

    def __init__(self, args: Namespace, *, parse_error=None, launch_error=None):
        self.args = args
        self.parse_error, self.launch_error = parse_error, launch_error
        self.calls = []

    def parse_args(self, options: list[str], *, demo_mode: str) -> Namespace:
        self.calls.append(('parse', list(options), demo_mode))
        if self.parse_error is not None:
            raise self.parse_error
        return self.args

    def launch_prepared(self, args: Namespace) -> None:
        self.calls.append(('launch', args))
        if self.launch_error is not None:
            raise self.launch_error


from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent_platform_runtime import (RuntimeProfileRefused, launch_dev, main,
                                          runtime_signals, source_runtime, start_compatible)


class NamedRuntimeTests(TestCase):

    def test_named_dev_refuses_missing_or_other_profile_before_launch(self):
        for args in (Namespace(), Namespace(composition=None), Namespace(composition=Namespace(profile='pilot'))):
            with self.subTest(args=args):
                fake = FakeRuntimeLauncher(args)
                with self.assertRaisesRegex(RuntimeProfileRefused, 'requires the composition of its profile'):
                    launch_dev([], runtime=fake)
                self.assertEqual(fake.calls, [('parse', [], 'start')])


    def test_named_cli_refuses_fixture_parser_result_without_launch(self):
        fake = FakeRuntimeLauncher(Namespace(composition=None))
        with patch('agent_platform_runtime.source_runtime', return_value=fake), \
                redirect_stderr(StringIO()) as error, self.assertRaises(SystemExit) as caught:
            main(['dev', '--root', '/synthetic/run'])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn('requires the composition of its profile', error.getvalue())
        self.assertEqual(fake.calls, [('parse', ['--root', '/synthetic/run'], 'start')])

    def test_missing_release_refuses_before_importing_adapter(self):
        with TemporaryDirectory() as directory, patch.object(Path, 'cwd', return_value=Path(directory)), \
                patch('importlib.import_module') as load, \
                self.assertRaisesRegex(RuntimeProfileRefused, 'trusted source release checkout'):
            source_runtime()
        load.assert_not_called()

    def test_a_preloaded_runtime_from_another_release_refuses_before_launch(self):
        other = Namespace(__file__='/synthetic/other/scripts/demo_runtime.py')
        with patch.object(Path, 'is_file', return_value=True), patch.object(Path, 'is_dir', return_value=True), \
                patch('importlib.import_module', return_value=other), \
                self.assertRaisesRegex(RuntimeProfileRefused, 'does not match'):
            source_runtime()


class ReleaseAdapterTests(TestCase):

    def test_real_parser_fixture_refuses_named_entry_before_lifecycle_checks(self):
        runtime = source_runtime()
        with patch.dict('os.environ', {}, clear=True), patch.object(runtime, 'launch_prepared') as launch, \
                patch.object(runtime, 'fixture_root_lock') as lock, \
                redirect_stderr(StringIO()), self.assertRaises(SystemExit) as caught:
            main(['dev', '--root', '/synthetic/run', '--profile', 'minimal'])
        self.assertEqual(caught.exception.code, 2)
        launch.assert_not_called()
        lock.assert_not_called()
