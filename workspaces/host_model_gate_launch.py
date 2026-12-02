"""Consume only the trusted host-gate descriptor; no live backend is selected here."""
import fcntl
import hashlib
import os
from .alert_selection import sha
from .firecracker import ProviderDenied
from .host_model_gate_database import HostGateConnectionFactory
from .local_model import HostModelGate
from .network_observation_database import _private

REFUSAL='Selected host model gate unavailable or conflicting.'


def protect_host_gate_profile(configuration):
    if configuration is None:return
    try:
        if type(configuration) is not dict or set(configuration)!={'profile_fd','profile_sha256'}:raise ValueError
        descriptor=configuration['profile_fd'];sha(configuration['profile_sha256'])
        if type(descriptor) is not int or descriptor<3:raise ValueError
        info=os.fstat(descriptor);_private(info)
        if fcntl.fcntl(descriptor,fcntl.F_GETFL)&os.O_ACCMODE!=os.O_RDONLY:raise ValueError
        os.set_inheritable(descriptor,False)
        def close_child():
            try:
                now=os.fstat(descriptor)
                if (now.st_dev,now.st_ino)==(info.st_dev,info.st_ino):os.close(descriptor)
            except OSError:pass
        os.register_at_fork(after_in_child=close_child)
    except (OSError,ValueError,TypeError,KeyError):raise ProviderDenied(REFUSAL) from None


class SelectedHostGate:
    def __init__(self,gate,factory):self.gate,self.factory=gate,factory
    def __getattr__(self,name):return getattr(self.gate,name)
    def close(self):
        try:self.gate.close()
        finally:self.factory.close()


def open_host_model_gate(path,configuration):
    factory=records=None
    try:
        if configuration is None:raise ValueError
        protect_host_gate_profile(configuration)
        descriptor=configuration['profile_fd'];data=os.pread(descriptor,16385,0)
        if len(data)>16384 or hashlib.sha256(data).hexdigest()!=configuration['profile_sha256']:raise ValueError
        factory=HostGateConnectionFactory(descriptor,expected_uid=os.geteuid())
        records=factory.open_backend()
        return SelectedHostGate(HostModelGate(path,records=records),factory)
    except (OSError,ValueError,TypeError,KeyError,ProviderDenied):
        if records is not None:records.close()
        if factory is not None:factory.close()
        raise ProviderDenied(REFUSAL) from None
    except BaseException:
        try:
            if records is not None:records.close()
        finally:
            if factory is not None:factory.close()
        raise
