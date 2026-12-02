"""ADR 0211 owner decisions 7 and 8 (open decisions 8 and 9): the crash-matrix harness
refuses the persistent dev state root and an untrusted environment file before it starts anything."""
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import os
import subprocess
import tempfile
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import qualify_crash_matrix  # noqa: E402
from qualify_crash_matrix import (Demo, HarnessRefused, refuse_dev_state_root,  # noqa: E402
                                  refuse_untrusted_env_file)


class Paths(TestCase):
    # docs/editions.md: the harness without a launch part ``crash_qualification``, as in the open edition, so the
    # checks of the open harness run in each edition.
    parts = {'crash_qualification': None}

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        self.tmp.chmod(0o700)
        from testing.launcher_test_support import launch_parts
        self.enterContext(launch_parts(**self.parts))

    def env_file(self, name='world.env', mode=0o600):
        path = self.tmp / name
        path.write_text('EXAMPLE=fixture\n')
        path.chmod(mode)
        return path


class DevStateRootTests(Paths):
    def test_each_persistent_state_root_of_the_tree_is_refused(self):
        # The tree gives its persistent state roots (state_root_guard.host_state_roots); an open tree has none.
        persistent = Path('/var/lib/fixture-host/state/persistent')
        with patch.object(qualify_crash_matrix, 'host_state_roots', return_value=(persistent,)):
            for root in (persistent, str(persistent) + '/', persistent / 'inner', '/var/lib/fixture-host/state/x/../persistent',
                         '/var/lib/fixture-host/state', '/'):
                with self.subTest(root=root), self.assertRaisesRegex(HarnessRefused, 'persistent state root of this host'):
                    refuse_dev_state_root(root)
        # The checkout's sign-in (ADR 0245): a code of the step of the last sign-in is refused, so the
        # driver waits for the next step and enters its code, once.
        from contextlib import nullcontext
        from qualify_crash_matrix import enter_second_factor, totp_code
        class Page:
            def __init__(self, refusals):
                self.refusals, self.codes, self.alert = refusals, [], 0
            def fill(self, selector, code):
                self.codes.append(code)
            def expect_navigation(self, timeout):
                return nullcontext()
            def click(self, selector):
                self.alert = 1 if len(self.codes) <= self.refusals else 0
            def locator(self, selector):
                return type('Alert', (), {'count': lambda inner: self.alert})()
        secret, now, slept = 'JBSWY3DPEHPK3PXP', [1_800_000_007.0], []
        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds
        record = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'steps.json'
        for refusals, codes, waits in ((0, 1, []), (1, 2, [24.0]), (2, 2, [24.0])):
            record.unlink(missing_ok=True)
            page, slept[:], now[0] = Page(refusals), [], 1_800_000_007.0
            enter_second_factor(page, secret, clock=lambda: now[0], sleep=sleep, record=record)
            self.assertEqual((len(page.codes), slept), (codes, waits))
            if codes == 2:
                self.assertEqual(page.codes, [totp_code(secret, 1_800_000_007.0), totp_code(secret, 1_800_000_031.0)])
                self.assertNotEqual(page.codes[0], page.codes[1])
        # A second sign-in in the step of the first waits for the next step and is not refused: each refusal
        # counts as a sign-in failure, and ten in 15 minutes lock the username.
        record.unlink()
        page, slept[:], now[0] = Page(0), [], 1_800_000_007.0
        enter_second_factor(page, secret, clock=lambda: now[0], sleep=sleep, record=record)
        now[0] += 5
        enter_second_factor(page, secret, clock=lambda: now[0], sleep=sleep, record=record)
        self.assertEqual((slept, page.codes[1]), ([19.0], totp_code(secret, 1_800_000_031.0)))

    def test_equal_nested_containing_and_symlinked_roots_are_refused(self):
        dev = self.tmp / 'state' / 'dev'
        dev.mkdir(parents=True)
        link = self.tmp / 'link'
        link.symlink_to(dev)
        for root in (dev, dev / 'inner' / 'deeper', self.tmp / 'state', self.tmp, link, link / 'inner',
                     self.tmp / 'state' / 'other' / '..' / 'dev'):
            with self.subTest(root=root), self.assertRaises(HarnessRefused):
                refuse_dev_state_root(root, dev_roots=(dev,))

    def test_a_private_root_beside_the_dev_root_is_accepted(self):
        dev = self.tmp / 'state' / 'dev'
        dev.mkdir(parents=True)
        for root in (self.tmp / 'state' / 'dev-1', self.tmp / 'state' / 'private', self.tmp / 'elsewhere'):
            with self.subTest(root=root):
                refuse_dev_state_root(root, dev_roots=(dev,))
        refuse_dev_state_root('/var/lib/agent-platform/state/crash-matrix-1')


class EnvFileTests(Paths):
    def test_a_private_file_of_this_user_is_accepted(self):
        for mode in (0o600, 0o640, 0o644, 0o400):
            with self.subTest(mode=oct(mode)):
                refuse_untrusted_env_file(self.env_file(mode=mode))

    def test_a_group_or_world_writable_file_is_refused(self):
        for mode in (0o620, 0o602, 0o666, 0o660):
            with self.subTest(mode=oct(mode)), self.assertRaisesRegex(HarnessRefused, 'writable'):
                refuse_untrusted_env_file(self.env_file(mode=mode))

    def test_a_file_of_another_user_is_refused(self):
        path = self.env_file()
        with self.assertRaisesRegex(HarnessRefused, 'owned by uid'):
            refuse_untrusted_env_file(path, uid=os.geteuid() + 1)

    def test_a_symlink_and_a_path_through_a_symlink_are_refused(self):
        target = self.env_file()
        link = self.tmp / 'link.env'
        link.symlink_to(target)
        with self.assertRaisesRegex(HarnessRefused, 'symlink'):
            refuse_untrusted_env_file(link)
        directory = self.tmp / 'linked-directory'
        directory.symlink_to(self.tmp)
        with self.assertRaisesRegex(HarnessRefused, 'symlink'):
            refuse_untrusted_env_file(directory / target.name)

    def test_a_file_in_a_shared_or_foreign_directory_is_refused(self):
        shared = self.tmp / 'shared'
        shared.mkdir()
        path = shared / 'world.env'
        path.write_text('A=1\n')
        path.chmod(0o600)
        for mode in (0o770, 0o757, 0o1777):
            with self.subTest(mode=oct(mode)), self.assertRaisesRegex(HarnessRefused, 'directory'):
                shared.chmod(mode)
                refuse_untrusted_env_file(path)
        shared.chmod(0o755)
        refuse_untrusted_env_file(path)
        with patch.object(qualify_crash_matrix.os, 'lstat', side_effect=lambda name: (
                SimpleNamespace(st_mode=0o40755, st_uid=os.geteuid() + 1) if name == str(shared)
                else os.stat(name, follow_symlinks=False))), self.assertRaisesRegex(HarnessRefused, 'directory'):
            refuse_untrusted_env_file(path)

    def test_the_optional_prefix_is_named_in_the_refusal(self):
        with self.assertRaisesRegex(HarnessRefused, 'optional prefix'):
            refuse_untrusted_env_file(f'-{self.env_file()}')

    def test_a_missing_relative_or_non_regular_path_is_refused(self):
        with self.assertRaisesRegex(HarnessRefused, 'cannot be read'):
            refuse_untrusted_env_file(self.tmp / 'missing.env')
        with self.assertRaisesRegex(HarnessRefused, 'absolute'):
            refuse_untrusted_env_file('world.env')
        directory = self.tmp / 'directory.env'
        directory.mkdir(mode=0o700)
        with self.assertRaisesRegex(HarnessRefused, 'regular file'):
            refuse_untrusted_env_file(directory)


class RefusedBeforeStartTests(Paths):
    def args(self, **changes):
        values = dict(report=self.tmp / 'report.json', env_file=[], src=Path('/src'),
                      state_root=self.tmp / 'private-state', port=8443, public_origin='https://dev.example.test',
                      desktop_artifacts='/a')
        return SimpleNamespace(**{**values, **changes})

    def assertNothingStarted(self, args, message):
        with patch.object(qualify_crash_matrix.subprocess, 'run') as run, \
                patch.object(qualify_crash_matrix.subprocess, 'Popen') as popen:
            with self.assertRaisesRegex(HarnessRefused, message):
                Demo(args, 'test').start()
        run.assert_not_called()
        popen.assert_not_called()
        self.assertFalse((self.tmp / 'report-worlds').exists())

    def test_demo_refuses_the_dev_state_root_before_systemd_run(self):
        with patch.object(qualify_crash_matrix, 'host_state_roots', return_value=(self.tmp / 'private-state',)):
            self.assertNothingStarted(self.args(), 'persistent state root of this host')

    def test_a_refusal_on_a_retry_runs_no_systemctl(self):
        good = self.env_file('good.env')
        demo = Demo(self.args(env_file=[str(good)]), 'test')
        real_start = Demo._start.__get__(demo)

        def first_attempt():
            good.chmod(0o666)  # the file changes after the first attempt
            raise RuntimeError('test died during start')

        with patch.object(qualify_crash_matrix, 'sh') as sh, \
                patch.object(qualify_crash_matrix.subprocess, 'run') as run, \
                patch.object(qualify_crash_matrix.os, 'getloadavg', return_value=(0, 0, 0)), \
                patch.object(demo, '_start') as attempts:
            calls = iter([first_attempt, real_start])
            attempts.side_effect = lambda: next(calls)()
            with self.assertRaisesRegex(HarnessRefused, 'writable'):
                demo.start(attempts=3)
        # Only the reset-failed of the first, died attempt ran; the refused retry ran nothing.
        self.assertEqual([call.args[:2] for call in sh.call_args_list], [('systemctl', 'reset-failed')])
        run.assert_not_called()

    def test_demo_refuses_an_untrusted_env_file_before_systemd_run(self):
        good = self.env_file('good.env')
        bad = self.env_file('bad.env', mode=0o666)
        self.assertNothingStarted(self.args(env_file=[str(good), str(bad)]), 'writable')


    def test_main_refuses_before_the_root_check_or_any_worker(self):
        bad = self.env_file('bad.env', mode=0o622)
        user = os.geteuid() or 1000
        if os.geteuid() == 0:  # on the root-run host the files belong to the patched user
            os.chown(self.tmp, user, -1)
            os.chown(bad, user, -1)
        persistent = self.tmp / 'persistent'
        cases = ((['--state-root', str(persistent)], 'persistent state root of this host'),
                 (['--state-root', str(self.tmp / 'private'), '--env-file', str(bad)], 'writable'))
        for options, message in cases:
            argv = options + ['--src', '/src', '--report', str(self.tmp / 'report.json'), '--parallel', '2',
                              '--public-origin', 'https://dev.example.test']
            # A non-root user: a root check that ran first would exit with "root required".
            with self.subTest(options=options), \
                    patch.object(qualify_crash_matrix.os, 'geteuid', return_value=user), \
                    patch.object(qualify_crash_matrix, 'host_state_roots', return_value=(persistent,)), \
                    patch.object(qualify_crash_matrix.subprocess, 'Popen') as popen, \
                    patch.object(qualify_crash_matrix.subprocess, 'run') as run, redirect_stderr(StringIO()):
                with self.assertRaises(SystemExit) as refused:
                    qualify_crash_matrix.main(argv)
                self.assertIn('Refused', str(refused.exception.code))
                self.assertIn(message, str(refused.exception.code))
                popen.assert_not_called()
                run.assert_not_called()
