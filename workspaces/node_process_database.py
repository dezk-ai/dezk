"""Protected node-process domain selection and one shared connection budget."""
from dataclasses import asdict, dataclass
from uuid import UUID

from .service_rpc import canonical
from .errors import ProviderDenied
from .node_authority import NodeAuthorityBinding
from .node_process_postgresql import (
    ConcurrentNodeProcessRecords,
    ConcurrentUnifiedNodeProcessRecords,
    PostgreSQLNodeProcessRecords,
    UnifiedNodeProcessRecords,
)
from .runtime_postgresql_profile import (ServiceDatabaseProfile, ServiceProfilePolicy,
    read_service_profile, BoundedServiceConnectionFactory)
from .runtime_postgresql_schema import detect_unified_service_schema

REFUSAL = 'Node process credentials or connection unavailable.'
FIELDS = frozenset({'schema','service','database','user','password','host','port','sslrootcert',
    'database_identity','store','epoch','budget_directory','schema_version','node','launch_binding','groups','process_lock'})
SERVICES = {'dispatch':'node-dispatch'}


def node_services():
    """The service of each node group role (stored names). docs/editions.md: the node process store holds the
    dispatch group only, in each edition; the groups of further node services are in their own stores."""
    return dict(SERVICES)


@dataclass(frozen=True)
class NodeGroupSelection:
    role: str
    identity: str
    service: str


@dataclass(frozen=True)
class NodeProcessLock:
    path: str
    device: int
    inode: int


def check_process_lock(value, uid, *, live=True):
    from .service_process_lock import check_process_lock as check_existing
    return check_existing(value,uid,name='node.lock',live=live)


@dataclass(frozen=True)
class NodeDatabaseProfile(ServiceDatabaseProfile):
    node: str
    launch_binding: NodeAuthorityBinding
    groups: tuple
    process_lock: NodeProcessLock
    schema_version: int = 2

    def __post_init__(self):
        if type(self.process_lock) is dict:
            object.__setattr__(self,'process_lock',NodeProcessLock(**self.process_lock))
        if type(self.launch_binding) is dict:
            object.__setattr__(self,'launch_binding',NodeAuthorityBinding(**self.launch_binding))
        object.__setattr__(self,'groups',tuple(NodeGroupSelection(**group) if type(group) is dict else group
                                             for group in self.groups))


def checked_node_profile(value, uid, *, check_lock=True):
    check_process_lock(value['process_lock'],uid,live=check_lock)
    if type(value['schema_version']) is not int or value['schema_version'] != 2:
        return False
    node=value['node']
    if type(node) is not str or str(UUID(node)) != node or type(value['launch_binding']) is not dict:
        return False
    binding=NodeAuthorityBinding(**value['launch_binding'])
    if binding.node != node:
        return False
    groups,services=value['groups'],node_services()
    if type(groups) is not list or len(groups)!=len(services):
        return False
    roles,identities=[],set()
    for group in groups:
        if type(group) is not dict or set(group) != {'role','identity','service'}:
            return False
        role,identity=group['role'],group['identity']
        if (role not in services or group['service'] != services[role]
                or type(identity) is not str or str(UUID(identity)) != identity):
            return False
        roles.append(role);identities.add(identity)
    return roles==sorted(services) and len(identities)==len(groups)


POLICY=ServiceProfilePolicy('node-process',FIELDS,NodeDatabaseProfile,REFUSAL,checked_node_profile)


def read_node_profile(descriptor, *, expected_uid):
    return read_service_profile(descriptor,POLICY,expected_uid=expected_uid)


def _node_process_is_unified(connect):
    return detect_unified_service_schema(
        connect,
        target_schema='node',
        target_table='node_process_configuration',
        legacy_schema='node_process',
        legacy_table='configuration',
        refusal=REFUSAL,
    )


class NodeConnectionFactory(BoundedServiceConnectionFactory):
    def __init__(self, descriptor, *, expected_uid):
        self._unified = None
        super().__init__(read_node_profile(descriptor,expected_uid=expected_uid),expected_uid=expected_uid,
                         application_name='agent-platform-node-process',refusal=REFUSAL)

    def __call__(self):
        try:check_process_lock(asdict(self.profile.process_lock),self.expected_uid)
        except (OSError,ValueError,TypeError):raise ProviderDenied(REFUSAL) from None
        return super().__call__()

    def binding(self):
        from .node_process_postgresql import FINGERPRINT
        profile=self.profile
        return dict(schema=2,database_identity=profile.database_identity,store=profile.store,epoch=profile.epoch,
                    runtime_role=profile.user,schema_fingerprint=FINGERPRINT,node=profile.node,
                    launch_binding=canonical(asdict(profile.launch_binding)),groups=[asdict(group) for group in profile.groups],
                    process_lock=asdict(profile.process_lock)|dict(uid=self.expected_uid))

    def open_backend(self, *, concurrent=False):
        profile=self.profile
        if getattr(self, '_unified', None) is None:
            self._unified = _node_process_is_unified(self)
        if self._unified:
            kind = ConcurrentUnifiedNodeProcessRecords if concurrent else UnifiedNodeProcessRecords
        else:
            kind = ConcurrentNodeProcessRecords if concurrent else PostgreSQLNodeProcessRecords
        return kind(self,database_identity=profile.database_identity,store=profile.store,
            epoch=profile.epoch,runtime_role=profile.user,binding=self.binding())


def configured_node_factory(configuration, *, expected_uid):
    if configuration is None:
        return None
    from .runtime_postgresql_profile import protect_service_profile
    descriptor=protect_service_profile(configuration)
    return NodeConnectionFactory(descriptor,expected_uid=expected_uid)
