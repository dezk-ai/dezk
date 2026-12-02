"""Root-owned validating console proxy for untrusted guest stage records.

Only the pipe writer reaches the privilege-dropped worker. Its stdout/stderr
remain in the journal, and all console writes pass the closed schema below.
"""
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import sys
import time

CONSOLE_FD_ENV = 'HERMES_STAGE_PIPE_FD'
MAX_LINE = 256
REASON = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')
MAX_REASON = 64
STAGES = frozenset({'admission', 'tool-runner'})
ERROR_CLASSES = frozenset({'HostProtocolError', 'TimeoutError', 'ConnectionError',
                          'OSError', 'ImportError', 'ValueError', 'Exception'})


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate field.')
        result[key] = value
    return result


def validate_line(line):
    """Return canonical closed metadata or nothing; never echo input bytes."""
    if len(line) > MAX_LINE:
        return None
    try:
        value = json.loads(line.decode('ascii'), object_pairs_hook=_object)
        if type(value) is not dict:
            return None
        fields = {'event', 'schema', 'stage', 'status', 'trust'}
        if value.get('status') == 'failed':
            fields.add('error_class')
        # A failed stage may name the protocol rule that fired as a bounded slug.
        optional = {'reason'} if value.get('status') == 'failed' else set()
        if value.get('status') in {'completed', 'failed'}:
            optional.add('elapsed_ms')
        if (not fields <= set(value) or set(value) - fields - optional
                or value['event'] != 'hermes-guest-stage'
                or value['trust'] != 'guest-declared'
                or type(value['schema']) is not int or value['schema'] != 1
                or value['stage'] not in STAGES
                or value['status'] not in {'started', 'completed', 'failed'}
                or ('error_class' in value and value['error_class'] not in ERROR_CLASSES)
                or ('elapsed_ms' in value and (type(value['elapsed_ms']) is not int
                                               or not 0 <= value['elapsed_ms'] <= 86400000))
                or ('reason' in value and (not isinstance(value['reason'], str) or len(value['reason']) > MAX_REASON
                                           or REASON.fullmatch(value['reason']) is None))):
            return None
        return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode('ascii')
    except (ValueError, TypeError, KeyError, UnicodeError):
        return None


class Records:
    def __init__(self):
        self.buffer = bytearray()
        self.discarding = False

    def feed(self, chunk):
        for byte in chunk:
            if byte == 10:
                if not self.discarding:
                    record = validate_line(bytes(self.buffer))
                    if record is not None:
                        yield record
                self.buffer.clear()
                self.discarding = False
            elif not self.discarding:
                if len(self.buffer) == MAX_LINE:
                    self.buffer.clear()
                    self.discarding = True
                else:
                    self.buffer.append(byte)


def _open_console():
    descriptor = None
    try:
        descriptor = os.open('/dev/console', os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC)
        if not stat.S_ISCHR(os.fstat(descriptor).st_mode):
            raise OSError('Diagnostic console unavailable.')
        return descriptor
    except OSError:
        if descriptor is not None:
            os.close(descriptor)
        return None


def launch(command):
    console = read_fd = write_fd = selector = None
    child = None
    previous = {}
    termination = [None]
    pending = [None]

    def terminate(signum, _frame):
        termination[0] = termination[0] or time.monotonic() + 5
        if child is None:
            # No worker exists yet. Keep the signal so that the worker is
            # never started, or is stopped as soon as Popen returns.
            pending[0] = pending[0] or signum
            return
        try:
            os.killpg(child.pid, signum)
        except ProcessLookupError:
            pass

    try:
        # Install the handlers before a worker can exist. A SIGTERM between
        # Popen and a later install ended the launcher with the default action
        # and left the worker running in its own session.
        for signum in (signal.SIGTERM, signal.SIGINT):
            previous[signum] = signal.signal(signum, terminate)
        console = _open_console()
        environment = dict(os.environ)
        environment.pop('HERMES_STAGE_CONSOLE_FD', None)
        environment.pop(CONSOLE_FD_ENV, None)
        try:
            read_fd, write_fd = os.pipe2(os.O_CLOEXEC | os.O_NONBLOCK)
            selector = selectors.DefaultSelector()
            selector.register(read_fd, selectors.EVENT_READ)
            environment[CONSOLE_FD_ENV] = str(write_fd)
        except Exception:
            # Optional diagnostics must not stop the existing privilege drop.
            if selector is not None:
                selector.close()
            selector = None
            for descriptor in (read_fd, write_fd, console):
                if descriptor is not None:
                    os.close(descriptor)
            read_fd = write_fd = console = None
        if pending[0] is not None:
            return 128 + pending[0]
        child = subprocess.Popen(command, env=environment, close_fds=True,
                                 pass_fds=(() if write_fd is None else (write_fd,)),
                                 start_new_session=True)
        if pending[0] is not None:
            # The signal arrived while Popen ran, before `child` was bound.
            try:
                os.killpg(child.pid, pending[0])
            except ProcessLookupError:
                pass
        if write_fd is not None:
            os.close(write_fd)
            write_fd = None
        records = Records()
        epoch, count = time.monotonic(), 0
        while True:
            if selector is None:
                time.sleep(.1)
                events = ()
            else:
                try:
                    events = selector.select(.1)
                except OSError:
                    selector.close()
                    selector = None
                    events = ()
            for _key, _mask in events:
                try:
                    chunk = os.read(read_fd, 4096)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b''
                if not chunk:
                    selector.unregister(read_fd)
                for record in records.feed(chunk):
                    now = time.monotonic()
                    if now - epoch >= 1:
                        epoch, count = now, 0
                    count += 1
                    if console is not None and count <= 32:
                        try:
                            os.write(console, record)
                        except OSError:
                            pass
            if child.poll() is not None:
                return child.returncode if child.returncode >= 0 else 128 - child.returncode
            if termination[0] is not None and time.monotonic() >= termination[0]:
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if child is not None and child.poll() is None:
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
        if selector is not None:
            selector.close()
        for descriptor in (read_fd, write_fd, console):
            if descriptor is not None:
                os.close(descriptor)


if __name__ == '__main__':
    raise SystemExit(launch(sys.argv[1:]))
