"""Root implementation of the protected host-gate launch and lifecycle seam."""
from workspaces.boot_identity import same_binding
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
from workspaces.alert_selection import sha,read_private,profile_binding
from workspaces.operator_records import canonical
from workspaces.firecracker import ProviderDenied
from workspaces.host_model_gate_database import host_gate_descriptor_for_service,HostGateConnectionFactory
from workspaces.model_ledger_database import service_ca_identity
from workspaces.host_model_gate_launch import REFUSAL
from workspaces.model_ledger_launch import root_directory
from workspaces.model_launch_pair import read_model_launch_pair
from workspaces.model_worker_state import model_quiescent
from workspaces.network_observation_selection import absolute_syntax


class HostGateLauncher:
    def __init__(self,*,runtime_profile,profile_sha256,binding,service_uid,service_gid=None,supplementary_groups=()):
        self.path=absolute_syntax(str(runtime_profile));sha(profile_sha256)
        self.hash,self.binding=profile_sha256,binding
        self.uid,self.gid,self.groups=service_ca_identity(service_uid,service_gid,supplementary_groups)

    @contextmanager
    def turn(self):
        descriptor=factory=None
        try:
            try:
                if os.geteuid()!=0:raise ValueError
                descriptor=host_gate_descriptor_for_service(self.path,expected_uid=self.uid,
                    expected_gid=self.gid,supplementary_groups=self.groups)
                data=os.pread(descriptor,16385,0)
                if len(data)>16384 or hashlib.sha256(data).hexdigest()!=self.hash:raise ValueError
                factory=HostGateConnectionFactory(descriptor,expected_uid=self.uid)
                if not same_binding(profile_binding(factory.profile,self.uid),self.binding):raise ValueError
                records=factory.open_backend();records.close()
                factory.close();factory=None
            except (OSError,ValueError,TypeError,KeyError,ProviderDenied):raise ProviderDenied(REFUSAL) from None
            yield {'profile_fd':descriptor,'profile_sha256':self.hash}
        finally:
            if factory is not None:factory.close()
            if descriptor is not None:os.close(descriptor)

    @contextmanager
    def exclusive(self, gate_path):
        """The gate records while this root process holds the gate file's exclusive lock, or None.

        None means that a model call holds the lock now. Holding it proves only that no call is in
        flight; a busy value of 1 still records an earlier call with no terminal."""
        import fcntl
        from workspaces.model_worker_state import descriptor as gate_descriptor
        gate = gate_descriptor(gate_path, self.uid)
        profile = factory = records = None
        try:
            try:
                fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield None
                return
            profile = host_gate_descriptor_for_service(self.path, expected_uid=self.uid,
                expected_gid=self.gid, supplementary_groups=self.groups)
            factory = HostGateConnectionFactory(profile, expected_uid=self.uid)
            records = factory.open_backend()
            records.check_lock(gate)
            yield records
        finally:
            for item in (records, factory):
                if item is not None:
                    item.close()
            if profile is not None:
                os.close(profile)
            os.close(gate)

    def quiescent(self, worker_path, gate_path):
        descriptor = factory = records = None
        try:
            try:
                if os.geteuid() != 0:
                    raise ValueError
                descriptor = host_gate_descriptor_for_service(self.path, expected_uid=self.uid,
                    expected_gid=self.gid, supplementary_groups=self.groups)
                data = os.pread(descriptor, 16385, 0)
                if len(data) > 16384 or hashlib.sha256(data).hexdigest() != self.hash:
                    raise ValueError
                factory = HostGateConnectionFactory(descriptor, expected_uid=self.uid)
                if not same_binding(profile_binding(factory.profile, self.uid), self.binding):
                    raise ValueError
                records = factory.open_backend()
                return model_quiescent(worker_path, gate_path, self.uid, gate_records=records)
            finally:
                # Keep the original profile-before-backend cleanup ownership.
                if descriptor is not None:
                    os.close(descriptor)
        except (OSError, ValueError, TypeError, KeyError, ProviderDenied):
            return False
        finally:
            if records is not None:
                records.close()
            if factory is not None:
                factory.close()


def configured_host_gate_launcher(state,*,service_uid,service_gid=None,supplementary_groups=()):
    try:
        if os.geteuid()!=0:raise ValueError
        state=absolute_syntax(str(state))
        def read_launch_record(path):
            root_directory(state/'pins')
            return read_private(path,service_uid,root_only=True)
        value=read_model_launch_pair(state,'host-model-gate',read_record=read_launch_record)
        if value is None:return None
        launcher=HostGateLauncher(runtime_profile=value['runtime_profile'],profile_sha256=value['profile_sha256'],
            binding=value['binding'],service_uid=service_uid,service_gid=service_gid,
            supplementary_groups=supplementary_groups)
        with launcher.turn():pass
        return launcher
    except (OSError,ValueError,TypeError,KeyError,ProviderDenied):raise ProviderDenied(REFUSAL) from None
