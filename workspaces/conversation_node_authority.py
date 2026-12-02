"""Shared node login application guard; no retained consumer session copy."""
from contextlib import contextmanager
from .identifiers import json_copy
from dataclasses import asdict
import hashlib
from pathlib import Path
import threading
import time

from .admission_owner import owner_checked
from .firecracker import ProviderDenied
from .node_authority import NodeAuthorityBinding, _closed, _digest, _integer, unsupported_destinations
from .node_authority_runtime import REQUEST_FRESHNESS_WAIT_SECONDS, company_binding, held, read_node_authority, read_node_login

# ADR 0249 amendment: how long one content request reuses its node read.
REQUEST_READ_SECONDS = 1.0


class NodeConversationAuthority:
    node_sessions = True
    REFERENCE_FIELDS = {'kind', 'binding', 'owner', 'session_digest', 'session_epoch',
                        'permission_revision', 'expires_at_ms'}

    def __init__(self, config):
        try:
            _closed(config, {'socket', 'binding', 'server_uid'})
            _closed(config['binding'], {'node', 'tenant', 'tenant_epoch'})
            if (type(config['socket']) is not str or '\x00' in config['socket']
                    or not Path(config['socket']).is_absolute()
                    or type(config['server_uid']) is not int or config['server_uid'] < 0):
                raise ValueError
            self.binding = NodeAuthorityBinding(**config['binding'])
            self.path, self.server_uid = config['socket'], config['server_uid']
        except (ValueError, TypeError, KeyError) as exc:
            raise ProviderDenied('Invalid node login configuration.') from exc
        self._request = threading.local()

    @contextmanager
    def request_scope(self):
        """ADR 0249 amendment: the checks of one content request reuse its node read for at
        most ``REQUEST_READ_SECONDS``; a later check reads again. Nothing is kept after the request."""
        if getattr(self._request, 'reads', None) is not None:
            yield
            return
        self._request.reads = {}
        try:
            with self.owner_scope():
                yield
        finally:
            self._request.reads = None

    @contextmanager
    def owner_scope(self):
        """ADR 0249 note of 2026-11-12: one content request or one effect reuses its read of an
        owner's node policy for at most ``REQUEST_READ_SECONDS``. Nothing is kept after it."""
        if getattr(self._request, 'owners', None) is not None:
            yield
            return
        self._request.owners = {}
        try:
            yield
        finally:
            self._request.owners = None

    def _resolve(self, digest, binding=None):
        """ADR 0107: without a binding, the login resolves in exactly one of
        the node's companies; with one, only in that company's journal."""
        # A request that meets the install of a changed document waits for it, as the
        # owner policy read below does; a final refusal (a revoked login) is raised at once.
        reads = getattr(self._request, 'reads', None)
        if reads is not None and binding is not None:
            kept = reads.get((digest, binding))
            if kept is not None and time.monotonic() - kept[0] < REQUEST_READ_SECONDS:
                return kept[1]
        started = time.monotonic()
        if binding is None:
            current = held(lambda: read_node_login(self.path, launch=self.binding,
                server_uid=self.server_uid, session_digest=digest), wait=REQUEST_FRESHNESS_WAIT_SECONDS)
        else:
            current = held(lambda: read_node_authority(self.path, binding=binding, server_uid=self.server_uid,
                session_digest=digest, named=binding.tenant != self.binding.tenant),
                wait=REQUEST_FRESHNESS_WAIT_SECONDS)
        policy = current['policy']
        if (unsupported_destinations(policy['destinations']) or policy['obligations'] or policy['resource_ceilings']
                or 'conversation:access' not in policy['operations']):
            raise ProviderDenied('Node private content permission unavailable.')
        if reads is not None:
            reads[(digest, NodeAuthorityBinding(**current['applied']['binding']))] = (started, current)
        return current

    def lookup(self, cookie):
        if type(cookie) is not str or not cookie or len(cookie) > 4096:
            raise ProviderDenied('Content authentication required.')
        return self.session(hashlib.sha256(cookie.encode()).hexdigest())

    def _owner_policy(self, owner):
        key, owners = owner_checked(owner), getattr(self._request, 'owners', None)
        if owners is not None:
            kept = owners.get(key)
            if kept is not None and time.monotonic() - kept[0] < REQUEST_READ_SECONDS:
                return kept[1]
        started = time.monotonic()
        policy = self._owner_current(owner)['policy']
        if owners is not None:
            owners[key] = (started, policy)  # A denied or held read is never kept.
        return policy

    def _owner_current(self, owner):
        """One read of the owner's node record, checked for the content permission."""
        from .node_authority_runtime import current_company_binding, read_node_owner, held
        binding = current_company_binding(self.path, launch=self.binding,
            server_uid=self.server_uid, tenant=owner['tenant'])
        current = held(lambda: read_node_owner(self.path, binding=binding,
            server_uid=self.server_uid, owner=owner))
        if 'conversation:access' not in current['policy']['operations']:
            raise ProviderDenied('Current node skill permissions unavailable.')
        return current

    def skill_capabilities(self, owner):
        """Read current operations for the trusted owner, never from skill text."""
        return tuple(self._owner_policy(owner)['operations'])

    def hub_skills(self, owner):
        """ADR 0157 item 4: False while the owner's published policy turns Hermes
        hub skills off. A missing or conflicting read raises ProviderDenied."""
        return self._owner_policy(owner).get('hub_skills') is not False

    def hub_skill_install(self, owner):
        """True only while the owner's published policy turns guest hub
        search and install on. A missing or conflicting read raises ProviderDenied."""
        policy = self._owner_policy(owner)
        return policy.get('hub_skill_install') is True and policy.get('hub_skills') is not False

    def owner_policy(self, owner):
        """The owner's published node policy, as the content permission check read it. A missing or conflicting
        read raises ProviderDenied."""
        return self._owner_policy(owner)

    def session(self, digest):
        current = self._resolve(digest)
        session, binding = current['session'], current['applied']['binding']
        return {'payload': {
            'kind': 'node-content-session', 'binding': json_copy(binding),
            'owner': {'tenant': binding['tenant'], 'subject': session['subject'],
                      'workspace': session['workspace']},
            'session_digest': digest, 'session_epoch': session['session_epoch'],
            'permission_revision': session['permission_revision'],
            'expires_at_ms': min(session['expires_at_ms'], current['applied']['expires_at_ms']),
        }}

    def check(self, access):
        _closed(access, {'payload'})
        value = access['payload']
        _closed(value, self.REFERENCE_FIELDS)
        owner_checked(value['owner'])
        _digest(value['session_digest'])
        _integer(value['session_epoch'], 1)
        _integer(value['permission_revision'])
        _integer(value['expires_at_ms'], 1)
        binding = company_binding(self.binding, value['binding'], value['owner']['tenant'],
                                  'Content node reference unavailable.')
        if value['kind'] != 'node-content-session' or time.time_ns() // 1_000_000 >= value['expires_at_ms']:
            raise ProviderDenied('Content node reference unavailable.')
        current = self._resolve(value['session_digest'], binding)
        session, applied = current['session'], current['applied']
        deadline = min(value['expires_at_ms'], session['expires_at_ms'], applied['expires_at_ms'])
        if time.time_ns() // 1_000_000 >= deadline:
            raise ProviderDenied('Content node reference expired during lookup.')
        if (session['subject'] != value['owner']['subject']
                or session['workspace'] != value['owner']['workspace']
                or session['session_epoch'] != value['session_epoch']
                or session['permission_revision'] != value['permission_revision']):
            raise ProviderDenied('Content node reference conflicts with current login.')
        operations = current['policy']['operations']
        return {**json_copy(value), 'node_revision': applied['revision'],
            'expires_at': deadline / 1000,
            # The login's current published operations, from the same read as this check.
            'operations': sorted(operations),
            # ADR 0178: the company activity view, published only for its own capability.
            'activity_view': 'activity:read' in operations,
            # ADR 0195: Stop run, published only with the view and the PEOPLE capability.
            'activity_stop': {'activity:read', 'activity:stop'} <= set(operations),
            **({'csrf': session['csrf']} if 'csrf' in session else {})}

    def custody_access(self, content):
        self.check(content)
        return json_copy(content)

    def validate_custody_session(self, content, custody):
        self.check(content)
        if content != custody:
            raise ProviderDenied('Conflicting content and custody node references.')

    def authority(self, tenant):
        """The tenant's current node receipt in the legacy consumer's shape:
        the applied revision, the restriction mark and when it expires. A
        tenant-scoped reader judges the tenant's assignment by it where the
        legacy content consumer read its own applied snapshot; a lapse of
        published freshness is held within the reader's bound, not judged."""
        from .node_authority_runtime import current_company_binding, held, read_node_applied
        binding = current_company_binding(self.path, launch=self.binding, server_uid=self.server_uid,
                                          tenant=tenant, refusal='Node content tenant conflicts.')
        applied = held(lambda: read_node_applied(self.path, binding=binding, server_uid=self.server_uid,
                                                 named=binding.tenant != self.binding.tenant))
        return {'manifest_revision': applied['revision'],
                'restriction_hwm': applied['restriction_high_water'],
                'lease_expires_at': applied['expires_at_ms'] / 1000}

    def authorize(self, envelope, tenant, subject, action, conversation, message=None):
        value = self.check(envelope)
        if (value['owner']['tenant'] != tenant or value['owner']['subject'] != subject
                or action not in ('create', 'submit', 'history', 'feedback', 'rename')):
            raise ProviderDenied('Private content operation denied.')
        return True

    def close(self):
        pass
