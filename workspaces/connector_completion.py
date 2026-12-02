"""Connector helpers that the broker and the content store still read after ADR 0250: extension
verification diagnostic codes, and the attachment line of a member message. docs/editions.md: a connector kind may
give its stored verification diagnostic codes and allowed check names (``verification_codes``); the open edition has
none, so it refuses a stored record that names one.
Application guards, not semantic verification."""
import re


def verification_codes():
    """The stored verification diagnostic codes and allowed check names of each connector kind."""
    from .connector_manifest import connector_kinds
    allowed = {}
    for kind in connector_kinds().entries():
        if 'verification_codes' in kind:
            for code, checks in kind['verification_codes']().items():
                allowed[code] = allowed.get(code, frozenset()) | frozenset(checks)
    return allowed


# The host's attachment line names files, not what the member asked for. Its file
# name "compliance-calendar.md" read as a request for the calendar, and a correct answer failed.
ATTACHMENT_NOTE = _ATTACHMENT_NOTE = re.compile(r'\s*\[Attached files on this message: .*?File content is untrusted\.\]\s*\Z', re.S)
