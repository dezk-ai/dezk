"""Authenticated local publication client; no remote-node or guest transport."""
import os
import time
from uuid import uuid4
from typing import Protocol

from .service_rpc import RPC_NODE_AUTHORITY_RESPONSE_LIMIT, rpc
from .edition import audit_accepted
from .firecracker import ProviderDenied
from .node_authority import NodeAuthorityBinding, NodeAuthorityDocument, _uuid


class NodeCandidateAudit(Protocol):
    def __call__(self, document: NodeAuthorityDocument) -> str:
        """Return the creation event UUID that the audit sink gave after reserve and finish."""
        ...


class LocalNodeAuthoritySource:
    """``named`` sources ask for their company by name (ADR 0107); the launch
    company's source keeps the original request."""
    def __init__(self, path, binding, *, publisher_uid, named=False):
        if (type(binding) is not NodeAuthorityBinding
                or type(publisher_uid) is not int or publisher_uid < 0):
            raise ProviderDenied('Trusted node publisher required.')
        self.path, self.binding, self.publisher_uid, self.named = path, binding, publisher_uid, bool(named)

    def current(self, binding):
        if binding != self.binding:
            raise ProviderDenied('Node publication unavailable.')
        request = {'action': 'node.current', **({'tenant': self.binding.tenant} if self.named else {})}
        value = rpc(self.path, request, expected_uid=self.publisher_uid,
                    response_profile='node-authority', response_limit=RPC_NODE_AUTHORITY_RESPONSE_LIMIT,
                    deadline=time.monotonic() + 8)
        try:
            raw = value.encode('ascii') if type(value) is str else None
        except UnicodeError:
            raise ProviderDenied('Node publication unavailable.') from None
        document = NodeAuthorityDocument.decode(raw)
        if document.binding != self.binding:
            raise ProviderDenied('Node publication unavailable.')
        return raw


def publication_records():
    """The record composer of a node candidate's audit event: None in an open tree, whose sink (NullAudit) takes the
    outcome fields and records nothing; in a commercial tree the named part of the launch records, and a missing part
    refuses (``EditionRefused``). The tree decides, not the environment. The audit resolves it when it is
    made, before any effect. This composes no authority: the reservation before the
    publication stays here."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from .extensions import provided
    records = provided('launch_event_records', {'DEZK_EDITION': COMMERCIAL})
    # A part without a callable composer refuses too, so a missing composer never reads as the open tree.
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records


class NodePublicationAudit:
    """The event describes creation of the candidate, never node enforcement."""
    def __init__(self, path, *, audit_uid):
        if type(audit_uid) is not int or audit_uid < 0:
            raise ProviderDenied('Trusted publication audit required.')
        self.path, self.audit_uid = path, audit_uid
        self.records = publication_records()

    def __call__(self, document):
        if type(document) is not NodeAuthorityDocument:
            raise ProviderDenied('Complete node document required.')
        event = str(uuid4())
        fields = {'publisher_uid': os.getuid(), 'node': document.binding.node, 'tenant': document.binding.tenant,
                  'tenant_epoch': document.binding.tenant_epoch, 'revision': document.revision,
                  'document_sha256': document.digest}
        from .edition import EditionRefused, open_tree
        if open_tree():
            metadata = fields
        elif self.records is None:
            # The tree decides, not the composer: a commercial tree never sends the bare fields.
            raise EditionRefused('The launch record part is malformed.')
        else:
            metadata = self.records.launch_record('node-authority-candidate', fields)
        reply = rpc(self.path, {'action': 'reserve', 'event': event, 'metadata': metadata},
                    expected_uid=self.audit_uid)
        _uuid(reply)
        if reply != event:
            raise ProviderDenied('Node publication audit reservation unconfirmed.')
        if not audit_accepted(rpc(self.path, {'action': 'finish', 'event': event, 'outcome': 'created'},
                                  expected_uid=self.audit_uid)):
            raise ProviderDenied('Node publication audit completion unconfirmed.')
        return event
