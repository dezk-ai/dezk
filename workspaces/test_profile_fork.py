"""Private process checks for bounded profile hooks and inherited descriptor custody."""
from pathlib import Path
import subprocess
import sys
import textwrap
from unittest import TestCase


COMMON = '''
import errno, fcntl, hashlib, json, multiprocessing, os, pathlib, subprocess, sys, tempfile
from unittest.mock import patch
from types import SimpleNamespace
import workspaces.profile_fork as guard

def opened(path):
    path.write_bytes(b'synthetic profile, not a credential')
    path.chmod(0o600)
    return os.open(path, os.O_RDONLY | os.O_CLOEXEC)

def protected(path):
    descriptor = opened(path)
    guard.protect_profile_descriptor(descriptor, os.fstat(descriptor))
    return descriptor

def closed(descriptor):
    try: os.fstat(descriptor)
    except OSError as error: return error.errno == errno.EBADF
    return False

def fork_check(check):
    incoming, outgoing = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(incoming)
        try:
            check()
            os.write(outgoing, b'ok')
            os._exit(0)
        except BaseException:
            os._exit(1)
    os.close(outgoing)
    result = os.read(incoming, 20)
    os.close(incoming)
    _, status = os.waitpid(child, 0)
    assert result == b'ok' and status == 0, (result, status)
'''


class ProfileForkTests(TestCase):
    def run_process(self, body, *, prefix=""):
        result = subprocess.run([sys.executable, '-B', '-c', prefix + COMMON + textwrap.dedent(body)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_repeated_parent_paths_install_one_hook_set_and_prune_closed_entries(self):
        # Import the real modules under an observation wrapper for hook installation.
        code = '''
import os, sys
registrations = []
original = os.register_at_fork
def register(**kwargs):
    registrations.append(kwargs)
    return original(**kwargs)
os.register_at_fork = register
'''
        body = '''
from workspaces.runtime_postgresql_profile import protect_service_profile
import workspaces.model_ledger_database as ledger
baseline_registrations = len(registrations)
assert sum(item.get('before').__module__ == 'workspaces.profile_fork' for item in registrations if item.get('before')) == 1
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    for index in range(100):
        path = root / str(index)
        descriptor = opened(path)
        configuration = dict(profile_fd=descriptor, profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        # Profile ownership/CA/UID checks have their existing native test suite.
        # This fixture observes the actual two post-validation hook call sites.
        with patch('workspaces.runtime_postgresql_profile._private'):
            assert protect_service_profile(configuration) == descriptor
            assert protect_service_profile(configuration) == descriptor
        with patch.object(ledger.os, 'geteuid', return_value=0), \
                patch.object(ledger, 'read_model_ledger_profile', return_value=SimpleNamespace(sslrootcert='synthetic')), \
                patch.object(ledger, 'require_service_ca_access'):
            other = ledger.model_ledger_descriptor_for_service(path, expected_uid=12345)
        assert len(guard._protected) == 2
        assert not os.get_inheritable(descriptor) and not os.get_inheritable(other)
        os.close(descriptor)
        os.close(other)
        path.unlink()
    assert len(registrations) == baseline_registrations, (baseline_registrations, len(registrations))
    final = protected(root / 'final')
    assert len(guard._protected) == 1
    os.close(final)
'''
        result = subprocess.run([sys.executable, '-B', '-c', code + COMMON + textwrap.dedent(body)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_fork_closes_all_profiles_but_parent_retains_them(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    descriptors = [protected(root / str(index)) for index in range(3)]
    def check():
        assert all(closed(descriptor) for descriptor in descriptors)
        assert not guard._protected
    fork_check(check)
    assert all(not closed(descriptor) for descriptor in descriptors)
    for descriptor in descriptors: os.close(descriptor)
''')

    def test_closed_and_reused_descriptors_do_not_close_an_unrelated_inode(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    stale = protected(root / 'stale')
    os.close(stale)
    different = opened(root / 'unrelated')
    if different != stale:
        os.dup2(different, stale)
        os.close(different)
        different = stale
    last = protected(root / 'last')
    # Re-add the stale identity to prove the child also checks at its close boundary.
    guard._protected[stale] = ((root / 'stale').stat().st_dev, (root / 'stale').stat().st_ino)
    def check():
        assert not closed(different)
        assert os.pread(different, 9, 0) == b'synthetic'
        assert closed(last)
    fork_check(check)
    os.close(different)
    os.close(last)
''')

    def test_an_earlier_hook_closure_does_not_skip_later_profiles(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    first = protected(root / 'first')
    earlier_descriptor = first
    second = protected(root / 'second')
    def check():
        assert closed(first) and closed(second)
    fork_check(check)
    os.close(first)
    os.close(second)
''', prefix='''import os
earlier_descriptor = None
def earlier_family_hook():
    if earlier_descriptor is not None:
        os.close(earlier_descriptor)
os.register_at_fork(after_in_child=earlier_family_hook)
''')

    def test_child_can_enroll_a_fresh_profile_and_fork_again(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    original = protected(root / 'original')
    def child():
        assert closed(original)
        fresh = protected(root / 'fresh')
        assert not closed(fresh)
        def grandchild():
            assert closed(fresh)
        fork_check(grandchild)
        assert not closed(fresh)
        os.close(fresh)
    fork_check(child)
    os.close(original)
''')

    def test_explicit_exec_delivery_and_preexec_refusal_are_preserved(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    descriptor = protected(pathlib.Path(directory) / 'profile')
    reader = 'import os,sys; assert os.pread(int(sys.argv[1]),9,0)==b"synthetic"'
    ordinary = subprocess.run([sys.executable, '-I', '-S', '-c', reader, str(descriptor)],
                              pass_fds=(descriptor,), timeout=5)
    assert ordinary.returncode == 0
    try:
        subprocess.run([sys.executable, '-I', '-S', '-c', reader, str(descriptor)],
                       pass_fds=(descriptor,), preexec_fn=lambda: None, timeout=5)
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        raise AssertionError('A protected profile survived the Python preexec fork')
    assert not closed(descriptor)
    os.close(descriptor)
''')

    def test_invalid_or_changed_identity_retains_no_new_entry(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    descriptor = opened(root / 'profile')
    other = opened(root / 'other')
    try:
        guard.protect_profile_descriptor(descriptor, os.fstat(other))
    except ValueError: pass
    else: raise AssertionError('Changed identity accepted')
    assert not guard._protected
    identity = os.fstat(descriptor)
    os.close(descriptor)
    try: guard.protect_profile_descriptor(descriptor, identity)
    except OSError: pass
    else: raise AssertionError('Closed descriptor accepted')
    assert not guard._protected
    os.close(other)
''')

    def test_fork_waits_for_concurrent_enrollment_without_a_sleep(self):
        self.run_process('''
import threading
with tempfile.TemporaryDirectory() as directory:
    root = pathlib.Path(directory)
    descriptor = opened(root / 'profile')
    inside = threading.Event()
    release = threading.Event()
    fork_attempt = threading.Event()
    errors = []
    original_lock = guard._lock
    original_set = os.set_inheritable
    fork_thread = None
    class ObservedLock:
        def acquire(self):
            if threading.current_thread() is fork_thread:
                fork_attempt.set()
            return original_lock.acquire()
        def release(self):
            original_lock.release()
        def __enter__(self):
            self.acquire()
        def __exit__(self, *arguments):
            self.release()
    guard._lock = ObservedLock()
    def set_inheritable(fd, value):
        if fd == descriptor:
            inside.set()
            assert release.wait(5), 'Enrollment release was not signaled'
        return original_set(fd, value)
    def enroll():
        try:
            with patch.object(os, 'set_inheritable', set_inheritable):
                guard.protect_profile_descriptor(descriptor, os.fstat(descriptor))
        except BaseException as error:
            errors.append(error)
    def child_check():
        assert release.is_set()
        assert closed(descriptor)
    def fork():
        try:
            fork_check(child_check)
        except BaseException as error:
            errors.append(error)
    enrollment = threading.Thread(target=enroll)
    fork_thread = threading.Thread(target=fork)
    enrollment.start()
    assert inside.wait(5)
    fork_thread.start()
    assert fork_attempt.wait(5)
    assert original_lock.locked()
    assert not release.is_set()
    release.set()
    enrollment.join(5)
    fork_thread.join(5)
    assert not enrollment.is_alive() and not fork_thread.is_alive()
    assert not errors, errors
    assert not closed(descriptor)
    os.close(descriptor)
''')

    def test_real_spawn_capability_preserves_delivery_and_child_protection(self):
        # The unprivileged fixture adapts only expected profile file ownership.
        # The real spawn reducer/restorer, hash, mode, identity and fork checks run.
        self.run_process('''
spawn_program = r\'''import hashlib, multiprocessing, os, pathlib, tempfile
import workspaces.runtime_postgresql_profile as runtime
original_private = runtime._private
runtime._private = lambda info: original_private(info, owner_uid=os.geteuid())

def inspect(configuration, connection):
    descriptor = configuration['profile_fd']
    assert not os.get_inheritable(descriptor)
    assert os.pread(descriptor, 9, 0) == b'synthetic'
    child = os.fork()
    if child == 0:
        try: os.fstat(descriptor)
        except OSError: os._exit(0)
        os._exit(1)
    _, status = os.waitpid(child, 0)
    assert status == 0
    os.close(descriptor)
    connection.send(True)
    connection.close()

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        path = pathlib.Path(directory) / 'profile'
        path.write_bytes(b'synthetic profile, not a credential')
        path.chmod(0o600)
        descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        capability = runtime.SpawnServiceProfile(dict(profile_fd=descriptor,
            profile_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        context = multiprocessing.get_context('spawn')
        parent, child = context.Pipe()
        process = context.Process(target=inspect, args=(capability, child))
        process.start()
        child.close()
        try:
            assert parent.poll(10) and parent.recv() is True
            process.join(10)
            assert process.exitcode == 0
            assert os.pread(descriptor, 9, 0) == b'synthetic'
        finally:
            if process.is_alive(): process.kill(); process.join()
            parent.close()
            os.close(descriptor)
\'''
with tempfile.TemporaryDirectory() as directory:
    script = pathlib.Path(directory) / 'spawn_profile.py'
    script.write_text(spawn_program)
    environment = os.environ.copy()
    environment['PYTHONPATH'] = str(pathlib.Path.cwd())
    result = subprocess.run([sys.executable, '-B', str(script)], env=environment,
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
''')


# --- Merged from workspaces/test_host_gate_profile_fork.py ---

HOST_GATE_COMMON = """
import errno, os, pathlib, tempfile
from types import SimpleNamespace
from unittest.mock import patch
import workspaces.host_model_gate_database as host
import workspaces.profile_fork as guard
from workspaces.firecracker import ProviderDenied

def admit(path, refusal=None):
    # Native profile ownership, policy and CA admission have their own tests.
    # These doubles isolate the real helper's descriptor and hook lifetime.
    with patch.object(host.os, 'geteuid', return_value=0), \
            patch.object(host, 'read_host_gate_profile', return_value=SimpleNamespace(sslrootcert='synthetic')), \
            patch.object(host, 'require_service_ca_access'):
        if refusal is not None:
            with patch.object(host, refusal, side_effect=ValueError):
                return host.host_gate_descriptor_for_service(path, expected_uid=12345)
        return host.host_gate_descriptor_for_service(path, expected_uid=12345)

def closed(descriptor):
    try: os.fstat(descriptor)
    except OSError as error: return error.errno == errno.EBADF
    return False

"""

class HostGateProfileForkTests(TestCase):
    def run_process(self, body, *, prefix=''):
        result = subprocess.run([sys.executable, '-B', '-c', prefix + HOST_GATE_COMMON + textwrap.dedent(body)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


    def test_admission_refusals_close_opened_descriptor_without_new_registration(self):
        self.run_process('''
with tempfile.TemporaryDirectory() as directory:
    path = pathlib.Path(directory) / 'profile'
    path.write_bytes(b'synthetic profile, not a credential')
    path.chmod(0o600)
    real_open = os.open
    observed = []
    def opened(*args, **kwargs):
        descriptor = real_open(*args, **kwargs)
        observed.append(descriptor)
        return descriptor
    for failure in ('read_host_gate_profile', 'require_service_ca_access', 'protect_profile_descriptor'):
        before = dict(guard._protected)
        with patch.object(host.os, 'open', side_effect=opened):
            try: admit(path, refusal=failure)
            except ProviderDenied as error: assert str(error) == host.REFUSAL
            else: raise AssertionError('Invalid profile admission succeeded')
        assert observed and closed(observed[-1])
        assert guard._protected == before
''')

    def test_actual_profile_delivery_keeps_explicit_exec_and_preexec_refusal(self):
        self.run_process('''
import subprocess, sys
with tempfile.TemporaryDirectory() as directory:
    path = pathlib.Path(directory) / 'profile'
    path.write_bytes(b'synthetic profile, not a credential')
    path.chmod(0o600)
    descriptor = admit(path)
    reader = 'import os,sys; assert os.pread(int(sys.argv[1]),9,0)==b"synthetic"'
    ordinary = subprocess.run([sys.executable, '-I', '-S', '-c', reader, str(descriptor)],
                              pass_fds=(descriptor,), timeout=5)
    assert ordinary.returncode == 0
    try:
        subprocess.run([sys.executable, '-I', '-S', '-c', reader, str(descriptor)],
                       pass_fds=(descriptor,), preexec_fn=lambda: None, timeout=5)
    except OSError as error:
        assert error.errno == errno.EBADF
    else:
        raise AssertionError('Host profile survived a Python preexec fork')
    assert not closed(descriptor)
    os.close(descriptor)
''')
