"""The window audit store of the open edition (docs/editions.md amendment of 2026-11-23).

`SinkWindowStore` keeps the checks of the PostgreSQL window audit store (ADR 0121) in memory, sends each window event
to the edition's `AuditSink` and keeps no window record.
docs/editions.md: this store is open. The
in-memory checks of the former base class `MemoryWindows` are this store's own.
These are application guards, not a security boundary. This module does not cover the window records of an
extension.
"""
from copy import deepcopy
from pathlib import Path
import threading

from .edition import audit_accepted
from .errors import ProviderDenied
from .hostname_policy_binding import (
    HostnamePolicyBindingError, _checked_binding, _owner as _binding_owner, _uuid as _binding_uuid,
)


class SinkWindowStore:
    """The window audit store of the open edition (docs/editions.md amendment of 2026-11-23), with the interface and
    exceptions of a window audit store that keeps records. It keeps no window record and has no archive.

    In the supervisor (the parent), each reservation, activation, renewal, succession and end keeps the checks of
    the PostgreSQL window audit store (ADR 0121) in memory and calls the edition's `AuditSink` before the window
    state changes; a sink failure refuses, so a failed reservation still stops a start. A reservation calls the sink before the window
    exists and before its binding is installed. The binding store's `binding_windows` row is unique and never purged,
    so the binding refuses a replayed window. In a generation child, `consume` reads the exact binding in the state
    database again (`HostnamePolicyBindingStore.require`), so an absent, fenced, rebound or expired window still
    refuses at once; the count is kept in memory and its totals go to the sink at `close`.
    The open AuditSink is `NullAudit`: it keeps no record and is not a control. These are application guards."""

    def __init__(self, path, *, sink, bindings, clock=None, window_capacity=None):
        import time as _time
        from .hostname_window_contract import MAX_WINDOWS
        if not callable(sink) or not callable(bindings):
            raise ProviderDenied('A sink window store needs the audit sink and the binding store.')
        self.path, self.sink, self._open_bindings, self.bindings = Path(path), sink, bindings, None
        self.clock = clock or _time.time
        self.window_capacity = MAX_WINDOWS if window_capacity is None else window_capacity
        self.lock = threading.RLock()
        self.rows, self.successions, self.counts = {}, {}, {}

    def _send(self, action, fields):
        """One window event to the sink; any failure or another answer refuses."""
        _, denied = self._errors()
        request = {'action': 'hostname-window-' + action, **fields}
        try:
            answer = self.sink(request)
        except Exception as exc:
            raise denied('Hostname window audit sink unavailable.') from exc
        if (type(answer) is not str or not answer) if action == 'reserve' else not audit_accepted(answer):
            raise denied('Hostname window audit sink unavailable.')
        return answer

    def _event(self, row):
        return {'event': row['window'], 'tenant': row['tenant'], 'subject': row['subject'],
                'workspace': row['workspace'], 'generation': row['generation']}

    def _record(self, kind, row, **fields):
        self._send(kind.replace('_', '-'), {**self._event(row), **fields})

    def reserve(self, policy, *, owner, generation, window, expires_at, now):
        error, denied = self._errors()
        identity = self._identity(owner, generation, policy, window, expires_at)
        if type(now) is not int or identity[6] <= now:
            raise denied('Expired window audit reservation denied.')
        with self.lock:
            row = self.rows.get(identity[5])
            if row is not None:
                if (self._key(row) != identity[:5] or row['expires_at'] != identity[6]
                        or row['state'] not in {'reserved', 'active'}
                        or row['state'] == 'reserved' and (row['binding_digest'], row['dns_used'],
                                                           row['connection_used']) != (None, 0, 0)):
                    raise error('Conflicting hostname window audit reservation.')
                return {'reserved': True, 'duplicate': True, 'state': row['state'], 'window': identity[5]}
            if len(self.rows) >= self.window_capacity:
                raise denied('Hostname window audit capacity unavailable.')
            row = dict(
                zip(('tenant', 'subject', 'workspace', 'generation', 'policy_digest'), identity[:5], strict=True),
                       window=identity[5], expires_at=identity[6], binding_digest=None, dns_used=0,
                       connection_used=0, state='reserved')
            self._send('reserve', {**self._event(row), 'policy_digest': row['policy_digest'],
                                   'expires_at': row['expires_at']})
            self.rows[identity[5]] = row
            return {'reserved': True, 'duplicate': False, 'state': 'reserved', 'window': identity[5]}

    @staticmethod
    def _errors():
        from .hostname_window_contract import HostnameWindowAuditDenied, HostnameWindowError
        return HostnameWindowError, HostnameWindowAuditDenied

    def _identity(self, owner, generation, policy, window, expires_at):
        from .hostname_window_contract import window_identity
        return window_identity(owner, generation, policy, window, expires_at)

    def _end(self, row, outcome):
        """End one window: its terminal event goes to the audit sink, and it leaves memory."""
        self._record('terminal_window', row, window=row['window'], outcome=outcome, policy_digest=row['policy_digest'],
                     binding_digest=row['binding_digest'], expires_at=row['expires_at'],
                     finished_at=int(self.clock()), dns_used=row['dns_used'], connection_used=row['connection_used'])
        self.rows.pop(row['window'], None)

    @staticmethod
    def _key(row):
        return (row['tenant'], row['subject'], row['workspace'], row['generation'], row['policy_digest'])

    @staticmethod
    def _bound(policy, binding):
        from .hostname_window_contract import _policy_digest
        exact = deepcopy(binding)
        exact.pop('duplicate', None)
        body = _checked_binding(exact)
        owner = body['owner']
        return exact, body, (owner['tenant'], owner['subject'], owner['workspace'], body['generation'],
                             _policy_digest(policy))

    def activate(self, policy, binding):
        error, denied = self._errors()
        _, body, expected = self._bound(policy, binding)
        with self.lock:
            row = self.rows.get(body['window'])
            if (row is None or self._key(row) != expected or row['expires_at'] != body['expires_at']
                    or row['state'] not in {'reserved', 'active'}):
                raise denied('Hostname window audit reservation unavailable.')
            if row['state'] == 'active':
                if row['binding_digest'] != binding['binding_digest']:
                    raise error('Conflicting hostname window audit activation.')
                return {'active': True, 'duplicate': True, 'window': body['window']}
            row.update(binding_digest=binding['binding_digest'], state='active')
            self._record('activate', row, binding_digest=row['binding_digest'])
            return {'active': True, 'duplicate': False, 'window': body['window']}

    def renew(self, policy, binding):
        _, denied = self._errors()
        exact, body, expected = self._bound(policy, binding)
        with self.lock:
            row = self.rows.get(body['window'])
            if (row is None or self._key(row) != expected or row['state'] != 'active'
                    or body['expires_at'] < row['expires_at']):
                raise denied('Hostname window audit renewal unavailable.')
            row.update(binding_digest=exact['binding_digest'], expires_at=body['expires_at'])
            self._record('renew', row, binding_digest=row['binding_digest'], expires_at=row['expires_at'])
            return {'renewed': True, 'window': body['window'], 'expires_at': body['expires_at']}

    def succeed(self, predecessor_policy, policy, *, owner, generation, predecessor, successor, now):
        """ADR 0121: `successor` succeeds `predecessor` in the same generation under a pure widening; both stay
        active, and the succession goes to the audit sink once."""
        from .hostname_window_contract import _policy_digest
        error, denied = self._errors()
        owner = _binding_owner(owner)
        predecessor, successor = _binding_uuid(predecessor, 'access window'), _binding_uuid(successor, 'access window')
        before, after = _policy_digest(predecessor_policy), _policy_digest(policy)
        identity = (owner['tenant'], owner['subject'], owner['workspace'], generation)
        with self.lock:
            old, new = self.rows.get(predecessor), self.rows.get(successor)
            if (predecessor == successor or before == after or type(now) is not int
                    or old is None or self._key(old) != identity + (before,) or old['state'] != 'active'
                    or new is None or self._key(new) != identity + (after,) or new['state'] != 'active'):
                raise denied('Hostname window succession unavailable.')
            prior = self.successions.get(successor)
            if prior is not None:
                if prior != predecessor:
                    raise error('Conflicting hostname window succession.')
                return {'succeeded': True, 'duplicate': True, 'window': successor}
            self._record('succession', new, successor=successor, predecessor=predecessor,
                         predecessor_policy_digest=before, successor_policy_digest=after, succeeded_at=now)
            self.successions[successor] = predecessor
            return {'succeeded': True, 'duplicate': False, 'window': successor}

    def finish(self, *, owner, generation, window, outcome):
        from .hostname_window_contract import TERMINAL_OUTCOMES
        error, denied = self._errors()
        owner = _binding_owner(owner)
        window = _binding_uuid(window, 'access window')
        if outcome not in TERMINAL_OUTCOMES:
            raise error('Invalid hostname window outcome.')
        with self.lock:
            row = self.rows.get(window)
            if row is None:
                raise denied('Hostname window audit reservation unavailable.')
            if (row['tenant'], row['subject'], row['workspace'], row['generation']) != (
                    owner['tenant'], owner['subject'], owner['workspace'], generation):
                raise denied('Hostname window audit reservation unavailable.')
            self._end(row, outcome)
            return {'terminal': True, 'duplicate': False, 'outcome': outcome}

    def fence(self, *, owner, generation):
        owner = _binding_owner(owner)
        with self.lock:
            rows = [row for row in self.rows.values()
                    if (row['tenant'], row['subject'], row['workspace'], row['generation']) == (
                        owner['tenant'], owner['subject'], owner['workspace'], generation)]
            for row in rows:
                self._end(row, 'fenced')
            return {'fenced': True, 'windows': len(rows)}

    def consume(self, policy, *, owner, generation, window, kind, now):
        """An allowed DNS answer or connection needs the exact current binding of its window; the count is
        diagnostics and does not refuse."""
        from .hostname_window_contract import _policy_digest
        error, denied = self._errors()
        owner = _binding_owner(owner)
        window = _binding_uuid(window, 'access window')
        _policy_digest(policy)
        if kind not in {'dns', 'connection'}:
            raise error('Invalid hostname audit decision kind.')
        with self.lock:
            try:
                if self.bindings is None:
                    self.bindings = self._open_bindings()
                self.bindings.require(policy, owner=owner, generation=generation, window=window, now=now)
            except (HostnamePolicyBindingError, ProviderDenied, ValueError, TypeError, KeyError) as exc:
                raise denied(f'Hostname {kind} audit capacity unavailable.') from exc
            counted = self.counts.setdefault(window, dict(owner, generation=generation, dns_used=0, connection_used=0))
            field = 'dns_used' if kind == 'dns' else 'connection_used'
            counted[field] += 1
            return {'reserved': True, 'kind': kind, 'used': counted[field]}

    def close(self):
        """The totals of this process's counted windows go to the sink; the binding store closes."""
        with self.lock:
            try:
                for window, counted in self.counts.items():
                    self._send('total', {'event': window, **counted})
                self.counts.clear()
            finally:
                bindings, self.bindings = self.bindings, None
                if bindings is not None:
                    bindings.close()
