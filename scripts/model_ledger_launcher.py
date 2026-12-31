"""Root host implementation of the closed model-ledger launch seam."""
from workspaces.boot_identity import same_binding
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from workspaces.alert_selection import sha
from workspaces.model_allocation_reuse import CheckedRetainedModelAllocation
from workspaces.errors import ProviderDenied
from workspaces.denials import DiagnosticDenied
from workspaces.model_ledger_database import model_ledger_descriptor_for_service,service_ca_identity
from workspaces.model_ledger_launch import REFUSAL,ledger_run
from workspaces.model_launch_pair import read_model_launch_pair
from workspaces.network_observation_selection import absolute_syntax


class ModelLedgerLauncher:
    def __init__(self,*,runtime,python,runtime_profile,operator_profile,allocation_root,service_uid,source_release,
                 service_gid=None,supplementary_groups=(),hold_root=None):
        self.runtime=Path(runtime);self.python=str(python)
        self.runtime_profile=absolute_syntax(str(runtime_profile));self.operator_profile=absolute_syntax(str(operator_profile))
        self.allocation_root=absolute_syntax(str(allocation_root));self.release=source_release
        self.uid,self.gid,self.groups=service_ca_identity(service_uid,service_gid,supplementary_groups)
        # ADR 0229: the host runtime hold journal; without one no namespace is cleaned.
        self.hold_root=None if hold_root is None else absolute_syntax(str(hold_root))
        # The browser execution capability of this runtime; its closed namespaces are swept after the ledger's.
        self.browser_database=None
        self.browser_sweep=None  # Its cursor carries over from one hourly sweep to the next.
        # The first sweep waits one interval, so a short-lived launcher never starts one.
        self._sweep_lock=threading.Lock();self._swept_at=time.time();self._sweeping=False
        # The sweep also runs on its own hourly clock. Ending turns alone did not start one on
        # an install where releases restart the launcher often and an hour can pass with no turn.
        if self.hold_root is not None:
            threading.Thread(target=self._sweep_clock,name='model-namespace-sweep-clock',daemon=True).start()

    def _sweep_clock(self):
        from workspaces import run_namespace_cleanup
        while True:
            time.sleep(run_namespace_cleanup.SWEEP_INTERVAL_SECONDS)
            self.maintain()

    def maintain(self,now=None):
        """Start the hourly run namespace sweep in the background once it is due."""
        from workspaces.run_namespace_cleanup import SWEEP_INTERVAL_SECONDS
        now=time.time() if now is None else now
        with self._sweep_lock:
            if (self.hold_root is None or self._sweeping
                    or self._swept_at is not None and now-self._swept_at<SWEEP_INTERVAL_SECONDS):
                return False
            self._swept_at,self._sweeping=now,True
        threading.Thread(target=self._sweep,args=(now,),name='model-namespace-sweep',daemon=True).start()
        return True

    def _sweep(self,now):
        from workspaces.model_ledger_database import ModelLedgerConnectionFactory
        from workspaces.run_namespace_cleanup import OnlineRetention,sweep
        # Consult the registered retention provider, if any, before sweeping a tenant namespace.
        from workspaces.extensions import provider
        retention=provider('retention')
        descriptor=factory=None;holds={}
        def held(tenant):
            if tenant not in holds:holds[tenant]=retention is not None and bool(retention.holds(self.hold_root,tenant,owner_uid=0))
            return holds[tenant]
        try:
            descriptor=model_ledger_descriptor_for_service(self.runtime_profile,expected_uid=self.uid,
                expected_gid=self.gid,supplementary_groups=self.groups)
            factory=ModelLedgerConnectionFactory(descriptor,expected_uid=self.uid)
            for namespace in sweep(self.allocation_root,factory,OnlineRetention(held),now=now):
                # The retained configuration row refuses a second allocation of this namespace.
                shutil.rmtree(Path(self.allocation_root)/namespace)
        except Exception as exc:  # noqa: BLE001 - a sweep that cannot run leaves every namespace as it was
            print(f"{time.strftime('%H:%M:%S')} model namespace sweep failed: {type(exc).__name__}",file=sys.stderr,flush=True)
        finally:
            try:
                if self.browser_database is not None:
                    from workspaces.browser_namespace_cleanup import BrowserNamespaceSweep
                    # Read the hold again on each browser page: a hold placed after the ledger sweep read the tenant
                    # must stop the browser cleanup, so the browser sweep does not use the cached answers of ``held``.
                    def held_now(tenant):
                        return retention is not None and bool(retention.holds(self.hold_root,tenant,owner_uid=0))
                    if self.browser_sweep is None:self.browser_sweep=BrowserNamespaceSweep()
                    try:
                        self.browser_sweep.run_capability(self.browser_database,OnlineRetention(held_now),now=now)
                    except Exception as exc:  # noqa: BLE001 - a sweep that cannot run leaves every namespace as it was
                        print(f"{time.strftime('%H:%M:%S')} browser namespace sweep failed: {type(exc).__name__}",file=sys.stderr,flush=True)
                if factory is not None:factory.close()
            finally:
                if descriptor is not None:os.close(descriptor)
                with self._sweep_lock:self._sweeping=False

    def later_attempt_can_end(self,binding,descriptor):
        """ADR 0316: whether a later attempt of the turn ``binding['run']`` can end before its namespace may close.
        A turn that waited for its computer (``startup-capacity``) had no run, so it has no namespace yet and allocates
        its first one. The retained configuration row still refuses a namespace that the sweep closed."""
        from workspaces.model_ledger_database import read_model_ledger_profile
        from workspaces.model_ledger_namespace import namespace_for_run
        from workspaces.run_namespace_cleanup import attempt_can_end
        profile=read_model_ledger_profile(descriptor,expected_uid=self.uid)
        namespace=namespace_for_run(profile.store,binding['owner'],binding['run'])
        return (not os.path.lexists(Path(self.allocation_root)/namespace)
                or attempt_can_end(self.allocation_root,namespace,now=time.time()))

    @contextmanager
    def turn(self,*,root,binding):
        descriptor=None
        # ADR 0316: a later attempt attaches its turn's namespace.
        later=ledger_run(binding)!=binding['run'];binding={**binding,'run':ledger_run(binding)}
        try:
            try:
                if os.geteuid()!=0:raise ValueError
                descriptor=model_ledger_descriptor_for_service(self.runtime_profile,expected_uid=self.uid,
                    expected_gid=self.gid,supplementary_groups=self.groups)
                if later and not self.later_attempt_can_end(binding,descriptor):
                    # The turn ends as interrupted, as before ADR 0316; the sweep never closes a namespace under it.
                    raise DiagnosticDenied('turn-interrupted')
                candidate=CheckedRetainedModelAllocation(allocation_root=self.allocation_root,
                    service_uid=self.uid).checked_candidate(root=root,binding=binding,profile_fd=descriptor)
                if candidate is not None:
                    selection_hash=candidate.selection_sha256
                else:
                    # No runtime credential capability enters the operator helper.
                    os.close(descriptor);descriptor=None
                    command=[self.python,str(self.runtime/'scripts/model_ledger_allocate.py'),
                        '--runtime-profile',str(self.runtime_profile),'--operator-profile',str(self.operator_profile),
                        '--allocation-root',str(self.allocation_root),'--worker-root',str(root),'--service-uid',str(self.uid),
                        '--run',binding['run'],'--source-release',self.release,'--operator','operator:model-namespace-allocator']
                    command+=['--service-gid',str(self.gid)]
                    for group in self.groups:command+=['--service-group',str(group)]
                    for key in ('tenant','subject','workspace'):command+=['--'+key,binding['owner'][key]]
                    result=subprocess.run(command,env={'PATH':'/usr/bin:/bin','HOME':'/root'},cwd=self.runtime,
                        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,close_fds=True,pass_fds=(),timeout=30)
                    if result.returncode!=0:raise ValueError
                    selection_hash=result.stdout.decode('ascii').strip();sha(selection_hash)
                    descriptor=model_ledger_descriptor_for_service(self.runtime_profile,expected_uid=self.uid,
                        expected_gid=self.gid,supplementary_groups=self.groups)
            except (OSError,ValueError,TypeError,KeyError,UnicodeError,subprocess.SubprocessError):
                raise ProviderDenied(REFUSAL) from None
            yield {'profile_fd':descriptor,'selection_sha256':selection_hash}
        finally:
            if descriptor is not None:os.close(descriptor)
            self.maintain()


def configured_model_ledger_launcher(state,*,runtime,python,service_uid,service_gid=None,supplementary_groups=()):
    """Read only an operator-selected launch pin; never enable a backend here."""
    from workspaces.alert_selection import read_private,profile_binding
    from workspaces.model_ledger_database import ModelLedgerConnectionFactory
    from workspaces.model_ledger_launch import root_directory
    descriptor=None;factory=None
    try:
        if os.geteuid()!=0:raise ValueError
        state=absolute_syntax(str(state))
        def read_launch_record(path):
            nonlocal service_uid,service_gid,supplementary_groups
            service_uid,service_gid,supplementary_groups=service_ca_identity(service_uid,service_gid,supplementary_groups)
            root_directory(state/'pins')
            return read_private(path,service_uid,root_only=True)
        value=read_model_launch_pair(state,'model-ledger',read_record=read_launch_record)
        if value is None:return None
        root_directory(value['allocation_root'])
        for name in ('runtime_profile','operator_profile'):absolute_syntax(value[name])
        from workspaces.model_ledger_source import private
        operator_path=Path(value['operator_profile'])
        if private(operator_path,service_uid).st_uid!=0 or operator_path.resolve(strict=True)!=operator_path:raise ValueError
        descriptor=model_ledger_descriptor_for_service(value['runtime_profile'],expected_uid=service_uid,
            expected_gid=service_gid,supplementary_groups=supplementary_groups)
        factory=ModelLedgerConnectionFactory(descriptor,expected_uid=service_uid)
        if not same_binding(profile_binding(factory.profile,service_uid),value['binding']):raise ValueError
        factory.probe()
        # This is the source checkout that builds the trusted runtime snapshot.
        repository=Path(__file__).resolve().parents[1]
        import re
        # An installed release source has no `.git`; its directory names the commit, as artifact_release reads it.
        if repository.name=='source' and re.fullmatch('[a-f0-9]{40}',repository.parent.name):release=repository.parent.name
        else:release=subprocess.run(['git','-c','safe.directory='+str(repository),'-C',str(repository),'rev-parse','HEAD'],
            env={'PATH':'/usr/bin:/bin','HOME':'/root'},stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=5).stdout.decode('ascii').strip()
        if not re.fullmatch('[a-f0-9]{40}',release):raise ValueError
        return ModelLedgerLauncher(runtime=runtime,python=python,runtime_profile=value['runtime_profile'],operator_profile=value['operator_profile'],
            allocation_root=value['allocation_root'],service_uid=service_uid,source_release=release,
            service_gid=service_gid,supplementary_groups=supplementary_groups,hold_root=state/'provider')
    except (OSError,ValueError,TypeError,KeyError,UnicodeError,ProviderDenied,subprocess.SubprocessError):
        raise ProviderDenied(REFUSAL) from None
    finally:
        if factory is not None:factory.close()
        if descriptor is not None:os.close(descriptor)
