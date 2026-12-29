"""Guest browser relay unit checks with a fake CDP transport.

The relay is untrusted guest code. These tests cover its input and output
bounds only; they do not qualify Chromium, the vsock channel, or the host.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import threading
import time
from contextlib import ExitStack
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase, mock
from uuid import uuid4

from testing.browser_chrome_test_support import RELAY_PATH, load_relay
from testing.edition_test_support import commercial_support

relay = load_relay()


class FakeBrowser(relay.Browser):
    """Answer CDP calls from a scripted table without a process."""

    def __init__(self, answers):
        super().__init__()
        self.answers = answers
        self.calls = []
        self.process = mock.Mock(poll=mock.Mock(return_value=None))

    def wait_ready(self):
        # Readiness polling has its own test below; a scripted page is loaded.
        self.calls.append(('wait_ready', {}, True))

    def call(self, method, params=None, session=False):
        self.calls.append((method, params or {}, session))
        answer = self.answers[method]
        return answer(params or {}) if callable(answer) else answer

    def tab_state_path(self):
        if not hasattr(self, 'state_directory'):
            self.state_directory = TemporaryDirectory()
        return Path(self.state_directory.name) / relay.TAB_STATE_NAME

    def call_many(self, requests, seconds):
        """Answer each request in turn under the shared bound the relay set."""
        saved, previous = self.command_deadline, self.session
        bound = relay.time.monotonic() + seconds
        self.command_deadline = bound if saved is None else min(saved, bound)
        outcomes = []
        try:
            for method, params, session_id in requests:
                self.session = session_id
                try:
                    outcomes.append(self.call(method, params, session=session_id is not None))
                except (TimeoutError, RuntimeError) as exc:
                    outcomes.append(exc)
        finally:
            self.command_deadline, self.session = saved, previous
        return outcomes


class BrowserLogTests(TestCase):
    def test_private_profile_log_is_created_without_group_or_other_access(self):
        self.assertEqual(Path(relay.LOG).parent, Path(relay.PROFILE))
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'browser-relay.log'
            with mock.patch.object(relay, 'LOG', str(path)):
                with relay.open_browser_log() as stream:
                    stream.write(b'bounded diagnostic\n')
            details = path.stat()
            self.assertTrue(stat.S_ISREG(details.st_mode))
            self.assertEqual(stat.S_IMODE(details.st_mode), 0o600)
            self.assertEqual(details.st_uid, os.geteuid())

    def test_private_profile_log_refuses_a_symlink(self):
        with TemporaryDirectory() as temporary:
            target = Path(temporary) / 'target'
            target.write_bytes(b'unchanged')
            path = Path(temporary) / 'browser-relay.log'
            path.symlink_to(target)
            with mock.patch.object(relay, 'LOG', str(path)), self.assertRaises(OSError):
                relay.open_browser_log()
            self.assertEqual(target.read_bytes(), b'unchanged')

    def test_private_profile_log_refuses_an_existing_unsafe_mode(self):
        with TemporaryDirectory() as temporary:
            path = Path(temporary) / 'browser-relay.log'
            path.write_bytes(b'preserved')
            path.chmod(0o640)
            with mock.patch.object(relay, 'LOG', str(path)), self.assertRaises(RuntimeError):
                relay.open_browser_log()
            self.assertEqual(path.read_bytes(), b'preserved')

    def test_standalone_start_assigns_profile_parent_before_browser_launch(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            trace = root / 'trace'
            stub = root / 'stub'
            stub.write_text(f'#!{sys.executable}\nimport json,os,sys\n'
                            'with open(os.environ["TRACE"],"a") as f: '
                            'f.write(json.dumps([os.path.basename(sys.argv[0]),*sys.argv[1:]])+"\\n")\n')
            stub.chmod(0o755)
            for name in ('mkdir', 'mount', 'chown', 'chmod', 'ip', 'setpriv', 'browser-home', 'browser-downloads'):
                (root / name).symlink_to(stub)
            # Every guest command is a recorder; only this redirected file is written.
            script = (RELAY_PATH.parents[2] / 'guest/browser/start.sh').read_text()
            script = script.replace('/run/browser-resolv.conf', str(root / 'resolv'))
            script = script.replace('/usr/bin/python3 /opt/browser-home.py', 'browser-home')
            script = script.replace('/usr/bin/python3 /opt/browser-downloads.py', 'browser-downloads')
            # Nine recorder starts each run Python; that took more than 5 s on
            # a loaded CI runner. The limit only stops a hung script.
            subprocess.run(['/bin/sh', '-c', script], check=True, timeout=120,
                           env={**os.environ, 'PATH': str(root), 'TRACE': str(trace)})
            events = [json.loads(line) for line in trace.read_text().splitlines()]
            ownership = ['chown', '1000:1000', '/run/workspace']
            home = ['browser-home', '--standalone']
            # The relay starts with a closed environment: nothing of root's
            # environment, and the member's home as in the desktop session.
            launch = ['setpriv', '--reuid=1000', '--regid=1000', '--clear-groups', 'env', '-i',
                      'PATH=/usr/bin:/bin', 'HOME=/run/workspace/home', 'XDG_RUNTIME_DIR=/run/user/1000',
                      'LANG=C.UTF-8', '/usr/bin/python3', '/opt/browser-relay.py']
            self.assertIn(['mount', '/dev/vdb', '/run/workspace'], events)
            self.assertEqual([event for event in events if event[0] == 'setpriv'], [launch])
            self.assertIn(ownership, events)
            self.assertLess(events.index(ownership), events.index(launch))
            self.assertIn(['mkdir', '-p', '/run/user/1000'], events)
            self.assertLess(events.index(home), events.index(launch))
            self.assertIn(['chmod', '700', '/run/user/1000'], events)

    def test_chrome_gets_a_closed_environment_with_the_member_home(self):
        session = {'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/x',
                   'XDG_RUNTIME_DIR': '/elsewhere', 'HOME': '/', 'SECRET_TOKEN': 'synthetic', 'PATH': '/sbin'}
        self.assertEqual(relay.browser_environment(False, session),
                         {'PATH': '/usr/bin:/bin', 'HOME': '/run/workspace/home', 'LANG': 'C.UTF-8'})
        self.assertEqual(relay.browser_environment(True, session),
                         {'PATH': '/usr/bin:/bin', 'HOME': '/run/workspace/home', 'LANG': 'C.UTF-8',
                          'XDG_RUNTIME_DIR': '/run/user/1000', 'DISPLAY': ':0',
                          'WAYLAND_DISPLAY': 'wayland-0', 'DBUS_SESSION_BUS_ADDRESS': 'unix:path=/x'})
        self.assertEqual(relay.browser_environment(True, {})['XDG_RUNTIME_DIR'], '/run/user/1000')

    @mock.patch.object(relay, 'verify_download_storage')
    def test_start_requires_prepared_downloads_and_launches_with_the_closed_environment(self, verify):
        with TemporaryDirectory() as directory:
            home = Path(directory) / 'home'
            home.mkdir()
            downloads = home / 'Downloads'
            downloads.mkdir()
            browser = relay.Browser(visible=True)
            reply = {'sessionId': 'synthetic-session', 'product': 'Chrome'}
            with mock.patch.object(relay, 'PROFILE', directory), \
                    mock.patch.object(relay, 'LOG', str(Path(directory) / 'browser.log')), \
                    mock.patch.object(relay, 'DOWNLOADS', str(downloads)), \
                    mock.patch.dict(relay.os.environ, {'DISPLAY': ':0', 'SECRET_TOKEN': 'synthetic'}), \
                    mock.patch.object(relay.subprocess, 'Popen') as launch, \
                    mock.patch.object(browser, 'call', return_value=reply) as call, \
                    mock.patch.object(relay.time, 'sleep') as sleep:
                try:
                    browser.start()
                    environment = launch.call_args.kwargs['env']
                    # Chrome 152 that got download events at once crashed on its next
                    # download; the first command turns them on, once, after Chrome settled.
                    self.assertNotIn('Browser.setDownloadBehavior', [item.args[0] for item in call.call_args_list])
                    browser.download_events()
                    browser.download_events()
                    self.assertEqual([item.args for item in call.call_args_list
                                      if item.args[0] == 'Browser.setDownloadBehavior'],
                                     [('Browser.setDownloadBehavior', {'behavior': 'default', 'eventsEnabled': True})])
                    self.assertEqual(len(sleep.call_args_list), 1)
                    self.assertGreater(sleep.call_args.args[0], relay.DOWNLOAD_EVENTS_DELAY_SECONDS - 1)
                finally:
                    browser.release_process()
            self.assertTrue(downloads.is_dir())
            self.assertEqual(environment['HOME'], '/run/workspace/home')
            self.assertNotIn('SECRET_TOKEN', environment)
            verify.assert_called_once_with()
            (downloads / 'kept.pdf').write_bytes(b'%PDF-')
            self.assertTrue((downloads / 'kept.pdf').exists())


def evaluate_answers(values):
    # A page with no labelled links unless a test names some.
    values = {relay.LINKS_EXPRESSION: '[]', **values}

    def answer(params):
        return {'result': {'value': values[params['expression']]}}
    return answer


class ScreenshotAndCommandTests(TestCase):


    def test_unknown_and_malformed_actions_are_denied_before_any_call(self):
        browser = FakeBrowser({})
        for request in ({'action': 'evaluate', 'expression': '1'}, {'action': 'Find', 'text': 'x'},
                        {'action': 'click', 'x': 1024, 'y': 0}, {'action': 'type', 'text': 'x' * 513},
                        {'action': 'navigate', 'url': 'file:///etc/passwd'}):
            with self.subTest(request=request), self.assertRaises(ValueError):
                browser.command(request)
        self.assertEqual([call for call in browser.calls if call[0] not in ()], [])
        # A link from the terminal opens in a new, active tab of the visible browser; only an
        # http or https URL with a host and no user name, printable ASCII, at most 2048 characters.
        browser.visible = True
        for url in ('javascript:alert(1)', 'file:///etc/passwd', 'data:text/html,x', 'https://', 'https:///x',
                    'https://user@example.com/', 'https://example.com/\x07', 'https://example.com/ x',
                    'https://example.com/' + 'a' * 2029, None, 'example.com'):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, 'Invalid link'):
                browser.open_url(url)
        self.assertEqual(browser.calls, [])
        browser.answers.update({'Target.createTarget': {'targetId': 'link'}, 'Target.activateTarget': {}})
        url = 'https://claude.ai/oauth/authorize?code=true&state=' + 'a' * 1960
        self.assertEqual(browser.open_url(url), {})
        self.assertEqual([call[:2] for call in browser.calls if call[0].startswith('Target.')], [
            ('Target.createTarget', {'url': url}), ('Target.activateTarget', {'targetId': 'link'})])
        self.assertEqual(browser.tabs()['created'], [])


class RejectionReasonTests(TestCase):

    def test_the_proxy_carries_only_a_closed_controller_reason(self):
        for reply, expected in ((b'{"ok":false,"reason":"timeout"}\n', relay.ControllerRejected),
                                (b'{"ok":false,"reason":"anything"}\n', ValueError),
                                (b'{"ok":false}\n', ValueError)):
            with self.subTest(reply=reply), mock.patch.object(relay.socket, 'socket') as factory:
                connection = factory.return_value.__enter__.return_value
                connection.makefile.return_value.__enter__.return_value.readline.return_value = reply
                with self.assertRaises(expected):
                    relay.proxy_command({'action': 'open-window'})

        # The proxy sends a command that names a session to that session's own process.
        with TemporaryDirectory() as root, ExitStack() as stack:
            for name, value in (('SESSION_SOCKET', root + '/session-%s.sock'), ('SESSION_ROOT', root + '/profiles'),
                                ('SESSION_LOG', root + '/sessions.log'), ('PROFILE', relay.PROFILE),
                                ('LOG', relay.LOG)):
                stack.enter_context(mock.patch.object(relay, name, value))
            first, second = str(uuid4()), str(uuid4())
            sent, spawned, memory, refused = [], [], [2 * relay.SESSION_MEMORY_KIB], []

            def forward(request, path):
                sent.append((request, path))
                if refused:
                    raise refused.pop()
                return {'path': path}

            def spawn(command, **options):
                spawned.append(command[-2:])
                server = relay.socket.socket(relay.socket.AF_UNIX)
                server.bind(relay.SESSION_SOCKET % command[-1])
                server.listen(8)
                stack.callback(server.close)
                return mock.Mock(poll=mock.Mock(return_value=None))

            router = relay.SessionRouter('controller', spawn=spawn, forward=forward, available=lambda: memory[0])
            shared = {'schema': 1, 'action': 'read'}
            self.assertEqual(router.command(shared), {'path': 'controller'})
            self.assertEqual((sent, spawned), ([(shared, 'controller')], []))
            for key in (first, first, second):
                self.assertEqual(router.command({'action': 'read', 'session': key}),
                                 {'path': relay.SESSION_SOCKET % key})
            # One process for each session, and the forwarded command no longer names the session.
            self.assertEqual(spawned, [['--session', first], ['--session', second]])
            self.assertEqual(sent[1:], [({'action': 'read'}, relay.SESSION_SOCKET % key)
                                        for key in (first, first, second)])
            # The key becomes a folder and a socket name, so only a canonical UUID is one.
            for key in ('../x', first.upper(), 7):
                with self.assertRaises(ValueError):
                    router.command({'action': 'read', 'session': key})
            # A session that closed for idleness starts again; that command is sent once more.
            del sent[:]
            refused.append(ConnectionRefusedError())
            router.processes[first].wait = lambda timeout: router.processes[first].poll.configure_mock(return_value=0)
            os.unlink(relay.SESSION_SOCKET % first)
            self.assertEqual(router.command({'action': 'read', 'session': first}),
                             {'path': relay.SESSION_SOCKET % first})
            self.assertEqual((len(sent), spawned[2:]), (2, [['--session', first]]))
            # Too little available memory, or the session limit, refuses a new session with a closed reason.
            memory[0] = relay.SESSION_MEMORY_KIB - 1
            with self.assertRaises(relay.ControllerRejected) as denied:
                router.command({'action': 'read', 'session': str(uuid4())})
            self.assertEqual(denied.exception.reason, 'unavailable')
            memory[0] = 2 * relay.SESSION_MEMORY_KIB
            router.command({'action': 'read', 'session': str(uuid4())})
            with self.assertRaises(relay.ControllerRejected):
                router.command({'action': 'read', 'session': str(uuid4())})
            self.assertEqual(len(router.processes), relay.SESSION_LIMIT)
            # A fence closes each hidden Chrome before the visible one.
            del sent[:]
            router.command(dict(relay.FENCE_REQUEST))
            self.assertEqual([path for _, path in sent][-1], 'controller')
            self.assertEqual({path for _, path in sent[:-1]},
                             {relay.SESSION_SOCKET % key for key in router.processes})

            # Starting or restarting one session does not block other sessions.
            sess_a, sess_b, sess_c, sess_d = (str(uuid4()) for _ in range(4))
            gated_spawns = {}
            c_spawns = []
            c_spawns_lock = threading.Lock()
            refuse_next_a = []

            def bind_session_socket(session_key):
                sock_path = relay.SESSION_SOCKET % session_key
                if os.path.lexists(sock_path):
                    os.unlink(sock_path)
                server = relay.socket.socket(relay.socket.AF_UNIX)
                server.bind(sock_path)
                server.listen(8)
                stack.callback(server.close)

            def concurrent_forward(request, path):
                if path == relay.SESSION_SOCKET % sess_a and refuse_next_a:
                    raise refuse_next_a.pop()
                return {'path': path}

            def concurrent_spawn(command, **options):
                session_key = command[-1]
                if session_key == sess_c:
                    with c_spawns_lock:
                        c_spawns.append(session_key)
                if session_key not in gated_spawns:
                    bind_session_socket(session_key)
                return mock.Mock(poll=mock.Mock(return_value=None))

            def concurrent_sleep(_seconds):
                for session_key, (probing_ev, allow_ev) in list(gated_spawns.items()):
                    if not probing_ev.is_set():
                        probing_ev.set()
                        allow_ev.wait(5)
                        bind_session_socket(session_key)
                        gated_spawns.pop(session_key, None)
                        return

            concurrent = relay.SessionRouter(
                'controller', spawn=concurrent_spawn, forward=concurrent_forward,
                available=lambda: relay.SESSION_LIMIT * relay.SESSION_MEMORY_KIB, sleep=concurrent_sleep)
            # 1. Existing session b responds while session a is mid-readiness poll.
            self.assertEqual(concurrent.command({'action': 'read', 'session': sess_b}),
                             {'path': relay.SESSION_SOCKET % sess_b})
            a_probing, a_allow = threading.Event(), threading.Event()
            gated_spawns[sess_a] = (a_probing, a_allow)
            a_result = []

            def run_command(target, session_key):
                try:
                    target.append(('ok', concurrent.command({'action': 'read', 'session': session_key})))
                except Exception as exc:
                    target.append(('err', exc))

            a_thread = threading.Thread(target=run_command, args=(a_result, sess_a), daemon=True)
            try:
                a_thread.start()
                self.assertTrue(a_probing.wait(5))
                self.assertEqual(concurrent.command({'action': 'read', 'session': sess_b}),
                                 {'path': relay.SESSION_SOCKET % sess_b})
            finally:
                a_allow.set()
                a_thread.join(5)
            self.assertFalse(a_thread.is_alive())
            self.assertEqual(a_result, [('ok', {'path': relay.SESSION_SOCKET % sess_a})])

            # 2. Existing session b responds while session a is waiting on old.wait() during restart.
            waiting_exit, allow_exit = threading.Event(), threading.Event()
            old_a = concurrent.processes[sess_a]

            def wait_old(timeout):
                waiting_exit.set()
                allow_exit.wait(5)
                old_a.poll.configure_mock(return_value=0)

            old_a.wait = wait_old
            refuse_next_a.append(ConnectionRefusedError())
            os.unlink(relay.SESSION_SOCKET % sess_a)
            a_restart = []
            a_thread = threading.Thread(target=run_command, args=(a_restart, sess_a), daemon=True)
            try:
                a_thread.start()
                self.assertTrue(waiting_exit.wait(5))
                self.assertEqual(concurrent.command({'action': 'read', 'session': sess_b}),
                                 {'path': relay.SESSION_SOCKET % sess_b})
            finally:
                allow_exit.set()
                a_thread.join(5)
            self.assertFalse(a_thread.is_alive())
            self.assertEqual(a_restart, [('ok', {'path': relay.SESSION_SOCKET % sess_a})])

            # 3. Concurrent starts for c spawn once, and in-flight c counts toward SESSION_LIMIT.
            c_probing, c_allow = threading.Event(), threading.Event()
            gated_spawns[sess_c] = (c_probing, c_allow)
            c_one, c_two = [], []
            c_thread_one = threading.Thread(target=run_command, args=(c_one, sess_c), daemon=True)
            c_thread_two = threading.Thread(target=run_command, args=(c_two, sess_c), daemon=True)
            try:
                c_thread_one.start()
                self.assertTrue(c_probing.wait(5))
                c_thread_two.start()
                wait_deadline = time.monotonic() + 2
                while concurrent._session_locks.get(sess_c, [None, 0])[1] < 2 and time.monotonic() < wait_deadline:
                    time.sleep(0.005)
                self.assertEqual(concurrent._session_locks.get(sess_c, [None, 0])[1], 2)
                with self.assertRaises(relay.ControllerRejected) as denied:
                    concurrent.command({'action': 'read', 'session': sess_d})
                self.assertEqual(denied.exception.reason, 'unavailable')
            finally:
                c_allow.set()
                c_thread_one.join(5)
                c_thread_two.join(5)
            self.assertFalse(c_thread_one.is_alive())
            self.assertFalse(c_thread_two.is_alive())
            self.assertEqual(c_spawns, [sess_c])
            self.assertEqual(c_one, [('ok', {'path': relay.SESSION_SOCKET % sess_c})])
            self.assertEqual(c_two, [('ok', {'path': relay.SESSION_SOCKET % sess_c})])
            self.assertEqual(concurrent._starting, {})
            self.assertEqual(concurrent._session_locks, {})

            # 4. In-flight session reserves memory, and timed-out startup terminates and cleans up.
            sess_e, sess_f, sess_timeout = str(uuid4()), str(uuid4()), str(uuid4())
            e_probing, e_allow = threading.Event(), threading.Event()
            gated_spawns[sess_e] = (e_probing, e_allow)
            mem_router = relay.SessionRouter(
                'controller', spawn=concurrent_spawn, forward=concurrent_forward,
                available=lambda: relay.SESSION_MEMORY_KIB, sleep=concurrent_sleep)
            e_result = []

            def run_e():
                try:
                    e_result.append(('ok', mem_router.command({'action': 'read', 'session': sess_e})))
                except Exception as exc:
                    e_result.append(('err', exc))

            e_thread = threading.Thread(target=run_e, daemon=True)
            try:
                e_thread.start()
                self.assertTrue(e_probing.wait(5))
                with self.assertRaises(relay.ControllerRejected) as denied:
                    mem_router.command({'action': 'read', 'session': sess_f})
                self.assertEqual(denied.exception.reason, 'unavailable')
            finally:
                e_allow.set()
                e_thread.join(5)
            self.assertFalse(e_thread.is_alive())
            self.assertEqual(e_result, [('ok', {'path': relay.SESSION_SOCKET % sess_e})])

            clock_ticks = iter([0.0, relay.SESSION_START_SECONDS + 1])
            hung_proc = mock.Mock(poll=mock.Mock(return_value=None), terminate=mock.Mock(), wait=mock.Mock(),
                                  kill=mock.Mock())
            fail_router = relay.SessionRouter(
                'controller', spawn=lambda _cmd, **_opts: hung_proc, forward=concurrent_forward,
                available=lambda: relay.SESSION_MEMORY_KIB, clock=lambda: next(clock_ticks),
                sleep=lambda _s: None)
            with self.assertRaises(relay.ControllerRejected) as denied:
                fail_router.command({'action': 'read', 'session': sess_timeout})
            self.assertEqual(denied.exception.reason, 'unavailable')
            hung_proc.terminate.assert_called_once_with()
            hung_proc.wait.assert_called_once_with(timeout=2)
            hung_proc.kill.assert_not_called()
            self.assertEqual(fail_router._starting, {})
            self.assertNotIn(sess_timeout, fail_router.processes)
            self.assertEqual(fail_router._session_locks, {})

            # If SIGTERM does not exit within the wait bound, escalate to kill and reap.
            clock_ticks = iter([0.0, relay.SESSION_START_SECONDS + 1])
            stubborn_proc = mock.Mock(
                poll=mock.Mock(return_value=None), terminate=mock.Mock(), kill=mock.Mock(),
                wait=mock.Mock(side_effect=[relay.subprocess.TimeoutExpired('session', 2), 0]))
            fail_router.spawn = lambda _cmd, **_opts: stubborn_proc
            with self.assertRaises(relay.ControllerRejected) as denied:
                fail_router.command({'action': 'read', 'session': sess_timeout})
            self.assertEqual(denied.exception.reason, 'unavailable')
            stubborn_proc.terminate.assert_called_once_with()
            stubborn_proc.kill.assert_called_once_with()
            self.assertEqual(stubborn_proc.wait.call_args_list, [mock.call(timeout=2), mock.call(timeout=2)])

            # 5. FENCE_REQUEST waits for an in-flight start, blocks new starts, and flushes the booted session.
            sess_g, sess_h = str(uuid4()), str(uuid4())
            g_probing, g_allow = threading.Event(), threading.Event()
            gated_spawns[sess_g] = (g_probing, g_allow)
            fenced_paths = []
            fence_done = threading.Event()

            def fence_forward(request, path):
                if request == relay.FENCE_REQUEST:
                    fenced_paths.append(path)
                return {'path': path}

            fence_router = relay.SessionRouter(
                'controller', spawn=concurrent_spawn, forward=fence_forward,
                available=lambda: relay.SESSION_LIMIT * relay.SESSION_MEMORY_KIB, sleep=concurrent_sleep)
            g_result, fence_result = [], []

            def run_g():
                try:
                    g_result.append(('ok', fence_router.command({'action': 'read', 'session': sess_g})))
                except Exception as exc:
                    g_result.append(('err', exc))

            def run_fence():
                try:
                    fence_result.append(('ok', fence_router.command(dict(relay.FENCE_REQUEST))))
                except Exception as exc:
                    fence_result.append(('err', exc))
                finally:
                    fence_done.set()

            g_thread = threading.Thread(target=run_g, daemon=True)
            f_thread = threading.Thread(target=run_fence, daemon=True)
            try:
                g_thread.start()
                self.assertTrue(g_probing.wait(5))
                f_thread.start()
                wait_deadline = time.monotonic() + 2
                while fence_router._fencing < 1 and time.monotonic() < wait_deadline:
                    time.sleep(0.005)
                self.assertEqual(fence_router._fencing, 1)
                self.assertFalse(fence_done.is_set())
                with self.assertRaises(relay.ControllerRejected) as denied:
                    fence_router.command({'action': 'read', 'session': sess_h})
                self.assertEqual(denied.exception.reason, 'unavailable')
            finally:
                g_allow.set()
                g_thread.join(5)
                f_thread.join(5)
            self.assertFalse(g_thread.is_alive())
            self.assertFalse(f_thread.is_alive())
            self.assertEqual(g_result, [('ok', {'path': relay.SESSION_SOCKET % sess_g})])
            self.assertEqual(fence_result, [('ok', {'path': 'controller'})])
            self.assertEqual(fenced_paths, [relay.SESSION_SOCKET % sess_g, 'controller'])
            self.assertEqual(fence_router._fencing, 0)
            self.assertEqual(fence_router._starting, {})
            self.assertEqual(fence_router._session_locks, {})

            # The session process owns a profile of its own and takes the standalone commands.
            # It gives the address of its one page as Chrome's browser process reports it.
            # The plugin also checks the relay commands of its image here (docs/editions.md).
            key, seen = str(uuid4()), []
            page = {'url': 'https://member.test/sign-in', 'href': 'https://member.test/sign-in'}

            class SessionBrowser(FakeBrowser):
                def command(self, request):
                    seen.append(request['action'])
                    return {} if request['action'] == 'close' else super().command(request)
            browser = SessionBrowser({
                'Target.getTargets': lambda params: {'targetInfos': [
                    {'targetId': 'other', 'type': 'page', 'url': 'https://other.test/'},
                    {'targetId': 'own', 'type': 'page', 'url': page['url']}]},
                'Runtime.evaluate': lambda params: {'result': {'objectId': 'document-1'}}
                if params['expression'] == 'document' else {'result': {'value': page['href']}},
                'Runtime.callFunctionOn': {'result': {'value': {'filled': 1}}}})
            browser.own_target = 'own'
            # A daemon thread: a failed check below must not hold the test run for the idle time.
            served = threading.Thread(target=relay.serve_session, args=(key,), kwargs={'browser': browser},
                                      daemon=True)
            with mock.patch.object(relay.os, 'sync'), mock.patch('builtins.print'):
                served.start()
                deadline = time.monotonic() + 5
                while not os.path.exists(relay.SESSION_SOCKET % key) and time.monotonic() < deadline:
                    time.sleep(.01)

                def send(action, **fields):
                    return relay.proxy_command({'schema': 1, 'action': action, 'window': first, 'generation': 3,
                                                'request': second, **fields}, relay.SESSION_SOCKET % key)
                inspected = send('inspect-selected')
                self.assertEqual(inspected, {'target': 'own', 'url': page['url'], 'selected': True})
                self.assertEqual(relay.PROFILE, os.path.join(relay.SESSION_ROOT, key))
                self.assertTrue(os.path.isdir(relay.PROFILE))
                support = commercial_support()
                extended = [] if support is None else support.relay_checks.session(self, relay, send, browser, page)
                browser.own_target = None
                with self.assertRaises(relay.ControllerRejected) as denied:
                    send('inspect-selected')
                self.assertEqual(denied.exception.reason, 'selected-unavailable')
                self.assertEqual(relay.proxy_command(dict(relay.FENCE_REQUEST), relay.SESSION_SOCKET % key),
                                 {'flushed': True})
                served.join(5)
            self.assertFalse(served.is_alive())
            self.assertFalse(os.path.exists(relay.SESSION_SOCKET % key))
            self.assertEqual(seen, ['inspect-selected', *extended, 'inspect-selected', 'close', 'close'])

        # Stale lock cleanup ignores a live Chrome on another profile and protects its own.
        import shutil
        with TemporaryDirectory() as root:
            proc = Path(root) / 'proc'
            proc.mkdir()
            visible_profile = Path(root) / 'profile'
            hidden_profile = visible_profile / 'agent-sessions' / 'session-a'
            hidden_profile.mkdir(parents=True)
            for name in relay.SINGLETON_FILES:
                (hidden_profile / name).write_text('stale')

            def add_proc(pid, *args):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / 'cmdline').write_bytes(b'\0'.join(os.fsencode(arg) for arg in args) + b'\0')

            add_proc(101, relay.CHROME, f'--user-data-dir={visible_profile}', '--ozone-platform=x11')
            real_open = open
            real_listdir = os.listdir

            def fake_open(path, *args, **kwargs):
                if isinstance(path, str) and path.startswith('/proc/'):
                    return real_open(str(proc) + path[len('/proc'):], *args, **kwargs)
                return real_open(path, *args, **kwargs)

            with mock.patch.object(relay, 'PROFILE', str(hidden_profile)), \
                    mock.patch.object(relay.os, 'listdir', side_effect=lambda p: real_listdir(proc) if p == '/proc' else real_listdir(p)), \
                    mock.patch('builtins.open', side_effect=fake_open):
                self.assertTrue(relay.chrome_running())
                self.assertTrue(relay.chrome_running(str(visible_profile)))
                self.assertFalse(relay.chrome_running(str(hidden_profile)))
                relay.clear_stale_profile_lock()
                for name in relay.SINGLETON_FILES:
                    self.assertFalse(os.path.lexists(hidden_profile / name))

                for pid, flag_args, expected in (
                    (102, [f'--user-data-dir={hidden_profile}'], True),
                    (103, ['--user-data-dir', str(hidden_profile)], True),
                    (104, ['--user-data-dir', '', str(hidden_profile)], False),
                    (105, [f'--user-data-dir={hidden_profile}', f'--user-data-dir={visible_profile}'], False),
                    (106, [f'--user-data-dir={visible_profile}', f'--user-data-dir={hidden_profile}'], True),
                    (107, [f'--user-data-dir={visible_profile}', '--', f'--user-data-dir={hidden_profile}'], False),
                ):
                    with self.subTest(flag_args=flag_args):
                        for entry in list(proc.iterdir()):
                            if entry.name != '101':
                                shutil.rmtree(entry)
                        for name in relay.SINGLETON_FILES:
                            (hidden_profile / name).write_text('held')
                        add_proc(pid, relay.CHROME, *flag_args, '--headless=new')
                        self.assertEqual(relay.chrome_running(str(hidden_profile)), expected)
                        if expected:
                            with self.assertRaisesRegex(RuntimeError, 'Browser profile is held by a live process.'):
                                relay.clear_stale_profile_lock()
                            for name in relay.SINGLETON_FILES:
                                self.assertTrue(os.path.lexists(hidden_profile / name))
                        else:
                            relay.clear_stale_profile_lock()
                            for name in relay.SINGLETON_FILES:
                                self.assertFalse(os.path.lexists(hidden_profile / name))


class SharedVisibleBrowserTests(TestCase):
    def request(self, action, **fields):
        return {'schema': 1, 'action': action, 'window': str(uuid4()),
                'generation': 3, 'request': str(uuid4()), **fields}

    def test_shared_hinted_edit_uses_the_same_closed_kind_as_standalone(self):
        def evaluate(params):
            if params['expression'] == 'document.visibilityState':
                return {'result': {'value': 'visible'}}
            if params['expression'] == 'String(location.href)':
                return {'result': {'value': 'https://member.test/'}}
            return {'result': {'objectId': 'document'}}
        def outline(params):
            mode = params['arguments'][0]['value']
            return {'result': {'value': {'focused': True, 'kind': 'date'} if mode == 'focus'
                              else {'value': '2026-10-23', 'kind': 'date'}}}
        browser = FakeBrowser({'Target.attachToTarget': {'sessionId': 'selected'},
                               'Runtime.evaluate': evaluate, 'Runtime.callFunctionOn': outline,
                               'Page.enable': {}, 'Target.detachFromTarget': {}})
        browser.selected_visible = mock.Mock(return_value={
            'target': 'selected', 'url': 'https://member.test/', 'selected': True})
        browser.selection_verified = True
        request = self.request('type-ref', target='selected',
            url_digest=hashlib.sha256(b'https://member.test/').hexdigest(),
            ref='e1', role='textbox', name='Value', text='2026-10-23', input_kind='date')
        self.assertEqual(browser.shared_command(request), {'value': '2026-10-23', 'kind': 'date'})
        focus = next(params for name, params, _ in browser.calls if name == 'Runtime.callFunctionOn')
        self.assertEqual(focus['arguments'][-1], {'value': 'date'})
        browser.selected_visible.reset_mock()
        for hint in ('text', [], False, None, ''):
            with self.subTest(hint=hint), self.assertRaisesRegex(ValueError, 'input kind'):
                browser.shared_command({**request, 'input_kind': hint})
        browser.selected_visible.assert_not_called()


    def test_many_page_targets_still_refuse_selection(self):
        browser = FakeBrowser({'Target.getTargets': {'targetInfos': [
            {'type': 'page', 'targetId': f'page-{n}'} for n in range(65)]}})
        with self.assertRaisesRegex(ValueError, 'Browser targets unavailable'):
            browser.shared_command(self.request('inspect-selected'))
        self.assertNotIn('Target.attachToTarget', [method for method, _, _ in browser.calls])


    def unresponsive_browser(self, *, pages=1):
        infos = [{'type': 'page', 'targetId': f'tab{n}', 'url': 'https://en.wikipedia.org/wiki/Python'}
                 for n in range(pages)]

        def evaluate(params):
            raise TimeoutError('Browser command timed out')
        browser = FakeBrowser({
            'Target.getTargets': {'targetInfos': infos},
            'Target.attachToTarget': lambda params: {'sessionId': params['targetId']},
            'Runtime.evaluate': evaluate,
            'Target.detachFromTarget': {},
            'Target.createTarget': {'targetId': 'fresh'},
            'Target.activateTarget': {},
            'Target.closeTarget': {'success': True},
        })
        browser.selection_verified = True
        return browser


    def test_attachment_timeout_fails_closed_for_read_and_replaces_only_sole_page(self):
        browser = self.unresponsive_browser()
        bounds = []
        def stalled_attach(params):
            bounds.append(browser.command_deadline - relay.time.monotonic())
            raise TimeoutError('Browser command timed out')
        browser.answers['Target.attachToTarget'] = stalled_attach
        url = 'https://en.wikipedia.org/wiki/Python'
        digest = hashlib.sha256(url.encode()).hexdigest()
        self.assertEqual(browser.shared_command(self.request('inspect-selected')),
                         {'target': 'tab0', 'url': url, 'selected': True})
        with self.assertRaisesRegex(ValueError, 'unresponsive'):
            browser.shared_command(self.request('read', target='tab0', url_digest=digest))
        self.assertFalse(any(method == 'Runtime.evaluate' for method, _, _ in browser.calls))
        self.assertEqual(browser.shared_command(self.request(
            'navigate', target='tab0', url_digest=digest, url='https://example.com/')), {})
        self.assertEqual([method for method, _, _ in browser.calls][-3:],
                         ['Target.createTarget', 'Target.activateTarget', 'Target.closeTarget'])
        browser.answers['Target.getTargets'] = {'targetInfos': [
            {'type': 'page', 'targetId': 'one', 'url': url},
            {'type': 'page', 'targetId': 'two', 'url': url}]}
        browser.calls.clear()
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            browser.shared_command(self.request('inspect-selected'))
        self.assertNotIn('Target.createTarget', [method for method, _, _ in browser.calls])
        self.assertTrue(bounds)
        self.assertTrue(all(0 < bound <= relay.PROBE_SECONDS for bound in bounds))
        # Just after Chrome started, a CDP error while choosing the page is retried once.
        browser = self.unresponsive_browser()
        failed = []

        def first_attach_fails(params):
            if not failed:
                failed.append(params['targetId'])
                raise RuntimeError('Browser command failed')
            return {'sessionId': params['targetId']}
        browser.answers['Target.attachToTarget'] = first_attach_fails
        browser.started_at = relay.time.monotonic()
        self.assertEqual(browser.shared_command(self.request('inspect-selected')),
                         {'target': 'tab0', 'url': url, 'selected': True})
        self.assertEqual(failed, ['tab0'])
        # Later than that, the same error fails the command as before.
        failed.clear()
        browser.started_at = relay.time.monotonic() - relay.START_SETTLE_SECONDS - 1
        with self.assertRaisesRegex(RuntimeError, 'Browser command failed'):
            browser.shared_command(self.request('inspect-selected'))

    def background_browser(self, *, stall='attach', windows=None, visible=('front',)):
        """A visible front tab and a background tab whose probe times out.

        Chrome freezes or throttles background tabs; after 27103832 one such
        tab refused every read, find, click and type (iteration 458).
        """
        url = 'https://en.wikipedia.org/wiki/Python'
        windows = {'front': 7, 'back': 7} if windows is None else windows

        def attach(params):
            if stall == 'attach' and params['targetId'] == 'back':
                raise TimeoutError('Browser command timed out')
            return {'sessionId': params['targetId']}

        def evaluate(params):
            if browser.session == 'back' and stall == 'renderer':
                raise TimeoutError('Browser command timed out')
            expression = params['expression']
            if expression == 'document.visibilityState':
                return {'result': {'value': 'visible' if browser.session in visible else 'hidden'}}
            return {'result': {'value': {
                'String(location.href)': url,
                'document.body.innerText.slice(0,8192)': 'Python is a programming language.',
                'String(document.title)': 'Python - Wikipedia',
                relay.LINKS_EXPRESSION: '[]',
            }[expression]}}

        def window(params):
            answer = windows[params['targetId']]
            if isinstance(answer, Exception):
                raise answer
            return {'windowId': answer, 'bounds': {}}
        browser = FakeBrowser({
            'Target.getTargets': {'targetInfos': [
                {'type': 'page', 'targetId': 'front', 'url': url},
                {'type': 'page', 'targetId': 'back', 'url': 'https://en.wikipedia.org/wiki/Main_Page'}]},
            'Target.attachToTarget': attach,
            'Runtime.evaluate': evaluate,
            'Browser.getWindowForTarget': window,
            'Target.detachFromTarget': {},
            'Target.createTarget': {'targetId': 'fresh'},
            'Target.activateTarget': {},
            'Target.closeTarget': {'success': True},
        })
        browser.selection_verified = True
        return browser, hashlib.sha256(url.encode()).hexdigest()


    def test_an_unresponsive_tab_in_another_window_refuses_the_visible_tab(self):
        browser, digest = self.background_browser(windows={'front': 7, 'back': 8})
        with mock.patch('builtins.print') as printed:
            with self.assertRaisesRegex(ValueError, 'Selected page unavailable') as raised:
                browser.shared_command(self.request('read', target='front', url_digest=digest))
        self.assertEqual(relay.rejection_reason(raised.exception), 'selected-unavailable')
        # The place names only the class, errno and relay functions, never the message.
        # assertRaises drops the traceback, so the same command runs once more to keep it.
        browser, digest = self.background_browser(windows={'front': 7, 'back': 8})
        try:
            with mock.patch('builtins.print'):
                browser.shared_command(self.request('read', target='front', url_digest=digest))
        except ValueError as exc:
            place = relay.rejection_place(exc)
        self.assertRegex(place, r'^ValueError - (\w+:\d+,){0,3}\w+:\d+$')
        self.assertNotIn('Selected', place)
        self.assertEqual(relay.rejection_place(BrokenPipeError(32, 'secret page text')), 'BrokenPipeError EPIPE -')
        self.assertIn(mock.call('BROWSER_SELECT other-window', flush=True), printed.call_args_list)
        self.assertNotIn('Page.captureScreenshot', [method for method, _, _ in browser.calls])

    def test_a_window_lookup_failure_refuses_the_visible_tab(self):
        for failure in (TimeoutError('Browser command timed out'),
                        RuntimeError('Browser command failed')):
            browser, digest = self.background_browser(windows={'front': 7, 'back': failure})
            with mock.patch('builtins.print') as printed:
                with self.assertRaisesRegex(ValueError, 'Selected page unavailable'):
                    browser.shared_command(self.request('read', target='front', url_digest=digest))
            self.assertIn(mock.call('BROWSER_SELECT window-unknown', flush=True),
                          printed.call_args_list)
        browser, digest = self.background_browser(windows={'front': 7, 'back': None})
        with self.assertRaisesRegex(ValueError, 'Selected page unavailable'):
            browser.shared_command(self.request('inspect-selected'))

    def test_two_visible_tabs_are_refused(self):
        browser, digest = self.background_browser(stall=None, visible=('front', 'back'))
        with self.assertRaisesRegex(ValueError, 'Selected page unavailable'):
            browser.shared_command(self.request('read', target='front', url_digest=digest))
        self.assertNotIn('Browser.getWindowForTarget', [method for method, _, _ in browser.calls])



# The relay's guest tab bookkeeping file, named here so a relay without it fails behaviourally.
TAB_STATE = 'relay-tab-state.json'


class PipeChrome:
    """A fake Chrome behind the relay's own pipe, on a virtual clock.

    Requests are answered by message id after a per-page latency; `None`
    means the page never answers. The relay's real send, receive and
    deadline code runs against it, so replies interleave as on the pipe.
    """

    WRITE, READ = 1011, 1012

    def __init__(self, pages):
        self.now = 100.0
        self.pages = {page['id']: {'attach': .01, 'evaluate': .01, 'visible': False,
                                   'window': 7, **page} for page in pages}
        self.order = [page['id'] for page in pages]
        self.queue = []
        self.inbox = b''
        self.sessions = {}
        self.attached, self.detached, self.closed, self.activated = set(), [], [], []
        self.never = set()
        self.latency = {}
        self.created = 0
        self.thaw_on_activate = True
        self.on_create = None
        self.methods = []

    def infos(self):
        return [{'type': 'page', 'targetId': target, 'url': self.pages[target]['url']}
                for target in self.order]

    def reply(self, delay, ident, result=None, effect=None):
        if delay is not None:
            self.queue.append((self.now + delay, ident, result, effect))
            self.queue.sort(key=lambda item: item[0])

    def handle(self, message):
        method, params, ident = message['method'], message['params'], message['id']
        self.methods.append(method)
        page = self.pages.get(self.sessions.get(message.get('sessionId')))
        delay = None if method in self.never else self.latency.get(method, .01)
        if method == 'Target.getTargets':
            self.reply(delay, ident, lambda: {'targetInfos': self.infos()})
        elif method == 'Target.attachToTarget':
            target = params['targetId']
            session = 'session-%s-%d' % (target, ident)

            def attach():
                self.sessions[session] = target
                self.attached.add(session)
                return {'sessionId': session}
            self.reply(self.pages[target]['attach'] if target in self.pages else .01, ident, attach)
        elif method == 'Target.detachFromTarget':
            def detach():
                self.attached.discard(params['sessionId'])
                self.detached.append(params['sessionId'])
                return {}
            self.reply(.01, ident, detach)
        elif method == 'Runtime.evaluate':
            expression = params['expression']
            values = {
                'document.visibilityState': 'visible' if page['visible'] else 'hidden',
                'String(location.href)': page['url'],
                'document.readyState': 'complete',
                "String(document.readyState) + ' ' + String(location.href)": 'complete ' + page['url'],
                'document.body.innerText.slice(0,8192)': 'text of ' + page['id'],
                'String(document.title)': 'title of ' + page['id'],
                relay.LINKS_EXPRESSION: '[]',
            }
            self.reply(page['evaluate'], ident, {'result': {'value': values[expression]}})
        elif method == 'Browser.getWindowForTarget':
            self.reply(delay, ident, {'windowId': self.pages[params['targetId']]['window']})
        elif method == 'Page.navigate':
            page['evaluate'] = None  # The stalled navigation freezes the renderer.
        elif method == 'Target.createTarget':
            if self.on_create:
                self.on_create()

            def create():
                self.created += 1
                target = 'relay-new-%d' % self.created
                self.pages[target] = {'id': target, 'url': params['url'], 'attach': .01,
                                      'evaluate': None, 'visible': False, 'window': 7}
                self.order.append(target)
                return {'targetId': target}
            self.reply(delay, ident, create)
        elif method == 'Target.activateTarget':
            def activate():
                target = params['targetId']
                for other in self.pages.values():
                    if other['window'] == self.pages[target]['window']:
                        other['visible'] = False
                self.pages[target]['visible'] = True
                if self.thaw_on_activate:
                    self.pages[target]['evaluate'] = .01
                self.activated.append(target)
                return {}
            self.reply(delay, ident, activate)
        elif method == 'Target.closeTarget':
            def close():
                self.closed.append(params['targetId'])
                self.pages.pop(params['targetId'], None)
                self.order.remove(params['targetId'])
                return {'success': True}
            self.reply(delay, ident, close)
        else:
            self.reply(delay, ident, {})

    def write(self, real, fd, data):
        if fd != self.WRITE:
            return real(fd, data)
        self.inbox += bytes(data)
        while b'\0' in self.inbox:
            raw, self.inbox = self.inbox.split(b'\0', 1)
            self.handle(json.loads(raw))
        return len(data)

    def read(self, real, fd, size):
        if fd != self.READ:
            return real(fd, size)
        out = b''
        while self.queue and self.queue[0][0] <= self.now:
            _, ident, result, _ = self.queue.pop(0)
            value = result() if callable(result) else result
            out += json.dumps({'id': ident, 'result': value}).encode() + b'\0'
        return out

    def select(self, real, readers, writers, errors, timeout=None):
        if self.WRITE in writers:
            return [], writers, []
        if self.READ not in readers:
            return real(readers, writers, errors, timeout)
        if self.queue and self.queue[0][0] <= self.now + timeout:
            self.now = max(self.now, self.queue[0][0])
            return readers, [], []
        self.now += timeout
        return [], [], []

    def sleep(self, seconds):
        self.now += seconds


class ParallelProbeFixture:
    """The relay's own pipe code against a fake Chrome on a virtual clock.

    Iteration 459 left seven or eight tabs; serial three-second probes spent
    the whole twelve-second command, and a replacement cut off after
    Target.createTarget left no visible tab (2026-10-01).
    """

    WIKI = 'https://en.wikipedia.org/wiki/Python'

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.profile = Path(directory.name)
        self.printed = []
        patches = [mock.patch.object(relay, 'PROFILE', directory.name),
                   mock.patch('builtins.print', side_effect=lambda *a, **k: self.printed.append(a[0]))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_relay(self, chrome):
        real_write, real_read, real_select = os.write, os.read, relay.select.select
        return [mock.patch.object(relay.time, 'monotonic', side_effect=lambda: chrome.now),
                mock.patch.object(relay.time, 'sleep', side_effect=chrome.sleep),
                mock.patch.object(relay.os, 'write', side_effect=lambda fd, data: chrome.write(real_write, fd, data)),
                mock.patch.object(relay.os, 'read', side_effect=lambda fd, size: chrome.read(real_read, fd, size)),
                mock.patch.object(relay.select, 'select',
                                  side_effect=lambda r, w, x, t=None: chrome.select(real_select, r, w, x, t))]

    def browser(self):
        browser = relay.Browser(visible=True)
        browser.process = mock.Mock(poll=mock.Mock(return_value=None))
        browser.write_in, browser.read_out = PipeChrome.WRITE, PipeChrome.READ
        browser.selection_verified = True
        return browser

    def request(self, action, **fields):
        return {'schema': 1, 'action': action, 'window': str(uuid4()),
                'generation': 3, 'request': str(uuid4()), **fields}

    def command(self, chrome, browser, request):
        patches = self.run_relay(chrome)
        for patch in patches:
            patch.start()
        try:
            return browser.shared_command(request)
        finally:
            for patch in reversed(patches):
                patch.stop()

    def stalled_navigation(self):
        """A member tab, a frozen member tab, and the visible tab to navigate."""
        return PipeChrome([{'id': 'member', 'url': 'https://member.test/'},
                           {'id': 'frozen', 'url': 'https://frozen.test/', 'evaluate': None},
                           {'id': 'old', 'url': self.WIKI, 'visible': True}])

    def navigate(self, chrome, browser):
        digest = hashlib.sha256(self.WIKI.encode()).hexdigest()
        return self.command(chrome, browser, self.request(
            'navigate', target='old', url_digest=digest, url='https://en.wikipedia.org/wiki/Rust'))

    def pending_replacement(self, old='old'):
        """Eight pages, none answering visible, and a record naming one of them."""
        chrome = PipeChrome([{'id': f'member{n}', 'url': f'https://member.test/{n}',
                              **({'evaluate': None} if n % 2 else {})} for n in range(7)]
                            + [{'id': 'old', 'url': self.WIKI, 'evaluate': None}])
        path = self.profile / TAB_STATE
        path.write_text(json.dumps({'schema': 1, 'created': [], 'replacement': {
            'old': old, 'new': None, 'url': 'https://en.wikipedia.org/wiki/Rust', 'started': 1790000000}}))
        path.chmod(0o600)
        return chrome, hashlib.sha256(self.WIKI.encode()).hexdigest()


    # Failed browser test runs left relay tabs open, and Chrome restored them:
    # the synthetic account's browser grew from six tabs on iteration 459 to
    # eight on 460 and nine on 462 (2026-10-01).
    RUST = 'https://en.wikipedia.org/wiki/Rust'

    def digest(self, url):
        return hashlib.sha256(url.encode()).hexdigest()

    def late_create(self):
        """A stalled navigation whose Target.createTarget answers after the limit."""
        chrome = self.stalled_navigation()
        chrome.latency['Target.createTarget'] = 30
        browser = self.browser()
        with self.assertRaises(TimeoutError):
            self.navigate(chrome, browser)
        self.assertEqual(chrome.closed, [])
        chrome.now += 30  # Chrome makes the tab and answers late.
        return chrome, browser

    def relay_tabs(self, chrome, created):
        path = self.profile / TAB_STATE
        path.write_text(json.dumps({'schema': 1, 'replacement': None, 'created': [
            {'target': target, 'url_digest': self.digest(url)} for target, url in created]}))
        path.chmod(0o600)

    def leftovers(self):
        """A visible member page, a member blank tab, and four relay tabs."""
        chrome = PipeChrome([
            {'id': 'member', 'url': 'https://member.test/', 'visible': True},
            {'id': 'member-blank', 'url': 'about:blank'},
            {'id': 'relay-blank', 'url': 'about:blank'},
            {'id': 'relay-wiki', 'url': self.RUST},
            {'id': 'relay-moved', 'url': 'https://moved.test/'},
            {'id': 'relay-frozen', 'url': self.WIKI, 'evaluate': None}])
        self.relay_tabs(chrome, [('relay-blank', 'about:blank'), ('relay-wiki', self.RUST),
                                 ('relay-moved', self.WIKI), ('relay-frozen', self.WIKI)])
        return chrome

    def fence(self, chrome, browser):
        patches = self.run_relay(chrome)
        steps = []
        browser.command = lambda value: steps.append(value)
        patches.append(mock.patch.object(relay.os, 'sync', side_effect=lambda: steps.append('sync')))
        for patch in patches:
            patch.start()
        try:
            started = chrome.now
            self.assertEqual(browser.shutdown_for_fence(), {'flushed': True})
            return chrome.now - started, steps
        finally:
            for patch in reversed(patches):
                patch.stop()


class ParallelProbeTests(ParallelProbeFixture, TestCase):


    def test_a_pending_record_still_refuses_read_find_click_and_type(self):
        chrome, digest = self.pending_replacement()
        browser = self.browser()
        for action, fields in (('read', {}), ('find', {'text': 'x'}), ('click', {'x': 1, 'y': 1}),
                               ('type', {'text': 'x'})):
            with self.subTest(action=action):
                with self.assertRaisesRegex(ValueError, 'Selected page unavailable') as raised:
                    self.command(chrome, browser, self.request(action, target='old', url_digest=digest, **fields))
                self.assertEqual(relay.rejection_reason(raised.exception), 'selected-unavailable')
        self.assertEqual(chrome.closed, [])
        self.assertNotIn('Input.insertText', chrome.methods)
        self.assertEqual(json.loads((self.profile / TAB_STATE).read_text())['replacement']['old'], 'old')

    def test_a_record_naming_a_tab_the_browser_no_longer_lists_is_refused(self):
        chrome, digest = self.pending_replacement(old='gone')
        browser = self.browser()
        with self.assertRaisesRegex(ValueError, 'Selected page unavailable'):
            self.command(chrome, browser, self.request(
                'navigate', target='gone', url_digest=digest, url='https://en.wikipedia.org/wiki/Rust'))
        self.assertEqual(chrome.closed, [])
        self.assertNotIn('Target.createTarget', chrome.methods)
        self.assertFalse((self.profile / TAB_STATE).exists())

    def test_only_tabs_the_relay_created_and_left_unchanged_are_closed(self):
        rust = 'https://en.wikipedia.org/wiki/Rust'
        chrome = PipeChrome([
            {'id': 'member', 'url': 'https://member.test/'},
            {'id': 'member-blank', 'url': 'about:blank', 'evaluate': None},
            {'id': 'member-same-url', 'url': rust},
            {'id': 'relay-blank', 'url': 'about:blank'},
            {'id': 'relay-moved', 'url': 'https://moved.test/'},
            {'id': 'old', 'url': self.WIKI, 'visible': True}])
        state = {'schema': 1, 'replacement': None, 'created': [
            {'target': 'relay-blank', 'url_digest': hashlib.sha256(b'about:blank').hexdigest()},
            {'target': 'relay-moved', 'url_digest': hashlib.sha256(rust.encode()).hexdigest()}]}
        path = self.profile / TAB_STATE
        path.write_text(json.dumps(state))
        path.chmod(0o600)
        browser = self.browser()
        self.assertEqual(self.navigate(chrome, browser), {})
        self.assertEqual(sorted(chrome.closed), ['old', 'relay-blank'])
        for member in ('member', 'member-blank', 'member-same-url', 'relay-moved'):
            self.assertIn(member, chrome.pages)
        # The navigated relay tab is handed over, and so is the completed
        # replacement's new tab: neither is the relay's to close any more.
        self.assertEqual(browser.tabs()['created'], [])
        self.assertIsNone(browser.tabs()['replacement'])


    def test_a_late_create_reply_after_the_member_moved_on_is_closed(self):
        chrome, browser = self.late_create()
        # The member chose another tab, which supersedes the replacement.
        chrome.pages['old']['visible'] = False
        chrome.pages['member']['visible'] = True
        self.assertEqual(self.command(chrome, browser, self.request('inspect-selected'))['target'], 'member')
        self.assertEqual(chrome.closed, ['relay-new-1'])
        self.assertEqual(chrome.order, ['member', 'frozen', 'old'])
        self.assertIn('BROWSER_LATE create adopted', self.printed)
        self.assertIn('BROWSER_RECOVERED superseded', self.printed)
        self.assertIn('BROWSER_CLOSED relay tab', self.printed)
        self.assertEqual(browser.tabs()['created'], [])

    def test_a_late_create_reply_with_no_replacement_is_tracked_and_closed(self):
        chrome = PipeChrome([{'id': 'member', 'url': 'https://member.test/', 'visible': True},
                             {'id': 'other', 'url': 'https://other.test/'}])
        chrome.latency['Target.createTarget'] = 30
        browser = self.browser()
        patches = self.run_relay(chrome)
        for patch in patches:
            patch.start()
        try:
            with self.assertRaises(TimeoutError):
                browser.open_window()
        finally:
            for patch in reversed(patches):
                patch.stop()
        chrome.now += 30
        self.assertEqual(self.command(chrome, browser, self.request('inspect-selected'))['target'], 'member')
        self.assertIn('BROWSER_LATE create tracked', self.printed)
        self.assertEqual(chrome.closed, ['relay-new-1'])
        self.assertEqual(chrome.order, ['member', 'other'])


    def test_the_last_page_is_never_closed(self):
        chrome = PipeChrome([{'id': 'relay-only', 'url': 'about:blank'}])
        self.relay_tabs(chrome, [('relay-only', 'about:blank')])
        with self.assertRaisesRegex(ValueError, 'Selected page unavailable'):
            self.command(chrome, self.browser(), self.request('inspect-selected'))
        self.assertEqual(chrome.closed, [])


class RelayMarkerTests(TestCase):
    def test_each_command_is_marked_with_a_closed_action_and_seconds_only(self):
        """Iteration 594: a relay that printed ready refused every later handshake."""
        import io
        from guest.browser.relay import marked_command

        class Browser:
            def command(self, request):
                if request.get('action') == 'click':
                    raise TimeoutError('Browser command timed out')
                return {'title': 'secret page'}
        ticks = iter([10.0, 13.6, 20.0, 21.0, 30.0, 30.2])
        out = io.StringIO()
        self.assertEqual(marked_command(Browser(), {'action': 'navigate', 'url': 'https://private.example/x'},
                                        clock=lambda: next(ticks), out=out), {'title': 'secret page'})
        with self.assertRaises(TimeoutError):
            marked_command(Browser(), {'action': 'click', 'x': 1, 'y': 2}, clock=lambda: next(ticks), out=out)
        marked_command(Browser(), {'action': 'open-window'}, clock=lambda: next(ticks), out=out)
        self.assertEqual(out.getvalue().splitlines(), [
            'BROWSER_RELAY_COMMAND navigate start', 'BROWSER_RELAY_COMMAND navigate done 3s',
            'BROWSER_RELAY_COMMAND click start', 'BROWSER_RELAY_COMMAND click failed 1s',
            'BROWSER_RELAY_COMMAND other start', 'BROWSER_RELAY_COMMAND other done 0s'])
        self.assertNotIn('private.example', out.getvalue())
        self.assertNotIn('secret', out.getvalue())


class ConsoleV2Tests(TestCase):
    """An internal change relay actions: closed keys, paged reads and scrolling."""

    def page(self, values, **answers):
        def evaluate(params):
            value = values[params['expression']]
            if isinstance(value, Exception):
                raise value
            return {'result': {'value': value() if callable(value) else value}}
        return FakeBrowser({'Runtime.evaluate': evaluate, 'Input.dispatchKeyEvent': {}, **answers})

    def test_each_key_is_one_closed_event_sequence_with_char_only_for_enter_and_space(self):
        expected = {'Enter': ('Enter', 'Enter', 13, '\r', 0), 'Tab': ('Tab', 'Tab', 9, None, 0),
                    'Shift+Tab': ('Tab', 'Tab', 9, None, 8), 'Space': (' ', 'Space', 32, ' ', 0),
                    'Escape': ('Escape', 'Escape', 27, None, 0), 'Delete': ('Delete', 'Delete', 46, None, 0),
                    'PageDown': ('PageDown', 'PageDown', 34, None, 0)}
        self.assertEqual(len(relay.KEYS), 15)
        # The fake page never navigates, so each press would wait the whole settle time for one.
        self.enterContext(mock.patch.object(relay, 'PRESS_SETTLE_SECONDS', 0.05))
        for name, (key, code, key_code, text, modifiers) in expected.items():
            with self.subTest(key=name):
                browser = self.page({'String(location.href)': 'https://allowed.test/form'})
                self.assertEqual(browser.command({'action': 'press', 'key': name}),
                                 {'url': 'https://allowed.test/form'})
                events = [params for method, params, session in browser.calls
                          if method == 'Input.dispatchKeyEvent']
                self.assertTrue(all(session for method, _, session in browser.calls))
                kinds = ['rawKeyDown', 'char', 'keyUp'] if text else ['rawKeyDown', 'keyUp']
                self.assertEqual([event['type'] for event in events], kinds)
                for event in events:
                    self.assertEqual((event['key'], event['code'], event['windowsVirtualKeyCode'],
                                      event['modifiers']), (key, code, key_code, modifiers))
                if text:
                    self.assertEqual(events[1]['text'], text)
                self.assertTrue(all('text' not in event for event in events if event['type'] != 'char'))
        # A key that starts a download reports it in a closed shape, with a plain file name.
        browser = self.page({'String(location.href)': 'https://allowed.test/files'})

        def key(params):
            if params['type'] == 'keyUp':
                browser.page_event({'method': 'Browser.downloadWillBegin',
                                    'params': {'guid': 'g1', 'suggestedFilename': '../report\n.pdf'}})
                browser.page_event({'method': 'Browser.downloadProgress',
                                    'params': {'guid': 'g1', 'receivedBytes': 616, 'state': 'completed'}})
            return {}
        browser.answers['Input.dispatchKeyEvent'] = key
        self.assertEqual(browser.command({'action': 'press', 'key': 'Enter'}),
                         {'url': 'https://allowed.test/files',
                          'download': {'name': '..report.pdf', 'bytes': 616, 'state': 'completed'}})
        self.assertEqual(browser.command({'action': 'press', 'key': 'Enter'}), {'url': 'https://allowed.test/files'})
        # The completed event's saved name in Downloads replaces the suggested name.
        # A path outside Downloads, or one that is not a plain name, keeps the suggested name.
        for guid, path, name in (('g4', relay.DOWNLOADS + '/Images (19).txt', 'Images (19).txt'),
                                 ('g5', '/tmp/Images (20).txt', 'Images.txt'),
                                 ('g6', relay.DOWNLOADS + '/..', 'Images.txt')):
            def saved(params, guid=guid, path=path):
                if params['type'] == 'keyUp':
                    browser.page_event({'method': 'Browser.downloadWillBegin',
                                        'params': {'guid': guid, 'suggestedFilename': 'Images.txt'}})
                    browser.page_event({'method': 'Browser.downloadProgress',
                                        'params': {'guid': guid, 'receivedBytes': 1145, 'state': 'completed',
                                                   'filePath': path}})
                return {}
            browser.answers['Input.dispatchKeyEvent'] = saved
            self.assertEqual(browser.command({'action': 'press', 'key': 'Enter'})['download'],
                             {'name': name, 'bytes': 1145, 'state': 'completed'})
        # A download that has not finished is reported as it is, at once.
        def unfinished(params):
            if params['type'] == 'keyUp':
                browser.page_event({'method': 'Browser.downloadWillBegin',
                                    'params': {'guid': 'g2', 'suggestedFilename': 'held.bin'}})
            return {}
        browser.answers['Input.dispatchKeyEvent'] = unfinished
        began = relay.time.monotonic()
        self.assertEqual(browser.command({'action': 'press', 'key': 'Enter'}),
                         {'url': 'https://allowed.test/files',
                          'download': {'name': 'held.bin', 'bytes': 0, 'state': 'in_progress'}})
        self.assertLess(relay.time.monotonic() - began, 2)
        # A download whose every byte arrived but that Chrome did not finish is held by Chrome's
        # download check: the relay cancels it and reports it as held (owner's choice).
        def flagged(params):
            if params['type'] == 'keyUp':
                browser.page_event({'method': 'Browser.downloadWillBegin',
                                    'params': {'guid': 'g3', 'suggestedFilename': 'badrep.exe'}})
                browser.page_event({'method': 'Browser.downloadProgress',
                                    'params': {'guid': 'g3', 'receivedBytes': 267, 'totalBytes': 267,
                                               'state': 'inProgress'}})
            return {}
        browser.answers['Input.dispatchKeyEvent'] = flagged
        browser.answers['Browser.cancelDownload'] = {}
        self.assertEqual(browser.command({'action': 'press', 'key': 'Enter'})['download'],
                         {'name': 'badrep.exe', 'bytes': 267, 'state': 'held'})
        self.assertIn(('Browser.cancelDownload', {'guid': 'g3'}, False), browser.calls)
        # Scroll down with screens collects the text of each new screen and stops at the end of a page
        # that did not grow; the waits between screens are patched out.
        screens = iter([{'position': 0.3, 'text': 'Post 1'}, {'position': 0.6, 'text': 'Post 2'},
                        {'position': 1.0, 'text': 'Post 3'}, {'position': 1.0, 'text': 'Post 3'},
                        {'position': 1.0, 'text': 'never read'}])
        fake = SimpleNamespace(scroll=lambda direction: next(screens), command_deadline=None,
                               wait_for_growth=lambda deadline: None)
        with mock.patch.object(relay.time, 'sleep'):
            self.assertEqual(relay.Browser.scroll_screens(fake, 8),
                             {'position': 1.0, 'text': 'Post 1\nPost 2\nPost 3', 'screens': 4})
        # Scroll end jumps to the bottom until the page stops growing, or at the load limit, and counts the
        # read parts of the whole page; it returns no text.
        for heights, limit, expected in (([1000, 1500, 1500, 2000, 2000, 2000], 40, (3, True)),
                                         ([1000, 1500, 1500, 2000, 2000], 2, (2, False))):
            with self.subTest(limit=limit):
                sizes = iter(heights + [heights[-1]] * 100)
                fake = SimpleNamespace(scroll=lambda direction: {'position': 1.0, 'text': ''}, command_deadline=None,
                                       scroll_height=lambda *, _sizes=sizes: next(_sizes), wait_for_growth=lambda deadline: None,
                                       page_function=lambda source: {'text': 'Post\n\n' * 5000})
                with mock.patch.object(relay, 'SCROLL_END_WAIT', 0.5), mock.patch.object(relay, 'SCROLL_END_LOADS', limit):
                    result = relay.Browser.scroll_end(fake)
                self.assertEqual((result['loads'], result['complete'], result['position']), (*expected, 1.0))
                self.assertEqual((result['parts'], result['characters']), (4, 30000))
        # A navigation returns part 1 of the page when time is left; a failed read leaves the plain result.
        def timed_out(part):
            raise TimeoutError('Browser command timed out')
        part = {'text': 'Invoice 42', 'part': 1}
        for deadline, read, expected in ((None, lambda number: part, {'page': part}),
                                         (relay.time.monotonic() + 2, lambda number: part, {}),
                                         (None, timed_out, {})):
            with self.subTest(deadline=deadline, expected=expected):
                waits = []
                fake = SimpleNamespace(command_deadline=deadline, read_part=read,
                                       wait_ready=lambda reserve, *, _waits=waits: _waits.append(reserve))
                self.assertEqual(relay.Browser.navigated_page(fake), expected)
                self.assertEqual(waits, [] if deadline else [3])
        # A page whose window does not scroll scrolls its largest content panel. LinkedIn keeps the feed in a
        # scrolling <main>; the old script scrolled the window, stayed on the first post and said position 1.
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as playwright:
                chrome = playwright.chromium.launch()
                try:
                    page = chrome.new_page(viewport={'width': 1200, 'height': 800})
                    page.set_content('<body style="margin:0;height:100vh;overflow:hidden"><header style="height:60px">'
                                     'Nav</header><main style="height:calc(100vh - 60px);overflow-y:auto">'
                                     + ''.join(f'<p style="height:300px">Post {i}</p>' for i in range(40)) + '</main>'
                                     # A messaging panel over the middle of the view does not take the scroll.
                                     '<aside style="position:fixed;left:450px;top:300px;width:300px;height:200px;'
                                     'overflow-y:auto">' + ''.join(f'<p>Chat {i}</p>' for i in range(40)) + '</aside>')
                    moves = [page.evaluate(f'(d) => ({relay.SCROLL_FUNCTION}).call(document, d)', d)
                             for d in ('down', 'bottom', 'top')]
                finally:
                    chrome.close()
        except Exception as exc:  # no Playwright browser in this environment
            self.skipTest(f'Chrome for the scroll check is unavailable: {type(exc).__name__}')
        self.assertEqual([move['position'] for move in moves], [0.06, 1, 0])
        self.assertEqual([move['text'].split()[1] for move in moves], ['3', '38', '0'])
        # A scrolled panel gives only its own text: not the header, not the messaging panel over it.
        self.assertFalse([move for move in moves if 'Nav' in move['text'] or 'Chat' in move['text']])


    def test_shared_controller_accepts_the_new_closed_fields_only(self):
        browser = FakeBrowser({
            'Target.attachToTarget': {'sessionId': 'selected-session'},
            'Runtime.evaluate': lambda params: {'result': {'value':
                'visible' if params['expression'] == 'document.visibilityState' else
                'https://member.test/'}},
            'Target.detachFromTarget': {},
            'Input.dispatchKeyEvent': {},
            'Page.enable': {},
        })
        browser.selected_visible = lambda: {'target': 'selected', 'url': 'https://member.test/',
                                            'selected': True}
        browser.selection_verified = True
        common = {'schema': 1, 'window': str(uuid4()), 'generation': 3, 'request': str(uuid4()),
                  'target': 'selected', 'url_digest': hashlib.sha256(b'https://member.test/').hexdigest()}
        self.assertEqual(browser.shared_command({**common, 'action': 'press', 'key': 'Tab'}),
                         {'url': 'https://member.test/'})
        # An upload names a file field and a path; a path out of the home touches no page.
        upload = {**common, 'action': 'upload', 'ref': 'e1', 'role': 'textbox', 'name': 'File'}
        self.assertEqual(browser.shared_command({**upload, 'path': '/etc/hostname'}), {'refused': 'outside-home'})
        for invalid in ({**common, 'action': 'press'}, {**common, 'action': 'press', 'key': 'Tab', 'x': 1},
                        upload, {**upload, 'path': '/run/workspace/home/a', 'text': 'x'},
                        {**common, 'action': 'scroll'}, {**common, 'action': 'read', 'part': 1, 'x': 1},
                        {**common, 'action': 'press', 'key': 'Tab', 'target': 'other'}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                browser.shared_command(invalid)
        support = commercial_support()
        if support is not None:
            support.relay_checks.shared(self, browser, common)


class OutlineNavigationDialogTests(TestCase):
    """Outline refs, history, tabs and page dialogs."""

    NODES = [{'role': 'heading', 'name': 'Fixture', 'level': 1},
             {'role': 'textbox', 'name': 'User name', 'value': 'old'},
             {'role': 'combobox', 'name': 'Colour', 'value': 'Red'},
             {'role': 'button', 'name': 'Frame button', 'frame': 1}]

    def browser(self, answer, **answers):
        def evaluate(params):
            if params['expression'] == 'document':
                return {'result': {'objectId': 'document-1'}}
            return {'result': {'value': {'String(location.href)': 'https://allowed.test/form',
                                         'String(document.title)': 'Form'}.get(params['expression'])}}
        return FakeBrowser({'Runtime.evaluate': evaluate,
                            'Runtime.callFunctionOn': lambda params: {'result': {'value': answer(params)}},
                            'Input.dispatchMouseEvent': {}, 'Input.insertText': {},
                            'Input.dispatchKeyEvent': {}, **answers})

    def outline(self, nodes=None, **extra):
        return {'nodes': self.NODES if nodes is None else nodes, 'same_origin': 1, 'cross_origin': 1,
                'more': False, **extra}

    def calls(self, browser, method):
        return [params for name, params, _ in browser.calls if name == method]


    def test_read_only_reply_rejects_unknown_reasons_kinds_and_extra_fields(self):
        replies = [{'rejected': 'disabled', 'kind': 'date'},
                   {'rejected': 'read-only', 'kind': 'range'},
                   {'rejected': 'read-only', 'kind': []},
                   {'rejected': 'read-only', 'kind': 'date', 'value': '2026-10-23'},
                   {'rejected': 'read-only'}]
        request = {'ref': 'e2', 'role': 'textbox', 'name': 'User name', 'text': '2026-10-23'}
        for reply in replies:
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                self.browser(lambda params, *, _reply=reply: _reply).type_ref(request)
        with self.assertRaises(ValueError):
            self.browser(lambda params: {'focused': True, 'kind': 'date'}
                         if params['arguments'][0]['value'] == 'focus'
                         else {'rejected': 'read-only', 'kind': 'time'}).type_ref(request)


    def test_input_hint_validation_and_identity_keep_legacy_rows(self):
        old = {'role': 'textbox', 'name': 'Value'}
        nodes = [{**old, 'input_kind': 'date'}]
        checked = relay.outline_checked({'nodes': nodes, 'same_origin': 0, 'cross_origin': 0, 'more': False})
        self.assertEqual(checked['nodes'], nodes)
        legacy = ['https://example.test/', [['textbox', 'Value', 0]]]
        hinted = ['https://example.test/', [['textbox', 'Value', 0, 'date']]]
        digest = lambda value: hashlib.sha256(json.dumps(value, separators=(',', ':')).encode()).hexdigest()[:16]
        self.assertEqual(relay.outline_id(legacy[0], [old]), digest(legacy))
        self.assertEqual(relay.outline_id(hinted[0], nodes), digest(hinted))
        self.assertNotEqual(relay.outline_id(hinted[0], nodes),
                            relay.outline_id(hinted[0], [{**old, 'input_kind': 'time'}]))
        for hint, role in [('text', 'textbox'), ([], 'textbox'), ('date', 'button')]:
            with self.subTest(hint=hint, role=role), self.assertRaises(ValueError):
                relay.outline_checked({'nodes': [{'role': role, 'name': 'Value', 'input_kind': hint}],
                                       'same_origin': 0, 'cross_origin': 0, 'more': False})

    def test_host_preflight_and_live_relay_conform_to_literal_value_cases(self):
        from .browser_console import input_hint_valid
        cases = {
            'date': (['', '2024-02-29', '12026-10-23'], ['0000-01-01', '2023-02-29', '2026-02-31']),
            'time': (['', '14:30', '23:59:59.001'], ['24:00', '14:30 ']),
            'datetime-local': (['', '2024-02-29T14:30'], ['2023-02-29T14:30', '2026-10-23 14:30']),
            'month': (['', '12026-10'], ['0000-01', '2026-13']),
            'week': (['', '2020-W53', '2026-W01'], ['2021-W53', '0000-W01']),
            'color': (['', '#3366FF'], ['blue', '#123']),
            'range': (['', '.5', '-.5', '1e3', '1e-1', '51', '150'], ['+5', '1e', '1e309', 'NaN', ' 5']),
        }
        for kind, (valid, invalid) in cases.items():
            for expected, values in ((True, valid), (False, invalid)):
                for text in values:
                    with self.subTest(kind=kind, text=text):
                        self.assertIs(input_hint_valid(kind, text), expected)
                        self.assertIs(relay.input_value_valid(kind, text), expected)


class DialogPipeChrome(PipeChrome):
    """PipeChrome whose button opens a page dialog that blocks the page's input reply."""

    def __init__(self, pages):
        super().__init__(pages)
        self.events, self.blocked, self.handled = [], [], []

    def handle(self, message):
        method, params, ident = message['method'], message['params'], message['id']
        session = message.get('sessionId')
        if method == 'Input.dispatchMouseEvent' and params['type'] == 'mouseReleased':
            self.methods.append(method)
            # The page opens a confirm and the input reply waits for it.
            self.events.append({'method': 'Page.javascriptDialogOpening', 'sessionId': session,
                                'params': {'type': 'confirm', 'message': 'Delete it?', 'defaultPrompt': ''}})
            self.blocked.append(ident)
            return
        if method == 'Page.handleJavaScriptDialog':
            self.methods.append(method)
            self.handled.append((session, params))
            self.reply(.01, ident, {})
            self.events.append({'method': 'Page.javascriptDialogClosed', 'sessionId': session,
                                'params': {'result': params['accept'], 'userInput': ''}})
            for blocked in self.blocked:
                self.reply(.02, blocked, {})
            return
        if method == 'Runtime.callFunctionOn':
            self.methods.append(method)
            self.reply(.01, ident, {'result': {'value': {'x': 100, 'y': 200}}})
            return
        if method == 'Runtime.evaluate' and params['expression'] == 'document':
            self.methods.append(method)
            self.reply(.01, ident, {'result': {'objectId': 'document-1'}})
            return
        super().handle(message)

    def read(self, real, fd, size):
        if fd != self.READ:
            return real(fd, size)
        out = b''.join(json.dumps(event).encode() + b'\0' for event in self.events)
        self.events = []
        return out + super().read(real, fd, size)

    def select(self, real, readers, writers, errors, timeout=None):
        if self.READ in readers and self.events:
            return readers, [], []
        return super().select(real, readers, writers, errors, timeout)


class FrameScriptTests(TestCase):
    """The read and outline scripts share one fixed frame test. The real Chrome frame
    cases were removed: no CI image has Chrome (2026-11-27)."""

    def test_frame_test_is_one_fixed_function_in_both_scripts(self):
        for function in (relay.READ_FUNCTION, relay.OUTLINE_FUNCTION):
            self.assertIn('const frameDocument = ' + relay.FRAME_DOCUMENT_FUNCTION + ';', function)
            self.assertNotIn('contentDocument', function.replace(relay.FRAME_DOCUMENT_FUNCTION, ''))
