"""The test process refuses commands that change the host's services or databases.

A test that forgets its patch must not stop a service or change a database of the computer that runs it. This is an
application guard against an accident, not a boundary: a shell script or another program that a test starts can still
run such a command.
"""
import inspect
import os
import shutil
import subprocess
from pathlib import Path
from unittest import TestCase
from unittest.suite import _ErrorHolder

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


def _located(program, env, cwd):
    """The path that subprocess would run, or None. The child looks up a relative path from its own directory."""
    base = os.path.abspath(os.fsdecode(cwd) if cwd is not None else '.')
    if '/' in program:
        found = os.path.join(base, program)
    else:
        # The search path of subprocess itself: an environment with no PATH gets the default path of the system.
        entries = (os.path.join(base, entry) for entry in os.get_exec_path(env))
        found = shutil.which(program, path=os.pathsep.join(entries))
    # Only the directory is resolved: a stub can be a link to a tool such as /usr/bin/true.
    return found and os.path.join(os.path.realpath(os.path.dirname(found)), os.path.basename(found))


def host_command(args, executable=None, env=None, cwd=None):
    """The words of a command that names a host tool, or None. A stub that a test puts first on the PATH, or names by
    its own path, is not a host tool. A tool that is not installed is one, so a missing patch also fails in CI."""
    if isinstance(args, (str, bytes, os.PathLike)):
        args = [args]
    words = [os.fsdecode(word) for word in args]
    program = os.fsdecode(executable) if executable is not None else words[0] if words else ''
    if Path(program).name not in HOST_COMMANDS:
        return None
    located = _located(program, env, cwd)
    if located is not None and not located.startswith(HOST_DIRECTORIES):
        return None
    if Path(program).name == 'sudo' and _root_fixture(words[1:]):
        return None
    return words


class HostCommandGuard:
    """Refuse each host command at the start of its process, and fail the test that asked for it, also when the code
    under test catches the refusal."""

    def __init__(self):
        self.refused = []
        self._setups = 0

    def install(self):
        self._start = start = subprocess.Popen.__init__
        signature = inspect.signature(start)

        def checked(process, args, *positional, **options):
            if not isinstance(args, (str, bytes, os.PathLike, list, tuple)):
                args = list(args)
            given = signature.bind(process, args, *positional, **options).arguments
            # A shell gets its own program; the text that it runs is not read here.
            words = None if given.get('shell') else host_command(
                args, given.get('executable'), given.get('env'), given.get('cwd'))
            if words is not None:
                message = 'A test ran a host command. Patch it in the test: ' + ' '.join(words)[:300]
                self.refused.append(message)
                raise HostCommandRefused(message)
            return start(process, args, *positional, **options)
        checked.__signature__ = signature
        subprocess.Popen.__init__ = checked

    def uninstall(self):
        subprocess.Popen.__init__ = self._start

    def report(self, result, test):
        """Add the refusals to ``test``, unless a failure of it, of its subtest or of its class setup names them."""
        if not self.refused:
            return
        refused, self.refused = self.refused, []
        # A failed class or module setup names only its own refusals, not a later one of the same command.
        setups = [text for case, text in result.errors if not isinstance(case, TestCase)]
        told = ''.join([text for case, text in result.failures + result.errors
                        if case is test or getattr(case, 'test_case', None) is test] + setups[self._setups:])
        self._setups = len(setups)
        for message in dict.fromkeys(refused):
            if message not in told:
                result.addFailure(test, (HostCommandRefused, HostCommandRefused(message), None))

    def report_fixtures(self, result):
        """Name the refusals of a class or module setup or teardown, before the next test or at the end of the run."""
        self.report(result, _ErrorHolder('host commands of a class or module setup or teardown'))
