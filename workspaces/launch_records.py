"""Launch event audit-record composer resolution (shared by workspaces and launchers)."""


def launch_records():
    """The record composer of the launch events: None in an open tree, whose sink (NullAudit) takes the outcome
    fields and records nothing; otherwise the named part ``launch_event_records``, which this call resolves, and
    refuses (``EditionRefused``) when the part is missing. The tree decides, not the environment. A launcher calls
    this before any effect (the start, the gateway, the preparation), so that a missing part refuses before a
    consumer starts, a survivor is killed or an attachment answers."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from .extensions import provided
    records = provided('launch_event_records', {'DEZK_EDITION': COMMERCIAL})
    # A commercial tree also refuses a part without a callable ``launch_record``, so a missing composer never reads
    # as the open tree.
    if not callable(getattr(records, 'launch_record', None)):
        raise EditionRefused('The launch record part is malformed.')
    return records


def launch_record(kind, fields, records=None):
    """The audit record of the launch event ``kind`` from its outcome ``fields``:
    the fields in an open tree, and the record that the commercial part composes in a commercial tree. ``records``
    is the composer that :func:`launch_records` resolved before the effects; without it this call resolves it.
    The caller names the kind of its event and gives the fields to the audit sink before the effect. This call
    composes no authority."""
    from .edition import open_tree
    if open_tree():
        return dict(fields)
    # The tree decides, not the composer: a commercial tree never sends the bare fields.
    return (launch_records() if records is None else records).launch_record(kind, fields)
