"""The untrusted inbound app relay (ADR 0138) over local sockets; not a guest qualification."""

import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from guest.desktop import app_relay


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    return port if port >= 1024 else free_port()


def request(port, command=('true',), cwd=''):
    return {'schema': 1, 'port': port, 'command': list(command), 'cwd': cwd}


class AppRelayTests(TestCase):
    def setUp(self):
        app_relay._started.clear()
        self.addCleanup(self.stop_children)

    def stop_children(self):
        for process in app_relay._started.values():
            if process.poll() is None:
                process.kill()
                process.wait()
        app_relay._started.clear()

    def exchange(self, home, value):
        edge, peer = socket.socketpair()
        thread = threading.Thread(target=app_relay.serve, args=(peer, home), daemon=True)
        thread.start()
        edge.sendall(json.dumps(value).encode() + b'\n')
        edge.settimeout(25)
        line = b''
        while not line.endswith(b'\n'):
            chunk = edge.recv(1)
            if not chunk:
                break
            line += chunk
        return edge, thread, json.loads(line) if line else None

    def test_requests_are_closed_and_bounded(self):
        for bad in (request(80), request(8080, command=()), request(8080, command=('',)),
                    request(8080, cwd='../x'), request(8080, cwd='/etc'), {**request(8080), 'extra': 1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app_relay.checked(bad)
        # A stop line names only a port.
        for bad in ({'schema': 1, 'stop': 80}, {'schema': 1, 'stop': '8080'}, {'schema': 2, 'stop': 8080},
                    {'schema': 1, 'stop': 8080, 'command': ['x']}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                app_relay.checked_stop(bad)

    def test_a_listening_app_is_connected_and_bytes_flow_both_ways(self):
        with socket.socket() as app, TemporaryDirectory() as home:
            app.bind(('127.0.0.1', 0))
            app.listen(1)
            port = app.getsockname()[1]

            def answer():
                connection, _ = app.accept()
                with connection:
                    data = connection.recv(1024)
                    connection.sendall(b'echo:' + data)
            threading.Thread(target=answer, daemon=True).start()
            edge, thread, reply = self.exchange(Path(home), request(port))
            with edge:
                self.assertEqual(reply, {'schema': 1, 'state': 'connected'})
                edge.sendall(b'ping')
                edge.shutdown(socket.SHUT_WR)
                self.assertEqual(edge.recv(1024), b'echo:ping')
            thread.join(5)

    def test_the_approved_command_starts_once_in_its_folder(self):
        port = free_port()
        with TemporaryDirectory() as home:
            folder = Path(home) / 'apps'
            folder.mkdir()
            (folder / 'app.py').write_text(
                'import os, socket\n'
                'listener = socket.create_server(("127.0.0.1", int(os.environ["PORT"])))\n'
                'open("started", "a").write("x")\n'
                'while True:\n'
                '    connection, _ = listener.accept()\n'
                '    connection.sendall(b"hello")\n'
                '    connection.close()\n')
            edge, thread, reply = self.exchange(Path(home), request(port, (sys.executable, 'app.py'), 'apps'))
            with edge:
                self.assertEqual(reply, {'schema': 1, 'state': 'started'})
                self.assertEqual(edge.recv(1024), b'hello')
            thread.join(5)
            edge, thread, reply = self.exchange(Path(home), request(port, (sys.executable, 'app.py'), 'apps'))
            edge.close()
            self.assertEqual(reply['state'], 'connected')
            self.assertEqual((folder / 'started').read_text(), 'x')
            self.assertTrue((Path(home) / '.app-logs' / f'{port}.log').exists())
            # A stop ends the program the relay started, and the port no longer answers.
            started = app_relay._started[port]
            edge, thread, reply = self.exchange(Path(home), {'schema': 1, 'stop': port})
            edge.close()
            self.assertEqual(reply, {'schema': 1, 'state': 'stopped'})
            self.assertIsNotNone(started.poll())
            with self.assertRaises(OSError):
                app_relay._connect(port).close()
            edge, thread, reply = self.exchange(Path(home), {'schema': 1, 'stop': port})
            edge.close()
            self.assertEqual(reply, {'schema': 1, 'state': 'idle'})
            # A program that the agent started itself, not the relay, also ends.
            other = subprocess.Popen([sys.executable, 'app.py'], cwd=folder, env={**os.environ, 'PORT': str(port)})
            self.addCleanup(other.kill)
            for _ in range(100):
                try:
                    app_relay._connect(port).close()
                    break
                except OSError:
                    threading.Event().wait(0.05)
            self.assertEqual(app_relay.stop(port), 'stopped')
            self.assertIsNotNone(other.wait(5))

    def test_a_command_that_exits_or_a_missing_folder_is_refused(self):
        with TemporaryDirectory() as home:
            edge, thread, reply = self.exchange(Path(home), request(free_port(), ('false',)))
            edge.close()
            self.assertEqual(reply['state'], 'refused')
            self.assertEqual(reply['reason'], 'start')
            self.assertEqual(reply['exit_code'], 1)
            edge, thread, reply = self.exchange(Path(home), request(free_port(), ('true',), 'missing'))
            edge.close()
            self.assertEqual(reply, {'schema': 1, 'state': 'refused', 'reason': 'start'})
            # Crashing command reports exit code and sanitized startup log tail.
            edge, thread, reply = self.exchange(
                Path(home),
                request(free_port(), (sys.executable, '-c', 'import sys; sys.stderr.write("boom traceback\\n"); sys.exit(2)')),
            )
            edge.close()
            self.assertEqual(reply['state'], 'refused')
            self.assertEqual(reply['reason'], 'start')
            self.assertEqual(reply['exit_code'], 2)
            self.assertTrue(reply['detail'].endswith('boom traceback'))
            # Log tail truncation, control-character sanitization, and symlink/hard-link refusal.
            logs = Path(home) / app_relay.LOG_DIRECTORY
            logs.mkdir(exist_ok=True)
            port = 8123
            (logs / f'{port}.log').write_bytes(b'prefix-' * 300 + b'line1\x00\x1bline2\tend\n')
            tail = app_relay.read_log_tail(Path(home), port, max_bytes=64)
            self.assertLessEqual(len(tail.encode('utf-8')), 64)
            self.assertNotIn('\x00', tail)
            self.assertNotIn('\x1b', tail)
            self.assertIn('line1  line2\tend', tail)
            secret_file = Path(home) / 'outside.txt'
            secret_file.write_text('host secret')
            (logs / '9999.log').symlink_to(secret_file)
            self.assertEqual(app_relay.read_log_tail(Path(home), 9999), '')
            os.link(secret_file, logs / '9998.log')
            self.assertEqual(app_relay.read_log_tail(Path(home), 9998), '')

    def test_a_folder_link_out_of_the_home_is_refused(self):
        with TemporaryDirectory() as home, TemporaryDirectory() as outside:
            (Path(home) / 'escape').symlink_to(outside)
            with self.assertRaises(ValueError):
                app_relay._folder(Path(home), 'escape')

    def test_the_command_runs_with_the_login_profile_and_unexpanded_arguments(self):
        port = free_port()
        with TemporaryDirectory() as home:
            # $HOME and a glob in an argument reach the program literally; no shell expands them.
            script = Path(home) / 'app.py'
            script.write_text(
                'import os, socket, sys\n'
                'open("argv", "w").write(repr(sys.argv[1:]))\n'
                'open("pythonpath", "w").write(os.environ["PYTHONPATH"])\n'
                'listener = socket.create_server(("127.0.0.1", int(os.environ["PORT"])))\n'
                'connection, _ = listener.accept()\n'
                'connection.sendall(b"ok")\n')
            edge, thread, reply = self.exchange(Path(home), request(port, (sys.executable, 'app.py', '$HOME', '*'), ''))
            edge.close()
            self.assertEqual(reply['state'], 'started')
            self.assertEqual((Path(home) / 'argv').read_text(), "['$HOME', '*']")
            # The app imports the packages the bot installed, as in its terminal.
            self.assertEqual((Path(home) / 'pythonpath').read_text(), app_relay.BOT_PACKAGES)

    def test_the_bots_package_folder_is_importable(self):
        self.assertEqual(app_relay.BOT_PACKAGES, app_relay.durable_packages())
        # ADR 0231: one folder per Python version; 3.12 keeps the original name.
        # The bot's own pip installs under a prefix, which comes first.
        self.assertEqual(app_relay.durable_packages((3, 12, 3)),
                         '/run/workspace/hermes/packages-3.12/lib/python3.12/site-packages:/run/workspace/hermes/site-packages')
        self.assertEqual(app_relay.durable_packages((3, 14, 4)),
                         '/run/workspace/hermes/packages-3.14/lib/python3.14/site-packages:/run/workspace/hermes/site-packages-3.14')
        # start.sh gives the worker the same folders; scripts/qualify_hermes_guest.py --lazy-installs
        # checks that in a real guest, from the running worker's own environment.
        # The worker puts the same folder, and what its .pth files add, after the sealed runtime.
        from guest.hermes.bootstrap import activate_durable_packages, package_site
        with TemporaryDirectory() as store, TemporaryDirectory() as extra, TemporaryDirectory() as prefix:
            Path(store, 'extra.pth').write_text(extra + '\n')
            own = package_site(prefix)
            os.makedirs(own)
            path = [own, store, '/opt/hermes-runtime/site-packages']
            with patch.dict(os.environ, {'HERMES_LAZY_INSTALL_TARGET': store, 'PIP_PREFIX': prefix}), \
                    patch.object(sys, 'path', path):
                activate_durable_packages()
                self.assertEqual(sys.path, ['/opt/hermes-runtime/site-packages', own, store, extra])
            path = ['/opt/hermes-runtime/site-packages']
            with patch.dict(os.environ, {'HERMES_LAZY_INSTALL_TARGET': store + '/missing'}), \
                    patch.object(sys, 'path', path):
                activate_durable_packages()
                self.assertEqual(sys.path, ['/opt/hermes-runtime/site-packages'])
