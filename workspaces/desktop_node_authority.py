"""Current desktop login application guard over the shared node endpoint.

This module neither issues viewer tickets nor renews a generation.
"""
from copy import deepcopy
import hashlib
import time

from .conversation_node_authority import NodeConversationAuthority
from .desktop_authority import clock_drifted
from .firecracker import ProviderDenied
from .node_authority import _integer, unsupported_destinations
from .node_authority_runtime import current_company_binding, read_node_login, read_node_revocation


def current_node_read(read):
    """Wait briefly for complete installation; never return an old view."""
    until = time.monotonic() + .5
    while True:
        try:
            return read()
        except ProviderDenied as exc:
            if getattr(exc, 'retryable', False) is not True or time.monotonic() >= until:
                raise
            time.sleep(.02)


def node_package_installs(config, owner):
    """ADR 0157 item 3: False while the owner's published node policy carries
    `package_installs: false`, else True.

    The host reads the trusted owner's policy from the shared node when it
    configures a generation; the guest never names a tenant and receives only
    the resulting boolean. Every failure raises ProviderDenied, and the caller
    treats a failed read as packages off. This is an application convenience,
    not a control: host egress stays the boundary for fetched code.
    """
    from .node_authority_runtime import read_node_owner
    reader = NodeDesktopAuthority(config)
    binding = current_company_binding(reader.path, launch=reader.binding, server_uid=reader.server_uid,
                                      tenant=owner['tenant'], refusal='Node package policy unavailable.')
    value = current_node_read(lambda: read_node_owner(reader.path, binding=binding,
                                                      server_uid=reader.server_uid, owner=deepcopy(owner)))
    return value['policy'].get('package_installs') is not False


class NodeDesktopAuthority:
    """No session cache: the node remains the only policy/eligibility reader."""
    # Every check is a socket call: the gateway runs it off its event loop.
    blocking = True

    def __init__(self, config):
        # Reuse only the closed, host-owned endpoint configuration validator.
        endpoint = NodeConversationAuthority(config)
        self.binding, self.path, self.server_uid = endpoint.binding, endpoint.path, endpoint.server_uid

    def publish(self, record):
        raise ProviderDenied('Desktop authority is read from the shared node.')

    def revoke(self, digest):
        raise ProviderDenied('Desktop revocation must be applied at the shared node.')

    def confirm_revoke(self, digest, revision, tenant=None):
        """Confirm the source restriction reached the node before local channel
        cleanup. ADR 0107: ``tenant`` names the login's company; none is the
        launch company."""
        if (type(digest) is not str or len(digest) != 64
                or any(char not in '0123456789abcdef' for char in digest)):
            raise ProviderDenied('Invalid desktop session digest.')
        _integer(revision, 1)
        binding = current_company_binding(self.path, launch=self.binding, server_uid=self.server_uid,
                                          tenant=self.binding.tenant if tenant is None else tenant)
        # The caller allows twelve seconds for confirmation and retirement.
        # Retry pending revisions for eight seconds within that caller budget.
        # Every read still requires currently applied, unexpired authority.
        deadline = time.monotonic() + 8
        while True:
            try:
                read_node_revocation(self.path, binding=binding,
                                     server_uid=self.server_uid, session_digest=digest,
                                     restriction_revision=revision, named=binding != self.binding)
            except ProviderDenied as exc:
                if getattr(exc, 'retryable', False) is not True:
                    raise
            else:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderDenied('Node desktop revocation is not yet applied.')
            time.sleep(min(.1, remaining))

    def lookup(self, cookie):
        if type(cookie) is not str or not cookie or len(cookie) > 4096:
            raise ProviderDenied('Desktop authentication required.')
        return self.session(hashlib.sha256(cookie.encode()).hexdigest())

    def session(self, digest):
        # ADR 0107: the login resolves in exactly one of the node's companies.
        current = current_node_read(lambda: read_node_login(self.path, launch=self.binding,
            server_uid=self.server_uid, session_digest=digest))
        session, applied, policy = current['session'], current['applied'], current['policy']
        if (unsupported_destinations(policy['destinations']) or policy['obligations'] or policy['resource_ceilings']
                or 'desktop:window' not in policy['operations']):
            raise ProviderDenied('Node desktop permission unavailable.')
        csrf = session.get('csrf')
        if type(csrf) is not str or not csrf.isascii() or not 16 <= len(csrf) <= 256:
            raise ProviderDenied('Desktop login binding unavailable.')
        return {
            'owner': {'tenant': applied['binding']['tenant'], 'subject': session['subject'],
                      'workspace': session['workspace']},
            'session_digest': digest, 'epoch': session['session_epoch'],
            'policy_revisions': {'workspace': session['permission_revision']},
            'csrf': csrf, 'node_revision': applied['revision'],
            'deadline': min(session['expires_at_ms'], applied['expires_at_ms']) / 1000,
            # Identity version, not a publication sequence. A new node revision
            # can extend freshness without changing an already admitted login.
            '_revision': [session['session_epoch'], session['permission_revision'], csrf],
        }

    def checked(self, binding):
        if (not isinstance(binding, dict) or type(binding.get('deadline')) not in (int, float)
                or not time.time() < binding['deadline']):
            raise ProviderDenied('Desktop login expired.')
        current = self.session(binding.get('session_digest'))
        if any(binding.get(key) != current[key] for key in (
                'owner', 'session_digest', 'epoch', 'policy_revisions', 'csrf', '_revision')):
            raise ProviderDenied('Desktop login changed.')
        return deepcopy(current)

    def current(self, binding):
        try:
            self.checked(binding)
            return True
        except ProviderDenied:
            return False


class NodeGenerationAuthority:
    """Guardian reader; identifiers route a host process, not published grants."""
    def __init__(self, config, owner):
        self.reader = NodeDesktopAuthority(config['node_sessions'])
        self.owner = deepcopy(owner)
        self.consumer_id, self.incarnation = config['consumer_id'], config['incarnation']
        self.anchor = time.time(), time.monotonic(), time.clock_gettime(time.CLOCK_BOOTTIME)
        self.clock_failed = False

    def authority(self, tenant):
        from .node_authority_runtime import read_node_owner
        # Against the anchor taken at construction, as the retired consumer copy did: a
        # rolling anchor let many small clock steps accumulate undetected.
        if clock_drifted(self.anchor, time.time(), time.monotonic(), time.clock_gettime(time.CLOCK_BOOTTIME)):
            self.clock_failed = True
        if self.clock_failed:
            raise ProviderDenied('Node guardian clock uncertainty prevents authority use.')
        if tenant != self.owner['tenant']:
            raise ProviderDenied('Node generation owner conflicts.')
        # ADR 0107: the node answers from the owner's company journal.
        binding = current_company_binding(self.reader.path, launch=self.reader.binding,
                                          server_uid=self.reader.server_uid, tenant=tenant,
                                          refusal='Node generation owner conflicts.')
        value = current_node_read(lambda: read_node_owner(self.reader.path, binding=binding,
            server_uid=self.reader.server_uid, owner=self.owner))
        policy = value['policy']
        if (unsupported_destinations(policy['destinations']) or policy['obligations'] or policy['resource_ceilings']
                or not {'desktop:window', 'bot:dispatch'}.intersection(policy['operations'])):
            raise ProviderDenied('Node generation permission unavailable.')
        applied = value['applied']
        return {'manifest_revision': applied['revision'],
            'restriction_hwm': applied['restriction_high_water'],
            'lease_expires_at': min(applied['expires_at_ms'], value['session']['expires_at_ms']) / 1000}

    def close(self):
        pass
