"""The test process refuses commands that change the host's services or databases.

A test that forgets its patch must not stop a service or change a database of the computer that runs it. This is an
application guard against an accident, not a boundary: a shell script or another program that a test starts can still
run such a command.
"""
import os
import shutil
import subprocess
from pathlib import Path

HOST_COMMANDS = frozenset({'systemctl', 'sudo', 'su', 'runuser', 'psql', 'createdb', 'dropdb'})
HOST_DIRECTORIES = ('/usr/', '/bin/', '/sbin/')


class HostCommandRefused(AssertionError):
    pass


def _root_fixture(words):
    """``sudo -n [--] [env -i NAME=value ...] python ...``: a test's own Python driver that needs root."""
    words = list(words)
    if words[:1] != ['-n']:
        return False
    del words[0]
    if words[:1] == ['--']:
        del words[0]
    if words and Path(words[0]).name == 'env':
        del words[0]
        while words and (words[0] == '-i' or '=' in words[0]):
            del words[0]
    return bool(words) and Path(words[0]).name.startswith('python')


def host_command(args, executable=None, env=None):
    """The words of a command that reaches a host tool, or None. A stub that a test puts first on the PATH, or names
    by its own path, is not a host tool."""
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    words = [os.fsdecode(word) for word in args]
    program = os.fsdecode(executable) if executable is not None else words[0] if words else ''
    if Path(program).name not in HOST_COMMANDS:
        return None
    if '/' not in program:
        path = (os.environ if env is None else env).get('PATH')
        program = shutil.which(program, path=path) or ''
    if not program.startswith(HOST_DIRECTORIES):
        return None
    if Path(program).name == 'sudo' and _root_fixture(words[1:]):
        return None
    return words


class HostCommandGuard:
    """Refuse each host command at the start of its process, and fail the test that asked for it, also when the code
    under test catches the refusal."""

    def __init__(self):
        self.refused = []

    def install(self):
        self._start = start = subprocess.Popen.__init__

        def checked(process, args, *positional, **options):
            # A shell gets its own program; the text that it runs is not read here.
            words = None if options.get('shell') else host_command(args, options.get('executable'), options.get('env'))
            if words is not None:
                message = 'A test ran a host command. Patch it in the test: ' + ' '.join(words)[:300]
                self.refused.append(message)
                raise HostCommandRefused(message)
            return start(process, args, *positional, **options)
        subprocess.Popen.__init__ = checked

    def uninstall(self):
        subprocess.Popen.__init__ = self._start

    def report(self, result, test):
        """Add the refusals to the test that ends, unless its own failure names them."""
        refused, self.refused = self.refused, []
        told = ''.join(text for case, text in result.failures + result.errors if case is test)
        for message in dict.fromkeys(refused):
            if message not in told:
                result.addFailure(test, (HostCommandRefused, HostCommandRefused(message), None))
