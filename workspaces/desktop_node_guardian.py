"""Shared-node guardian behavior, retaining independent channel deadlines."""
from copy import deepcopy
import math
import time

from .service_rpc import rpc
from .firecracker import ProviderDenied


def channel_records():
    """The record composer of the computer records that a provider and its guardian reserve (a guardian's network
    hold, fence and window, the desktop channel renewal, a provider's disk grow, and a browser console's preflight
    and command): None in an open tree, whose sink (NullAudit) takes the outcome fields and records nothing; in a
    commercial tree the named part of the launch records (``scripts.desktop_runtime.launch_records``), and a missing
    or malformed part refuses (``EditionRefused``). The tree decides, not the environment. A guardian and a
    console resolve it when they start and a disk grow before its intent, before any effect. This composes no authority: the reservation before each effect stays
    with the caller."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from .extensions import provided
    records = provided('launch_event_records', {'DEZK_EDITION': COMMERCIAL})
    # A commercial tree also refuses a part without a callable composer, so a missing composer never reads as the
    # open tree.
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records


def channel_record(records, kind, fields):
    """The reservation metadata of ``kind`` from its outcome ``fields``: the fields in an open tree, and the record
    that the composer ``records`` of :func:`channel_records` composes in a commercial tree. The tree decides, not the
    composer: a commercial tree never sends the bare fields, and refuses (``EditionRefused``) without a composer."""
    from .edition import EditionRefused, open_tree
    if open_tree():
        return dict(fields)
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records.launch_record(kind, fields)


class NodeDesktopGuardian:
    def node_generation_deadline(self):
        previous_deadline = getattr(self, '_node_generation_deadline', None)
        authority = self.authority.authority(self.state['owner']['tenant'])
        if previous_deadline is not None and time.monotonic() >= previous_deadline:
            raise ProviderDenied('Node generation expired during authority lookup.')
        expiry = authority['lease_expires_at']
        deadline = time.monotonic() + expiry - time.time()
        previous = getattr(self, '_node_generation_expiry', None)
        if previous == expiry:
            deadline = min(deadline, self._node_generation_deadline)
        self._node_generation_expiry, self._node_generation_deadline = expiry, deadline
        return deadline

    def node_close_viewer(self):
        viewer = self.node_viewer
        if viewer is not None:
            self.closed_channel = {'owner': self.state['owner'], 'generation': self.state['generation'],
                'slot': viewer['slot'], 'kind': 'desktop', 'scope': 'channel', 'fenced': True}
        self.window = self.mode = self.route = None
        self.window_deadline = None
        self.node_viewer = None
        self.deadline = self._node_generation_deadline

    def node_watchdog(self):
        if self.fenced:
            return
        # An expired generation cannot be revived by a subsequent read.
        if time.monotonic() >= self._node_generation_deadline:
            self.fence()
            return
        try:
            deadline = self.node_generation_deadline()
            if self.window is not None or self.mode == 'held':
                self.current()
            if self.mode == 'user-interactive':
                if time.monotonic() >= self.deadline:
                    self.node_close_viewer()
                elif self.node_viewer is not None:
                    try:
                        self.authority.reader.checked(self.node_viewer['binding'])
                    except ProviderDenied:
                        self.node_close_viewer()
            elif self.mode in ('automated', 'held'):
                self.deadline = min(deadline, self.window_deadline)
                if time.monotonic() >= self.deadline:
                    self.fence()
            else:
                self.deadline = deadline
            self.preboot_deadline = deadline
        except Exception as exc:
            if getattr(exc, 'retryable', False) is True:
                # A complete replacement is being enforced. No old view can
                # authorize effects, and the original monotonic cap still runs.
                if time.monotonic() >= self._node_generation_deadline:
                    self.fence()
                return
            self._fence_for('node-authority', exc)

    def renew_node_desktop(self, request):
        from .desktop_authority import uuid_checked
        expected = {'action', 'owner', 'generation', 'window', 'attachment', 'binding',
                    'slot', 'sequence', 'session_limit', 'idle_deadline'}
        if (set(request) != expected or self.mode != 'user-interactive' or self.window is None
                or request['owner'] != self.state['owner']
                or request['generation'] != self.state['generation'] or request['window'] != self.window
                or request['binding'].get('owner') != self.state['owner']):
            raise ProviderDenied('Node desktop renewal binding conflicts.')
        for field in ('attachment', 'slot'):
            uuid_checked(request[field])
        if type(request['sequence']) is not int or request['sequence'] < 1:
            raise ProviderDenied('Node desktop renewal sequence invalid.')
        for field in ('session_limit', 'idle_deadline'):
            if type(request[field]) not in (int, float) or not math.isfinite(request[field]):
                raise ProviderDenied('Node desktop renewal deadline invalid.')
        if request['idle_deadline'] > time.time() + 300.25:
            raise ProviderDenied('Node desktop renewal exceeds input idle limit.')
        previous = self.node_viewer
        if previous is not None:
            if request == previous:
                self.authority.reader.checked(request['binding'])
                return {'sequence': request['sequence'], 'deadline': self.deadline}
            if (any(request[key] != previous[key] for key in ('owner', 'generation', 'window', 'attachment', 'slot', 'session_limit'))
                    or request['sequence'] != previous['sequence'] + 1
                    or any(request['binding'].get(key) != previous['binding'].get(key)
                           for key in ('owner', 'session_digest', 'epoch', 'csrf', 'policy_revisions', '_revision'))):
                raise ProviderDenied('Node desktop renewal identity changed.')
        elif request['sequence'] != 1 or request['session_limit'] > time.time() + 1800:
            raise ProviderDenied('Node desktop renewal admission invalid.')
        if time.monotonic() >= self.deadline:
            raise ProviderDenied('Node desktop renewal cannot revive an expired viewer.')
        current = self.authority.reader.checked(request['binding'])
        expiry = min(time.time() + 30, current['deadline'], request['binding']['deadline'],
                     request['session_limit'], request['idle_deadline'])
        deadline = min(self.node_generation_deadline(), time.monotonic() + expiry - time.time() - .25)
        if deadline <= time.monotonic():
            raise ProviderDenied('Node desktop renewal expired.')
        fields = {'owner': self.state['owner'], 'generation': self.state['generation'], 'window': self.window,
                  'attachment': request['attachment'], 'sequence': request['sequence'], 'expires_at': expiry}
        # The composer that the guardian resolved when it started (``records``), else resolved here.
        records = vars(self)['records'] if 'records' in vars(self) else channel_records()
        event = rpc(self.audit, {'action': 'reserve', 'metadata': channel_record(
            records, 'desktop-channel-renewal', fields)})
        try:
            self.current()
            final_authority = self.authority.reader.checked(request['binding'])
            if self.fenced or time.monotonic() >= min(self.deadline, deadline):
                raise ProviderDenied('Desktop retired during node renewal.')
            self.deadline = deadline
            self.node_viewer = deepcopy(request)
            rpc(self.audit, {'action': 'annotate', 'event': event,
                            'metadata': {'observed': 'viewer-deadline-installed', 'deadline': deadline,
                                         'node_revision': final_authority['node_revision']}})
            rpc(self.audit, {'action': 'finish', 'event': event, 'outcome': 'created'})
            return {'sequence': request['sequence'], 'deadline': deadline}
        except BaseException:
            self.node_close_viewer()
            raise
