"""Security records through the AuditSink of docs/editions.md decision 3.

Each caller of a security record writes through ``workspaces.edition.audit_sink``: an extension's audit
service at its socket, or the in-process ``NullAudit`` in an open tree, which keeps
no record (decision 5). This module holds no wire of its own; the sink holds it.
An answer of ``UNRECORDED`` lets an effect continue only in an open tree (``open_tree``); a tree with extensions refuses it.
The reservation rule is an application guard, not an audit control.
"""
from .firecracker import ProviderDenied


def accepted(answer):
    """Whether a sink answer to an append lets the effect continue: any answer of the audit service, or
    ``UNRECORDED`` only in an open tree. It never makes an unrecorded answer a record."""
    from .edition import UNRECORDED, open_tree
    return answer != UNRECORDED or open_tree()


class AuditSinkClient:
    """An emitter's side of the audit sink: reserve before a privileged effect,
    then record its outcome. A refused reservation is a ProviderDenied.
    Each request goes through the AuditSink of this tree (see the module text)."""

    def __init__(self, socket_path, service_uid):
        if not socket_path or type(service_uid) is not int or service_uid < 0:
            raise ProviderDenied('Trusted audit service required.')
        self.path, self.uid = str(socket_path), service_uid

    def sink(self, **options):
        from .edition import COMMERCIAL, OPEN, audit_sink, open_tree
        return audit_sink(self.path, expected_uid=self.uid, edition=OPEN if open_tree() else COMMERCIAL, **options)

    def append(self, record):
        return self.sink()({'action': 'append', 'record': record})

    def _reserved(self, record, outcome):
        from uuid import uuid4
        request = record.get('request') or uuid4().hex
        try:
            answer = self.append({**record, 'outcome': outcome, 'request': request})
        except (ProviderDenied, OSError) as exc:
            raise ProviderDenied('Audit reservation unavailable.') from exc
        if not accepted(answer):
            raise ProviderDenied('Audit reservation unavailable.')
        return request

    def reserve(self, record):
        return self._reserved(record, 'reserved')

    def read(self, record):
        """One `read` record, written before the data is returned. The sink decides which records it keeps."""
        return self._reserved(record, 'read')

    def outcome(self, record, request, outcome):
        """Best effort: a lost outcome means the sink did not take it.
        True when the sink accepted the outcome (:func:`accepted`)."""
        try:
            return accepted(self.append({**record, 'outcome': outcome, 'request': request}))
        except (ProviderDenied, OSError):
            return False
