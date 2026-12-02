"""Django's side of the ADR 0103 audit log.

Each record goes through the AuditSink of docs/editions.md decision 3.
In the open edition that is the in-process ``NullAudit``, which accepts a record and keeps nothing (decision 5).
So open code composes no record: it gives the identifier outcome fields of an event (:func:`composed`), and a
commercial tree's composer part composes the record from them.
An extension may provide a ``record_emitter`` part that handles delivery, the sign-in records and saved-row hooks
(:func:`connect`).
An unrecorded answer is accepted only in an open tree; elsewhere it refuses like an unreachable service.
These are application guards on the emitting side, not a boundary. The open edition keeps no record (decision 5).
"""
import logging

from django.conf import settings


class AuditUnavailable(Exception):
    """The audit service refused or could not take a required record."""


def _emitter():
    """The ``record_emitter`` part of an extension, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('record_emitter')


def reset_test_state():
    """Test runs only: reset any per-process emitter state."""
    emitter = _emitter()
    if emitter is not None:
        emitter.reset_test_state()


def enabled():
    """Whether this process sends its records: always in an open tree, whose sink keeps nothing."""
    emitter = _emitter()
    return True if emitter is None else emitter.enabled()


def flush_pending():
    """Flush any pending records held by an extension emitter at startup, returning the count sent."""
    emitter = _emitter()
    return 0 if emitter is None else emitter.flush_pending()


def _send(record):
    from workspaces.edition import COMMERCIAL, OPEN, UNRECORDED, audit_sink, open_tree
    sink = audit_sink(settings.SECURITY_AUDIT_SOCKET, expected_uid=settings.SECURITY_AUDIT_UID,
                      edition=OPEN if open_tree() else COMMERCIAL)
    answer = sink({'action': 'append', 'record': record})
    if answer == UNRECORDED and not open_tree():
        raise AuditUnavailable('An unrecorded answer outside an open tree.')
    return answer


def _clean(record):
    return {key: value for key, value in record.items() if value not in (None, '')}


def emit(record, *, required=False):
    """Append one record. In a tree with extensions its emitter decides; a required record that it cannot take
    raises AuditUnavailable."""
    emitter = _emitter()
    if emitter is not None:
        return emitter.emit(record, required=required)
    try:
        return _send(_clean(record))
    except Exception as exc:  # noqa: BLE001 - every failure is the same to the caller
        logging.getLogger(__name__).warning('Audit record not taken: %s', type(exc).__name__)
        if required:
            raise AuditUnavailable from exc
        return None


def reserve_then_record(record):
    """Reserve now, inside the caller's transaction; an extension's emitter records the outcome on commit. An open
    tree gives the record to its sink once, as a required record, and composes no outcome."""
    emitter = _emitter()
    if emitter is not None:
        emitter.reserve_then_record(record)
        return
    emit(record, required=True)


def connect():
    """Connect the audited saved rows of the extension's emitter; an open tree audits no saved row."""
    emitter = _emitter()
    if emitter is not None:
        emitter.connect()


def records():
    """The composer of the tenancy security records, resolved by a caller before any
    effect. The tree decides, not the environment: an open tree has none, and its sink (NullAudit) takes
    the outcome fields; a commercial tree gives its named part and refuses (``EditionRefused``) when it is
    missing or empty."""
    from workspaces.edition import COMMERCIAL, EditionRefused, open_tree
    from workspaces.extensions import provided
    if open_tree():
        return None
    composer = provided('tenancy_event_records', {'DEZK_EDITION': COMMERCIAL})
    # Note: a composer of any truth value that has a callable ``security_record``; another refuses.
    if composer is None or not callable(getattr(composer, 'security_record', None)):
        raise EditionRefused('The commercial edition gives no composer part for these records.')
    return composer


def composed(kind, fields, composer):
    """The record of one ``kind`` of security event from its identifier outcome ``fields``: the fields themselves
    in an open tree, the record that ``composer`` (:func:`records`) makes in a commercial tree. A commercial tree
    without a composer refuses (``EditionRefused``)."""
    if composer is not None:
        return composer.security_record(kind, fields)
    from workspaces.edition import EditionRefused, open_tree
    if not open_tree():
        raise EditionRefused('A commercial tree composes each security record with its part.')
    return {'kind': kind, **fields}


def _request_fields(request):
    from .sign_in import client_address, method_of
    return {'address': client_address(request) or None, 'method': method_of(request)}


def signed_in(request, user):
    """Best effort: an extension emitter records the sign-in; an open tree records nothing."""
    emitter = _emitter()
    if emitter is not None and enabled():
        emitter.signed_in(request, user, _request_fields(request))


def session_ended(request, member, reason):
    """Best effort: an extension emitter records the end of ``member``'s session; an open tree records nothing."""
    emitter = _emitter()
    if emitter is not None and member is not None and enabled():
        emitter.session_ended(member, reason, _request_fields(request))


def sign_in_refused(username_digest, address, method):
    """Best effort: an extension emitter records a refused sign-in; an open tree records nothing."""
    emitter = _emitter()
    if emitter is not None and enabled():
        emitter.sign_in_refused(username_digest, address, method)
