"""A real headless Chrome over its debugging pipe, for guest browser relay tests.

Test support only: it starts a local Chrome with no proxy and no background
networking, and it is not a boundary or a browser qualification.

A missing Chrome binary skips these tests. A Chrome that is installed but
cannot start fails them, unless the runner sets BROWSER_CHROME_TESTS_OPTIONAL=1
(for example as root without a sandbox), which turns that failure into a skip.
"""
import fcntl
import json
import os
from pathlib import Path
import importlib.util
import select
import signal
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from unittest import SkipTest

RELAY_PATH = Path(__file__).resolve().parents[1] / 'guest' / 'browser' / 'relay.py'
OVERLAY_TARGET = 'opt/browser_relay_overlay.py'
CHROME_FOR_TESTS = next((path for path in ('/usr/bin/google-chrome', '/usr/bin/chromium', '/opt/chrome/chrome')
                         if os.access(path, os.X_OK)), None)


def load_relay(name='guest_browser_relay'):
    """The guest relay of the edition that the tests run, loaded once and shared by the tests.

    ``guest/browser/relay.py`` is shipped in both editions; when the process edition declares a
    ``browser`` guest overlay with ``opt/browser_relay_overlay.py``, that optional sibling module
    is loaded into ``sys.modules['browser_relay_overlay']`` before executing the relay."""
    if name in sys.modules:
        return sys.modules[name]
    from scripts.package_desktop_browser import COMPONENT, relay_bytes
    from workspaces.extensions import registry
    entry = registry('guest_overlays').get(COMPONENT)
    loaded_overlay = False
    if entry is not None and 'browser_relay_overlay' not in sys.modules:
        source = next((src for src, dst in entry.get('files', {}).items() if dst == OVERLAY_TARGET), None)
        if source is not None:
            overlay_path = RELAY_PATH.parents[2] / source
            overlay_spec = importlib.util.spec_from_file_location('browser_relay_overlay', str(overlay_path))
            overlay_module = importlib.util.module_from_spec(overlay_spec)
            sys.modules['browser_relay_overlay'] = overlay_module
            loaded_overlay = True
            try:
                overlay_spec.loader.exec_module(overlay_module)
            except BaseException:
                sys.modules.pop('browser_relay_overlay', None)
                raise
    text = relay_bytes(RELAY_PATH.parents[2], commercial=None if entry else False)
    spec = importlib.util.spec_from_loader(name, loader=None, origin=str(RELAY_PATH))
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(RELAY_PATH)
    sys.modules[name] = module
    try:
        exec(compile(text, str(RELAY_PATH), 'exec'), module.__dict__)  # noqa: S102  # loads relay.py for tests
    except BaseException:
        del sys.modules[name]
        raise
    finally:
        if loaded_overlay:
            sys.modules.pop('browser_relay_overlay', None)
    return module


def _above_four(descriptor):
    """The same open file on a close-on-exec descriptor above 4."""
    moved = fcntl.fcntl(descriptor, fcntl.F_DUPFD_CLOEXEC, 5)
    os.close(descriptor)
    return moved


class ChromePipe:
    """Class-level Chrome with one attached page session.

    `cdp` raises RuntimeError for a CDP error reply and TimeoutError when
    Chrome does not answer, as the relay's own `Browser.call` does.
    """

    @classmethod
    def start_chrome(cls):
        # Chrome's helper processes can still write the profile while it is removed.
        cls.profile = TemporaryDirectory(ignore_cleanup_errors=True)
        # Each pipe end above descriptor 4, so the child's dup2 onto 3 and 4
        # never meets one of them and always clears close-on-exec.
        cls.child_in, cls.write_in = (_above_four(fd) for fd in os.pipe())
        cls.read_out, cls.child_out = (_above_four(fd) for fd in os.pipe())
        read_in, write_out = cls.child_in, cls.child_out

        def descriptors():
            os.dup2(read_in, 3)
            os.dup2(write_out, 4)
        cls.pending, cls.sequence = b'', 0
        try:
            # close_fds runs after preexec_fn: only 3 and 4 (and subprocess's own
            # error pipe) reach Chrome, so a killed runner leaves it no command pipe.
            cls.chrome = subprocess.Popen(
                [CHROME_FOR_TESTS, '--headless=new', '--remote-debugging-pipe', '--no-first-run',
                 '--user-data-dir=' + cls.profile.name, '--no-proxy-server', '--disable-background-networking',
                 'about:blank'],
                preexec_fn=descriptors, close_fds=True, pass_fds=(3, 4), start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            cls._close('child_in')
            cls._close('child_out')
            targets = cls.cdp('Target.getTargets')['targetInfos']
            target = next(item['targetId'] for item in targets if item['type'] == 'page')
            cls.session = cls.cdp('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
        except (TimeoutError, RuntimeError, StopIteration, OSError) as exc:
            # A Chrome that cannot start fails loudly unless the runner opts out.
            if os.environ.get('BROWSER_CHROME_TESTS_OPTIONAL') == '1':
                raise SkipTest('Chrome did not start: %s' % exc) from exc
            raise

    @classmethod
    def _close(cls, name):
        descriptor = getattr(cls, name, None)
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
            setattr(cls, name, None)

    @classmethod
    def stop_chrome(cls):
        chrome = getattr(cls, 'chrome', None)
        if chrome is not None:
            # Chrome and its helpers share the new session's process group.
            try:
                os.killpg(chrome.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                chrome.wait(10)
            except subprocess.TimeoutExpired:
                pass
            # A pid that was signalled or reaped may be reused; it is never signalled again.
            cls.chrome = None
        for name in ('child_in', 'child_out', 'write_in', 'read_out'):
            cls._close(name)
        profile = getattr(cls, 'profile', None)
        if profile is not None:
            profile.cleanup()
            cls.profile = None

    @classmethod
    def cdp(cls, method, params=None, session=False):
        cls.sequence += 1
        message = {'id': cls.sequence, 'method': method, 'params': params or {}}
        if session:
            message['sessionId'] = cls.session
        os.write(cls.write_in, json.dumps(message).encode() + b'\0')
        deadline = time.monotonic() + 10
        while True:
            while b'\0' not in cls.pending:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([cls.read_out], [], [], remaining)[0]:
                    raise TimeoutError('Chrome did not answer ' + method)
                chunk = os.read(cls.read_out, 65536)
                if not chunk:
                    raise RuntimeError('Chrome closed its pipe.')
                cls.pending += chunk
            line, cls.pending = cls.pending.split(b'\0', 1)
            reply = json.loads(line)
            if reply.get('id') == cls.sequence:
                if 'error' in reply:
                    raise RuntimeError('Browser command failed: %s %s' % (method, reply['error']))
                return reply['result']

    @classmethod
    def evaluate(cls, expression):
        return cls.cdp('Runtime.evaluate', {'expression': expression, 'returnByValue': True},
                       True)['result'].get('value')

    @classmethod
    def wait_for(cls, expression, seconds=10):
        """Poll a page condition; a probe during a navigation is retried."""
        deadline = time.monotonic() + seconds
        last = None
        while True:
            try:
                if cls.evaluate(expression):
                    return
            except (RuntimeError, TimeoutError) as exc:
                last = exc
            else:
                last = None  # a false condition, not an old probe failure
            if time.monotonic() > deadline:
                raise AssertionError('Page condition not met: ' + expression) from last
            time.sleep(.05)
