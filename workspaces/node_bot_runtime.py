"""Trusted host adapters for a single shared node dispatch record."""
from .identifiers import json_copy
from dataclasses import asdict
import time
import math

from .admission_owner import owner_checked
from .bot_dispatch import grant_binding_fields, grant_checked
from .conversation_node_authority import NodeConversationAuthority
from .firecracker import ProviderDenied
from .model_session import ModelSession
from .node_authority import _closed
from .node_authority_runtime import company_binding
from .node_dispatch import checked_claim


class NodeBotRun:
    def __init__(self, claim, *, client, current, wall=time.time):
        if not callable(current) or not callable(wall):
            raise ProviderDenied('Trusted placement check required.')
        self.claim, self.client, self.current = checked_claim(claim), client, current
        self.grant, self.deadline, self.retired = None, None, False
        self.wall = wall

    def _placement(self):
        if self.retired or self.current(json_copy(self.claim)) is not True:
            raise ProviderDenied('Bot host placement unavailable.')

    def _accept(self, grant):
        grant_checked(grant)
        now = self.wall()
        if (type(now) not in (float, int) or not math.isfinite(now)
                or now + .5 >= grant['expires_at'] or grant['issued_at'] > now + .25):
            raise ProviderDenied('Node run reply expired or clock unavailable.')
        expected = dict(owner=self.claim['owner'], generation=self.claim['generation'],
                        run=self.claim['slot'], **self.claim['context'])
        company_binding(self.client.binding, grant['node_binding'], self.claim['owner']['tenant'],
                        'Node run admission changed.')
        if (grant['schema'] != 2
                or any(grant[key] != value for key, value in expected.items())
                or grant['run_deadline'] != self.deadline
                or (self.grant is not None and any(grant[key] != self.grant[key]
                                                  for key in grant_binding_fields(self.grant)))):
            raise ProviderDenied('Node run admission changed.')
        self.grant = json_copy(grant)
        return json_copy(grant)

    def publish(self, *, run_deadline=None):
        self._placement()
        if self.grant is None:
            if self.deadline is None:
                self.deadline = run_deadline
            elif run_deadline is not None and run_deadline != self.deadline:
                raise ProviderDenied('Node run deadline changed.')
            request = {'action': 'admit', 'claim': self.claim, 'run_deadline': self.deadline}
        else:
            if run_deadline is not None and run_deadline != self.deadline:
                raise ProviderDenied('Node run deadline changed.')
            request = {'action': 'renew', 'run': self.grant['run'], 'sequence': self.grant['sequence']}
        result = self.client.call(request)
        self._placement()
        return self._accept(result)

    def authorize(self):
        # The dispatch check only reads, so one placement check after it decides whether its grant
        # is used. A publish, which writes, keeps its check before and after the call.
        if self.retired or self.grant is None:
            raise ProviderDenied('Node run not admitted.' if not self.retired else 'Bot host placement unavailable.')
        result = self.client.check(self.claim['slot'])
        self._placement()
        return self._accept(result)

    def retire(self):
        self.retired = True
        return self.client.call({'action': 'retire', 'run': self.claim['slot']})


class NodeEffectConsumer(NodeConversationAuthority):
    # The consumer roles of this class. An extension's subclass serves the further role that it gives (docs/editions.md,
    # ``workspaces.bot_authority_service.role_classes``).
    ROLES = frozenset({'content'})

    def __init__(self, login_config, *, client, role, placement, wall=time.time):
        super().__init__(login_config)
        if role not in self.ROLES or self.binding != client.binding or not callable(wall):
            raise ProviderDenied('Node effect assignment conflicts.')
        self.dispatch, self.role, self.placement, self.wall = client, role, json_copy(placement), wall

    def _node_read(self, key, read):
        """ADR 0282 amendment of 2026-11-12 (decision F): a login or owner read of the node authority,
        kept by the dispatch change feed until a change names the node, and not used within a second of
        its login's or its document's end. With no feed, or a feed that is not fresh, each call reads."""
        copy = getattr(self.dispatch, 'copy', None)
        if copy is None:
            return read()
        copy.start()
        kept = copy.node_lookup(key)
        if kept is not None:
            return kept
        mark = copy.mark()
        current = read()
        copy.node_keep(key, current, mark,
                       min(current['session']['expires_at_ms'], current['applied']['expires_at_ms']) / 1000)
        return current

    def _resolve(self, digest, binding=None):
        return self._node_read(('login', digest, binding), lambda: super(NodeEffectConsumer, self)._resolve(digest, binding))

    def _owner_current(self, owner):
        return self._node_read(('owner', owner_checked(owner)), lambda: super(NodeEffectConsumer, self)._owner_current(owner))

    def live_message(self, message):
        """Whether a run for this message still holds the shared dispatch record."""
        return self.dispatch.live(message)

    def read_dispatch(self, run):
        grant = self.dispatch.check(run)
        if grant['consumers'][self.role] != self.placement:
            raise ProviderDenied('Node effect placement changed.')
        return grant

    def timezone(self, digest):
        return self._resolve(digest)['session'].get('timezone')


class NodeEffectAuthority:
    """Effect service facade; it has no publication or local grant database."""
    def __init__(self, consumer, *, publisher_uid, controller_uid, reader_uid):
        values = (publisher_uid, controller_uid, reader_uid)
        if (not isinstance(consumer, NodeEffectConsumer) or len(set(values)) != 3
                or any(type(uid) is not int or uid < 0 for uid in values)):
            raise ProviderDenied('Separate effect service identities required.')
        self.consumer = consumer
        self.publisher_uid, self.controller_uid, self.reader_uid = values

    def dispatch_record(self, run):
        return {'payload': self.consumer.read_dispatch(run)}

    def checked_dispatch(self, run):
        """The run's current reference and its grant, from one dispatch read: a check of a fresh reference would
        only read the same record again."""
        grant = self.consumer.read_dispatch(run)
        return {'payload': json_copy(grant)}, grant

    def handle(self, request, uid):
        if type(uid) is not int or uid not in (self.controller_uid, self.reader_uid):
            raise ProviderDenied('Node effect reader denied.')
        _closed(request, {'action', 'run'})
        if request['action'] != 'check':
            raise ProviderDenied('Node effect operation denied.')
        return self.consumer.read_dispatch(request['run'])


class NodeModelSession(ModelSession):
    """The model channel: each admission read is the shared node dispatch check."""
    def __init__(self, binding, targets, call, *, dispatch, **kwargs):
        if binding.get('schema') != 2 or not isinstance(binding.get('owner'), dict):
            raise ProviderDenied('Node model dispatch assignment required.')
        company_binding(dispatch.binding, binding.get('node_binding'), binding['owner'].get('tenant'),
                        'Node model dispatch assignment required.')
        self.dispatch = dispatch
        super().__init__(binding, targets, call, **kwargs)

    def _authorize_once(self):
        from .node_authority_runtime import held
        grant = held(lambda: self.dispatch.check(self.binding['run']))
        if any(grant[key] != self.binding[key] for key in grant_binding_fields(self.binding)):
            raise ProviderDenied('Model admission binding changed.')
        return grant


def configured_dispatch_client(value):
    from .node_authority import NodeAuthorityBinding
    from .node_dispatch import NodeDispatchClient
    try:
        _closed(value, {'socket', 'binding', 'server_uid'} | ({'changes'} if 'changes' in value else set()))
        _closed(value['binding'], {'node', 'tenant', 'tenant_epoch'})
        changes = value.get('changes')
        if changes is not None:
            _closed(changes, {'socket'})
        return NodeDispatchClient(value['socket'], binding=NodeAuthorityBinding(**value['binding']),
                                  server_uid=value['server_uid'], changes=None if changes is None else changes['socket'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderDenied('Invalid node dispatch configuration.') from exc


def configured_model_session(config, call, **options):
    """Node dispatch is the only model admission; an internal change removed the legacy selection."""
    if 'node_dispatch' not in config:
        raise ProviderDenied('Shared dispatch endpoint required for node admission.')
    from .model_node_policy import configured_node_policy
    dispatch = configured_dispatch_client(config['node_dispatch'])
    policy = configured_node_policy(config)
    if policy is None or policy.named != (policy.binding.tenant != dispatch.binding.tenant):
        raise ProviderDenied('Node model policy and dispatch assignments conflict.')
    company_binding(dispatch.binding, asdict(policy.binding), policy.binding.tenant,
                    'Node model policy and dispatch assignments conflict.')
    return NodeModelSession(config['binding'], config['targets'], call, dispatch=dispatch, **options)


def configured_effect_authority(config, consumer_class=NodeEffectConsumer):
    if 'database' in config or 'public_key' in config:
        raise ProviderDenied('Node effects cannot use legacy publication storage.')
    try:
        dispatch = configured_dispatch_client(config['node_dispatch'])
        consumer = consumer_class(config['node_sessions'], client=dispatch,
            role=config['role'], placement={'id': config['consumer_id'], 'incarnation': config['incarnation']})
        if config['role'] == 'content':
            from .content_node_policy import NodeContentPolicyAdapter
            policy = NodeContentPolicyAdapter(config['effects']['delivery']['node_policy'])
            if (policy.binding != consumer.binding or policy.path != consumer.path
                    or policy.server_uid != consumer.server_uid):
                raise ProviderDenied('Node content policy and login assignments conflict.')
        return NodeEffectAuthority(consumer, publisher_uid=config['publisher_uid'],
            controller_uid=config['controller_uid'], reader_uid=config['reader_uid'])
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderDenied('Invalid node effect configuration.') from exc
