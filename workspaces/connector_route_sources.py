"""Route references in the text of a turn.

This application evidence guard grants no source or provider access.
A raw-path reference names a read only as the exact decoding of a read recorded in this turn.
docs/editions.md: the check of a route source (``checked_source``) and the reference of a logged
route read (``route_citation``) moved to the extension with their only callers.
"""


def readable_citations(text):
    """Text that leaves the chat names each route reference of an extension by its service. Without an
    extension part the text stays as it is."""
    from .connector_manifest import _extension_part
    part = _extension_part()
    return text if part is None else part.readable_citations(text)
