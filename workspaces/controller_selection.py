"""Explicit controller capability composition; no ambient credential lookup."""
import hashlib
import os
import stat
from pathlib import Path

from .controller_database import ControllerConnectionFactory
from .controller_execution_schema import REFUSAL
from .errors import ProviderDenied
from .runtime_postgresql_profile import read_root_record
from .network_observation_selection import canonical, publish_record, sync_directory

# Reviewed earlier controller catalog pins that an existing selected marker may name.
# Migration controller_execution.0006 replaced c82fff..., 0007 replaced 51a0c1..., and 0008 replaced
# 069118...; an install's markers held 069118... when the release of 0008 failed its rehearsal.
# 0009 and 0010 (the host link stores) replaced f83551... the same way, and 0011 (committed
# capacity) replaced 354734.... 0013 and 0014 (parallel bot slots, ADR 0300) replaced 15c487....
# 0018 (a resumed turn's later attempt, ADR 0316) replaced 8fbabca4....
# 0019 and 0020 (the job record, ADR 0316 phase 2) replaced 84bd414e....
PREDECESSOR_FINGERPRINTS = frozenset({
    'c82fff200ae4208cb406aa8c4b234bc56cdbbf2354ff415aa6444c9e884eee80',
    '51a0c153021974ab1ec492cc00bd9182c548c4dcdd811018ffdd2f1bc354c4cf',
    '06911871d84c517ee1ecb50bc41e6affb26fdaecc617df8a3743b82453a44a27',
    'f83551f430092440178420c330e3dc785ae0d7129712b20fb877be54e23fafc2',
    '35473468e9ebbdbbbe7a53b135d4d053769a3c05be37a687f122d55c478135f0',
    '13a4d0409574d5f3aa6c2038624df03c87ff4d66ee5fedf563969c4034c1e0cc',
    '15c48774617df44c0f3c06366b5ae714fc078defd6674d9e7d7975636b69b1af',
    '2c87b6a5866417f4e0245360a677cab7a0e13901b7620d831719d96c0a3f734a',
    '8fbabca4b2cbcc2fafe341982b12437ffe14727f4595f8f6999b1e3ec79c2253',
    '84bd414e8415ab7e12539fa494aa6b5befe295c2080a2b292ed16ec4b085668a',
    '802d6af47d8d45689ff0ddb66d3968da43342547f187ba84822ea27574120828',
})


def selected_marker(path):
    path=Path(path)
    return path.with_name('.'+path.name+'.controller-postgresql-selected')


def replace_record(path, value):
    """Atomically replace one root-private marker; an uncertain sync never restores the old one."""
    temporary=path.with_name(path.name+'.new')
    descriptor=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        with os.fdopen(descriptor,'wb') as output:
            output.write(canonical(value));output.flush();os.fsync(output.fileno())
        os.replace(temporary,path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


class ControllerSource:
    """One parsed owning controller factory shared by its existing host consumers."""
    def __init__(self, path, configuration, *, owned_descriptor=None):
        self.path=Path(path)
        parent=self.path.parent
        info=parent.lstat()
        if (os.geteuid()!=0 or not self.path.is_absolute() or parent.resolve(strict=True)!=parent
                or not stat.S_ISDIR(info.st_mode) or info.st_uid!=0 or info.st_mode&0o077):
            raise ProviderDenied(REFUSAL)
        self.configuration=dict(configuration)
        self.descriptor=owned_descriptor
        self.factory=ControllerConnectionFactory(configuration,expected_uid=0)
        try:
            records=self.factory.open_admission()
            try:
                self.binding=records.binding
            finally:
                records.close()
            self.selection=dict(schema=1,service='controller-admission',
                profile_sha256=configuration['profile_sha256'],
                database_identity=self.binding.database_identity,store=self.binding.store,
                epoch=self.binding.epoch,fleet_identity=self.binding.fleet_identity,
                schema_fingerprint=self.binding.schema_fingerprint)
            self._pin(self.path)
        except BaseException:
            self.close()
            raise

    def _pin(self, path):
        path=Path(path)
        if os.path.lexists(path.with_name(path.name+'.postgresql-selected.json')):
            raise ProviderDenied('Obsolete controller marker requires explicit stopped-store disposition.')
        marker=selected_marker(path)
        if os.path.lexists(marker):
            recorded=read_root_record(marker)
            if recorded!=self.selection:
                # A marker that differs only by a reviewed earlier catalog pin is replaced once.
                # The binding above verified the migrated catalog with the current pin first.
                if (type(recorded) is not dict
                        or recorded.get('schema_fingerprint') not in PREDECESSOR_FINGERPRINTS
                        or dict(recorded,schema_fingerprint=self.selection['schema_fingerprint'])!=self.selection):
                    raise ProviderDenied(REFUSAL)
                replace_record(marker,self.selection)
        else:
            if os.path.lexists(path):
                raise ProviderDenied('Existing legacy controller facts require explicit stopped-store disposition.')
            publish_record(marker,self.selection)

    def check_selection(self):
        if read_root_record(selected_marker(self.path))!=self.selection:
            raise ProviderDenied(REFUSAL)

    def admission_records(self, path):
        if Path(path)!=self.path:
            raise ProviderDenied(REFUSAL)
        self.check_selection()
        return self.factory.open_admission()

    def policy(self, path):
        from .policy_decision import PolicyDecisionStore
        self.check_selection()
        self._pin(path)
        records=self.factory.open_policy()
        try:
            # An internal issue, ADR 0227 section 3: the ceiling of the controller row, which only rises.
            store=PolicyDecisionStore.from_records(records,capacity=records.binding.policy_capacity)
        except BaseException:
            records.close()
            raise
        store.controller_path=Path(path)
        return store

    def repair_audit(self, path):
        from .repair_audit import RepairAuditStore
        from .repair_audit_selection import pin_current
        path = pin_current(self, path)
        audit = RepairAuditStore.from_records(self.factory.open_repair_audit())
        audit.path = path
        return audit

    def close(self):
        factory,self.factory=getattr(self,'factory',None),None
        try:
            if factory is not None:factory.close()
        finally:
            descriptor,self.descriptor=self.descriptor,None
            if descriptor is not None:os.close(descriptor)


def select_controller_source(path, profile_path=None):
    """The selected PostgreSQL controller source; no profile refuses."""
    if profile_path is None:
        raise ProviderDenied('Selected controller database capability required.')
    descriptor=None
    try:
        profile_path=Path(profile_path)
        if os.geteuid()!=0 or not profile_path.is_absolute() or profile_path.resolve(strict=True)!=profile_path:
            raise ValueError
        descriptor=os.open(profile_path,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK)
        data=os.pread(descriptor,16385,0)
        if len(data)>16384:raise ValueError
        configuration=dict(profile_fd=descriptor,profile_sha256=hashlib.sha256(data).hexdigest())
        source=ControllerSource(path,configuration)
        source.descriptor=descriptor
        descriptor=None
        return source
    except (OSError,ValueError,TypeError):
        raise ProviderDenied(REFUSAL) from None
    finally:
        if descriptor is not None:os.close(descriptor)


def admission_records(source, path):
    if not isinstance(source,ControllerSource):
        raise ProviderDenied(REFUSAL)
    return source.admission_records(path)
