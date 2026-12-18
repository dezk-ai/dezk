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
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent_platform_runtime import (RuntimeProfileRefused, launch_dev, main,
                                          source_runtime)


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

        import asyncio
        import os
        import socket
        import stat
        import sys
        import aiohttp
        from aiohttp import web

        scripts_dir = str(Path(__file__).resolve().parents[1] / 'scripts')
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from chat_runtime import bind_edge_site, unlink_edge_socket

        # ADR 0217: keep edge-socket coverage inside this existing test (0 net new test methods).
        async def check_unix_edge():
            with TemporaryDirectory() as sock_dir:
                sock_path = Path(sock_dir) / 'edge.sock'
                app = web.Application()
                app.router.add_get('/ping', lambda _req: web.Response(text='ok'))
                runner = web.AppRunner(app)
                await runner.setup()
                bound = None
                try:
                    _, bound = await bind_edge_site(runner, listen_address='127.0.0.1', port=0, edge_socket=str(sock_path))
                    self.assertEqual(bound.path, sock_path)
                    st = os.lstat(sock_path)
                    self.assertEqual(stat.S_IMODE(st.st_mode), 0o660)
                    async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=str(sock_path))) as client:
                        async with client.get('http://localhost/ping') as resp:
                            self.assertEqual(resp.status, 200)
                            self.assertEqual(await resp.text(), 'ok')

                    # Active flock + listening socket must be refused without disturbing the live listener.
                    runner_dup = web.AppRunner(app)
                    await runner_dup.setup()
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'Refusing active edge socket path'):
                            await bind_edge_site(
                                runner_dup, listen_address='127.0.0.1', port=0, edge_socket=str(sock_path),
                            )
                    finally:
                        await runner_dup.cleanup()

                    # Identity-checked unlink refuses wrong inode and removes matching inode.
                    self.assertFalse(unlink_edge_socket(sock_path, (st.st_dev, st.st_ino + 1)))
                    self.assertTrue(os.path.lexists(sock_path))
                    self.assertTrue(unlink_edge_socket(sock_path, (st.st_dev, st.st_ino)))
                    self.assertFalse(os.path.lexists(sock_path))

                    # Even if the socket path is unlinked externally, the held flock still blocks a second contender.
                    runner_held = web.AppRunner(app)
                    await runner_held.setup()
                    try:
                        with self.assertRaisesRegex(RuntimeError, 'Refusing active edge socket path'):
                            await bind_edge_site(
                                runner_held, listen_address='127.0.0.1', port=0, edge_socket=str(sock_path),
                            )
                    finally:
                        await runner_held.cleanup()
                finally:
                    await runner.cleanup()
                    if bound is not None:
                        bound.close()

                # Once closed and unlocked, a stale (closed) Unix socket is replaced cleanly.
                stale_path = Path(sock_dir) / 'stale.sock'
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as stale_sock:
                    stale_sock.bind(str(stale_path))
                    stale_sock.listen(1)
                runner_stale = web.AppRunner(app)
                await runner_stale.setup()
                bound_stale = None
                try:
                    _, bound_stale = await bind_edge_site(
                        runner_stale, listen_address='127.0.0.1', port=0, edge_socket=str(stale_path),
                    )
                    self.assertEqual(bound_stale.path, stale_path)
                finally:
                    await runner_stale.cleanup()
                    if bound_stale is not None:
                        bound_stale.close()

                # Unknown group fails before creating a socket file.
                bad_grp_path = Path(sock_dir) / 'badgrp.sock'
                runner_grp = web.AppRunner(app)
                await runner_grp.setup()
                try:
                    with self.assertRaisesRegex(RuntimeError, 'Unknown edge socket group'):
                        await bind_edge_site(
                            runner_grp,
                            listen_address='127.0.0.1',
                            port=0,
                            edge_socket=str(bad_grp_path),
                            edge_socket_group='nonexistent-dezk-group-xyz',
                        )
                    self.assertFalse(os.path.lexists(bad_grp_path))
                finally:
                    await runner_grp.cleanup()

                sym_path = Path(sock_dir) / 'sym.sock'
                sym_path.symlink_to(Path(sock_dir) / 'missing')
                runner2 = web.AppRunner(app)
                await runner2.setup()
                try:
                    with self.assertRaisesRegex(RuntimeError, 'Refusing non-socket'):
                        await bind_edge_site(runner2, listen_address='127.0.0.1', port=0, edge_socket=str(sym_path))
                finally:
                    await runner2.cleanup()

        asyncio.run(check_unix_edge())
