"""Isolated synthetic checks for the actual host profile admission helper."""
from pathlib import Path
import subprocess
import sys
import textwrap
from unittest import TestCase


COMMON = """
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
"""


class HostGateProfileForkTests(TestCase):
    def run_process(self, body, *, prefix=''):
        result = subprocess.run([sys.executable, '-B', '-c', prefix + COMMON + textwrap.dedent(body)],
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
