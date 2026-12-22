"""World-owned shared authority endpoints; no additional daemon or source reads."""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import os
import threading
import time

from .service_rpc import serve
from .errors import ProviderDenied
from .node_authority import NodeAuthorityBinding
from .node_authority_runtime import DurableNodeAuthority, NodeAuthorityReadService, NodeAuthorityRegistry
from .node_bot_runtime import configured_dispatch_client
from .node_dispatch import NodeDispatchService

# The operations of the core in the ceiling of each node world. Note: a tool kind adds the operations that its
# tools need (``operations``, workspaces/extensions.py); :func:`bot_operations` and :func:`world_operations` give both.
BOT_OPERATIONS = ('bot:dispatch', 'conversation:access', 'conversation:deliver', 'model:respond',
                  'workspace:apps:publish')
WORLD_OPERATIONS = tuple(sorted((*BOT_OPERATIONS, 'desktop:window')))


def tool_operations():
    """The node policy operations that the tool kinds of the tree's edition add, sorted; none in the open edition."""
    from .extensions import registry
    return tuple(sorted({operation for kind in registry('tools').entries()
                         for operation in kind.get('operations', ())}))


def bot_operations():
    """The operations of the bots in the ceiling of a node world: :data:`BOT_OPERATIONS` and those of the tool kinds."""
    return tuple(sorted({*BOT_OPERATIONS, *tool_operations()}))


def world_operations():
    """The operations of a node world: :data:`WORLD_OPERATIONS` and those of the tool kinds."""
    return tuple(sorted({*WORLD_OPERATIONS, *tool_operations()}))
# ADR 0281: the most dispatch threads; an install with fewer node connection slots runs fewer.
DISPATCH_THREADS = 8


class NodeWorldSource:
    def __init__(self, config):
        from .conversation_node_authority import NodeConversationAuthority
        self.reader = NodeConversationAuthority(config)

    def session(self, digest):
        # The dispatcher reads the login here before it admits a turn; a hold
        # at the node reader (the next document being enforced) ended the
        # turn at once (python_iterate, seed 45 on iteration 56, 2026-09-19)
        # where the launch that follows would have waited its fresh bound.
        from .node_authority_runtime import held
        value = held(lambda: self.reader._resolve(digest))
        session, applied, policy = value['session'], value['applied'], value['policy']
        return {'payload': {
            'owner': {'tenant': applied['binding']['tenant'], 'subject': session['subject'],
                      'workspace': session['workspace']},
            'session_digest': digest, 'session_epoch': session['session_epoch'],
            'permission_revision': session['permission_revision'],
            'expires_at': min(session['expires_at_ms'], applied['expires_at_ms']) / 1000,
            'node_revision': applied['revision'], 'restriction_hwm': applied['restriction_high_water'],
            'operations': policy['operations'],
            **({'csrf': session['csrf']} if 'csrf' in session else {}),
        }}

    @staticmethod
    def policy_context(claim, source):
        if (source['owner'] != claim['owner'] or source['session_digest'] != claim['context']['session_digest']
                or source['permission_revision'] != claim['context']['permission_revision']):
            raise ProviderDenied('Node dispatch source conflicts.')
        revision = {'node': source['node_revision']}
        return {'ceiling': ['bot:dispatch'], 'required_capability': 'bot:dispatch',
            'restriction_revision': source['restriction_hwm'],
            'current_restriction_revision': source['restriction_hwm'],
            'policy_revisions': revision, 'current_policy_revisions': revision,
            'policy_effect': 'allow' if 'bot:dispatch' in source['operations'] else 'deny',
            'evaluated_at': time.time(), 'expires_at': source['expires_at'],
            'reevaluate_at': source['expires_at']}


class NodeWorldRuntime:
    def __init__(self, root, sockets, binding, *, group, readers, placements, operations=BOT_OPERATIONS,
                 publisher_uid=None, activity_profile=None, node_database=None,
                 node_factory=None, dispatch_copies=False, mux_socket=None):
        self.servers, self.dispatch, self.node, self.registry = [], None, None, None
        self.feed, self.changes_config = None, None
        self.node_factory = None
        # docs/editions.md: a profile of further node services needs the part that takes it
        # (workspaces.firecracker.node_groups). Without the part a profile refuses, and the world serves the
        # dispatch group only.
        part, self.added = None, None
        if activity_profile is not None:
            from .firecracker import node_groups
            part = node_groups()
            part.checked_profile(activity_profile, readers)
        root, sockets = Path(root), Path(sockets)
        from .node_process_records import RESTORE_INTENT
        if os.path.lexists(root/RESTORE_INTENT):
            raise ProviderDenied('Original node restore outcome requires exact inspection.')
        root.mkdir(mode=0o700, exist_ok=True)
        sockets.mkdir(mode=0o750, exist_ok=mux_socket is not None)
        os.chown(sockets, os.geteuid() if mux_socket is not None else -1, group)
        sockets.chmod(0o750)
        if mux_socket is not None:
            mux_path = Path(mux_socket)
            mux_path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
            os.chown(mux_path.parent, -1, group)
            mux_path.parent.chmod(0o750)
            node_socket = f'{mux_path}#node'
            dispatch_socket = f'{mux_path}#dispatch'
            wake_socket = f'{mux_path}#wake'
            # The feed has its own socket so a poll never waits behind checks.
            changes_socket = str(sockets / 'changes.sock')
        else:
            node_socket = str(sockets / 'node.sock')
            dispatch_socket = str(sockets / 'dispatch.sock')
            wake_socket = str(sockets / 'wake.sock')
            changes_socket = str(sockets / 'changes.sock')
        self.login_config = {'socket': node_socket,
            'binding': asdict(binding), 'server_uid': os.geteuid()}
        self.dispatch_config = {**self.login_config, 'socket': dispatch_socket}
        self.wake, self.wake_config = None, None
        try:
            from .node_process_database import configured_node_factory
            # The node process records are PostgreSQL only; no local journal is opened.
            # A process-local fixture passes its opened factory (node_fixture_records) instead.
            if node_factory is not None and node_database is not None:
                raise ProviderDenied('One node process records selection required.')
            self.node_factory = (node_factory if node_factory is not None
                                 else configured_node_factory(node_database,expected_uid=os.geteuid()))
            if self.node_factory is None:
                raise ProviderDenied('Node process database required.')
            if root.absolute()!=Path(self.node_factory.profile.process_lock.path).parent:
                raise ProviderDenied('Original admitted node process root required.')
            # docs/editions.md: the node process store holds the dispatch group only. The groups of further node
            # services are in their own stores, so a profile that names one here refuses.
            roles={group.role for group in self.node_factory.profile.groups}
            if roles!={'dispatch'} or self.node_factory.profile.launch_binding!=binding:
                raise ProviderDenied('Original node process enrollment required.')
            self.node = DurableNodeAuthority(root, binding, records=self.node_factory.open_backend())
            # ADR 0282 decision 2: node authority and dispatch changes go to one feed; the
            # registry gives the same callback to each company journal that it opens.
            from .dispatch_changes import ChangeFeed, DispatchChangesService
            self.feed = ChangeFeed()
            self.node.on_change = self.feed.changed
            # ADR 0107: every company this node serves has its own journal; the
            # read socket routes by company and keeps the launch company's
            # original request shapes for readers that name none.
            self.registry = NodeAuthorityRegistry(root, self.node,records_factory=self.node_factory)
            if publisher_uid is not None:
                from .node_wake import NodeWakeEvent, NodeWakeService
                self.wake = NodeWakeEvent()
                self.wake_config = {'socket': wake_socket, 'server_uid': os.geteuid()}
                self._serve(self.wake_config['socket'], NodeWakeService(self.wake, publisher_uid=publisher_uid), group)
            # Every history page reads a login here twice (the edge, then the content service), so the
            # reads overlap on a pool. The stores and the registry lock each read; the metric counters are lossy.
            reads = NodeAuthorityReadService if part is None else part.read_service
            self._serve(self.login_config['socket'], reads(self.registry,
                reader_uids=frozenset({os.geteuid(), *readers})), group, threads=8)
            dispatch_root = root / 'dispatch'
            dispatch_root.mkdir(mode=0o700, exist_ok=True)
            dispatch = NodeDispatchService if part is None else part.dispatch_service(activity_profile)
            self.dispatch = dispatch(dispatch_root, node_path=self.login_config['socket'],
                binding=binding, node_uid=os.geteuid(), controller_uid=os.geteuid(),
                reader_uids=frozenset(readers), placements=placements, ceiling=operations,
                records=self.node_factory.open_backend(concurrent=True))
            self.dispatch.feed = self.feed
            if part is not None:
                self.added = part.world_services(self)
                self.added.start(root, sockets, group, activity_profile)
            # ADR 0281: checks overlap on a pool, at most one thread for each node connection slot.
            budget = getattr(self.node_factory, 'budget', None)
            threads = min(DISPATCH_THREADS, DISPATCH_THREADS if budget is None else budget.slots)
            self._serve(self.dispatch_config['socket'], self.dispatch, group, threads=threads if threads > 1 else None)
            # The feed has its own socket and thread, so that a poll never waits behind checks.
            self.changes_config = {**self.login_config, 'socket': changes_socket}
            self._serve(self.changes_config['socket'], DispatchChangesService(
                self.feed, reader_uids=frozenset({os.geteuid(), *readers})), group)
            # ADR 0282 decision 4: callers keep check results only when the node switch is on.
            if dispatch_copies is True:
                self.dispatch_config['changes'] = {'socket': self.changes_config['socket']}
            self.client = configured_dispatch_client(self.dispatch_config)
            self.source = NodeWorldSource(self.login_config)
        except Exception:
            self.close()
            raise

    def add_tenant(self, binding):
        """Open or create one more company's journal on this node."""
        return self.registry.add(binding)

    def _serve(self, path, core, group, *, threads=None):
        server = serve(path, core, group, threads=threads)
        thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .1}, daemon=True)
        thread.start()
        self.servers.append((server, thread))

    def model_policy(self, grant):
        """ADR 0107: a run's model policy reads the node under the binding its
        dispatch grant carries, which the dispatch service took from the node."""
        from .node_authority_runtime import company_binding
        owner = grant.get('owner') if isinstance(grant, dict) else None
        tenant = owner.get('tenant') if isinstance(owner, dict) else None
        binding = company_binding(NodeAuthorityBinding(**self.login_config['binding']), grant.get('node_binding'),
                                  tenant, 'Node model assignment conflicts.')
        named = binding.tenant != self.login_config['binding']['tenant']
        return {**deepcopy(self.login_config), 'binding': asdict(binding), 'ceiling': ['model:respond'],
                **({'named': True} if named else {})}

    def effect_config(self, config):
        result = deepcopy(config)
        result.pop('database', None)
        result.pop('public_key', None)
        result.update(node_sessions=deepcopy(self.login_config), node_dispatch=deepcopy(self.dispatch_config))
        if result['role'] == 'content':
            delivery = result['effects']['delivery']
            delivery.pop('restriction_revision', None)
            delivery.pop('policy_revisions', None)
            delivery['node_policy'] = {**deepcopy(self.login_config), 'ceiling': ['conversation:deliver']}
        return result

    def close(self):
        client = getattr(self, 'client', None)
        if client is not None:
            client.close()
        for server, thread in reversed(self.servers):
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()
        self.servers.clear()
        if getattr(self, 'added', None) is not None:
            self.added.close()
        if self.dispatch is not None:
            self.dispatch.close()
        if self.registry is not None:
            self.registry.close()
        if self.node is not None:
            self.node.close()
        if self.node_factory is not None:
            self.node_factory.close()
            self.node_factory = None
