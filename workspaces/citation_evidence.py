"""Owner-history citation evidence contract (ADR 0084).

This is an application guard. It does not authorize source access.
docs/editions.md: an extension's citation forms (``citation_forms``) find the references of an answer in forms of
their own, with its web sources (their ``references``). The open edition has none, so the references of an answer
are its recorded web sources, and a stored reference in another form does not pass :func:`details_checked`.
"""
import json
from typing import Literal, Sequence, TypedDict

from .firecracker import ProviderDenied


class CitationReference(TypedDict):
    start: int
    end: int
    citation: str
    source: str | None
    reason: Literal['unread', 'version-mismatch'] | None


class CitationDetails(TypedDict):
    references: list[CitationReference]
    omitted: int


DETAIL_BYTE_LIMIT = 8 * 1024
REFERENCE_LIMIT = 128
IDENTIFIER_LIMIT = 512


def _citation_forms():
    """The connector citation forms of an extension, or None."""
    from .connector_manifest import _extension_part
    part = _extension_part()
    return None if part is None else part.citation_forms()


# ADR 0080: an https URL in the answer is a reference only when a web_search
# result of the turn returned exactly that URL (a recorded source). Each
# recorded URL is found as a literal, longest first, so URLs with brackets or
# quotes match too. Any other URL is no reference here: the browser link check
# covers page reads.
# A recorded URL matches as a whole word: what comes before it starts a URL,
# and what comes after it ends one. Sentence punctuation ends a URL only before
# whitespace or the end of the answer, since it also occurs inside URLs.
URL_START = frozenset('([<"\'`*')
# '*' closes Markdown emphasis. A recorded URL is ASCII, so any non-ASCII
# character (a CJK full stop, a no-break space, an em dash) also ends it.
URL_HARD_END = frozenset(')]}>"\'`*')
# Sentence punctuation ends a URL only when an end follows it.
URL_SOFT_END = frozenset('.,;:!?')


def _boundary(character, hard):
    return character.isspace() or not character.isascii() or character in hard


def _starts_url(answer, start):
    return start == 0 or _boundary(answer[start - 1], URL_START)


def _ends_url(answer, end):
    index = end
    while index < len(answer) and answer[index] in URL_SOFT_END:
        index += 1
    return index == len(answer) or _boundary(answer[index], URL_HARD_END)


def _web_sources(answer, known):
    """(start, citation) for each answer occurrence of a recorded https source."""
    taken = []
    for citation in sorted((value for value in known if value.startswith('https://')), key=len, reverse=True):
        start = answer.find(citation)
        while start != -1:
            end = start + len(citation)
            # Whole URLs only: the next character ends the URL, and no longer
            # recorded URL already covers this place.
            if (_starts_url(answer, start) and _ends_url(answer, end)
                    and not any(first <= start < last for first, last in taken)):
                taken.append((start, end))
                yield start, citation
            start = answer.find(citation, start + 1)


def _references(answer, sources):
    """The references of ``answer``: those of an extension's citation forms, or each recorded web source it names,
    in answer order, with their spans in UTF-16 code units."""
    forms = _citation_forms()
    if forms is not None:
        return forms.references(answer, sources)
    return _web_references(answer, sources)


def _web_references(answer, sources):
    offset, previous = 0, 0
    for start, citation in sorted(_web_sources(answer, set(sources))):
        if start < previous:
            continue
        # JS strings use UTF-16. Advance once through the answer, including
        # non-BMP characters before or within a reference.
        offset += len(answer[previous:start].encode('utf-16-le')) // 2
        length = len(citation.encode('utf-16-le')) // 2
        yield {'start': offset, 'end': offset + length, 'citation': citation, 'source': citation, 'reason': None}
        offset += length
        previous = start + len(citation)


def citation_details(answer: str, sources: Sequence[str]) -> CitationDetails:
    references, omitted, size = [], 0, 64
    for reference in _references(answer, sources):
        encoded_size = len(json.dumps(reference, separators=(',', ':')).encode()) + 1
        if (len(references) < REFERENCE_LIMIT and len(reference['citation']) <= IDENTIFIER_LIMIT
                and size + encoded_size <= DETAIL_BYTE_LIMIT):
            references.append(reference)
            size += encoded_size
        else:
            omitted += 1
    return {'references': references, 'omitted': omitted}


def has_unread_citations(answer: str, sources: Sequence[str]) -> bool:
    # The display bound must never hide an unread reference from the guard.
    return any(reference['reason'] for reference in _references(answer, sources))


def cited_sources(answer: str, sources: Sequence[str]) -> list[str]:
    matched = {reference['source'] for reference in _references(answer, sources) if reference['source']}
    return list(dict.fromkeys(source for source in sources if source in matched))


def details_checked(value, answer, sources):
    """Validate the closed, owner-scoped history seam, including exact spans."""
    def denied():
        raise ProviderDenied('Invalid citation details.')
    if (not isinstance(value, dict) or set(value) != {'references', 'omitted'}
            or not isinstance(value['references'], list) or len(value['references']) > REFERENCE_LIMIT
            or type(value['omitted']) is not int or not 0 <= value['omitted'] <= len(answer)):
        denied()
    try:
        if len(json.dumps(value, separators=(',', ':')).encode()) > DETAIL_BYTE_LIMIT:
            denied()
    except (TypeError, ValueError):
        denied()
    encoded, previous = answer.encode('utf-16-le'), 0
    for item in value['references']:
        if (not isinstance(item, dict) or set(item) != {'start', 'end', 'citation', 'source', 'reason'}
                or type(item['start']) is not int or type(item['end']) is not int
                or not previous <= item['start'] < item['end'] <= len(encoded) // 2
                or not isinstance(item['citation'], str) or not 1 <= len(item['citation']) <= IDENTIFIER_LIMIT
                or any(c.isspace() for c in item['citation'])
                or item['reason'] not in (None, 'unread', 'version-mismatch')):
            denied()
        try:
            span = encoded[item['start'] * 2:item['end'] * 2].decode('utf-16-le')
        except UnicodeDecodeError:
            denied()
        if span != item['citation']:
            denied()
        source = item['source']
        if source is not None and (not isinstance(source, str) or source not in sources):
            denied()
        if (source is None) != (item['reason'] is not None):
            denied()
        matched = next(_references(item['citation'], sources), None)
        if matched is None or matched['source'] != source or matched['reason'] != item['reason']:
            denied()
        previous = item['end']
    return {'references': [dict(item) for item in value['references']], 'omitted': value['omitted']}
