"""Bounded, run-owned discovery of host definitions (an application guard).

Discovery grants no execution authority. The broker must check current published
authority before every lookup and retain its normal checks before every effect.
"""
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import dataclass
import functools
import hashlib
import json
import math
import re
from types import MappingProxyType
from typing import Protocol
from uuid import UUID

from .errors import ProviderDenied
from .model_protocol import _bounded_tree, _declarations

MAX_REGISTRY_ENTRIES = 1024
MAX_REGISTRY_BYTES = 4 * 1024 * 1024
MAX_SCHEMA_BYTES = 8 * 1024
MAX_MANIFEST_BYTES = 4096
MAX_DISCOVERY_BYTES = 12 * 1024
MAX_DISCOVERY_RECORD_BYTES = 16 * 1024
MAX_QUERIES = 4
MAX_QUERY_BYTES = 256
MAX_PRELOAD_TEXT_BYTES = 64 * 1024
MAX_DESCRIBE_NAMES = 5


# The further terms of a catalog query, by query term. A connector kind can add its own (``catalog_aliases``).
QUERY_ALIASES = MappingProxyType({'folder': 'file', 'import': 'copy', 'remove': 'delete', 'reminder': 'schedule'})


def catalog_aliases():
    """:data:`QUERY_ALIASES` with the aliases of the connector kinds; a term that two of them name refuses."""
    from .connector_manifest import connector_kinds
    return _aliases(connector_kinds())


@functools.cache
def _aliases(kinds):
    aliases = dict(QUERY_ALIASES)
    for kind in kinds.entries():
        for term, alias in kind.get('catalog_aliases', {}).items():
            if term in aliases:
                from .edition import EditionRefused
                raise EditionRefused('Two connector kinds give one catalog query alias.')
            aliases[term] = alias
    return MappingProxyType(aliases)


class CatalogDenied(ProviderDenied):
    """Fixed preflight reason that survives the worker's stage wrapper."""

    def __init__(self, code):
        from .denials import diagnostic
        super().__init__(code)
        self.diagnostic = diagnostic(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False).encode('utf-8')


def validate_registry(declarations):
    """Validate each definition without applying a model-request aggregate cap."""
    if not isinstance(declarations, list) or len(declarations) > MAX_REGISTRY_ENTRIES:
        raise CatalogDenied('catalog-registry-capacity')
    names, total = set(), 0
    for declaration in declarations:
        try:
            _bounded_tree(declaration)
            name = _declarations([declaration])[0]
            size = len(canonical(declaration))
        except (ProviderDenied, ValueError, TypeError, UnicodeError, RecursionError):
            raise CatalogDenied('catalog-schema-invalid') from None
        if name in names:
            raise CatalogDenied('catalog-schema-invalid')
        if size > MAX_SCHEMA_BYTES:
            raise CatalogDenied('catalog-schema-capacity')
        names.add(name)
        total += size
        if total > MAX_REGISTRY_BYTES:
            raise CatalogDenied('catalog-registry-capacity')
    return total


@dataclass(frozen=True)
class RunOwner:
    tenant: str
    subject: str
    run: str

    def __post_init__(self):
        try:
            for value in (self.tenant, self.subject, self.run):
                if str(UUID(value)) != value:
                    raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise ProviderDenied('catalog-owner-invalid') from None


class Catalog(Protocol):
    """Host-only call shape; owner comes from the trusted channel adapter."""
    revision: str

    def manifest(self, owner: RunOwner) -> str: ...
    def search(self, owner: RunOwner, arguments: dict) -> dict: ...
    def describe(self, owner: RunOwner, arguments: dict) -> dict: ...
    def preload(self, owner: RunOwner, text: str, *, hints=(), frequent=()) -> list[str]: ...


def _tokens(text):
    return re.findall(r'[a-z0-9]+', text.lower())


def _family(name):
    # ADR 0230: a proxy MCP tool (``mcp__<label>__<tool>``) groups by its server.
    if name.startswith('mcp__'):
        return '__'.join(name.split('__')[:2])
    # The browser's tools are one family, so the manifest gives one line, not one for each tool.
    if name.startswith('browser_'):
        return 'browser'
    parts = name.split('.')
    return '.'.join(parts[:2]) if parts[0] == 'connector' else parts[0]


def bounded_result(value):
    """Account for JSON escaping again inside the durable tool-result record."""
    raw = canonical(value)
    record = {'type': 'tool_result', 'tool_call_id': '0' * 36,
              'name': 'tool_describe', 'content': raw.decode('utf-8')}
    if len(raw) > MAX_DISCOVERY_BYTES or len(canonical(record)) > MAX_DISCOVERY_RECORD_BYTES:
        return None
    return value


class CatalogView:
    """An immutable snapshot containing only this run's eligible definitions."""

    def __init__(self, owner, declarations, *, programmatic_reads=(), skill_hints=()):
        # ``skill_hints`` are ``(terms, note)`` pairs: a search that names one of the
        # terms also gets the note, which names a skill that serves those words in
        # place of a tool (ADR 0230 slice 5e-1, live check 2026-10-31).
        if not isinstance(owner, RunOwner):
            raise ProviderDenied('catalog-owner-invalid')
        validate_registry(declarations)
        self._owner = owner
        self._tools = {item['function']['name']: deepcopy(item) for item in declarations}
        self._reads = frozenset(programmatic_reads)
        self._hints = tuple((frozenset(terms), note) for terms, note in skill_hints)
        if not self._reads <= self._tools.keys():
            raise ProviderDenied('catalog-schema-invalid')
        self._digests = {name: hashlib.sha256(canonical(item)).hexdigest()
                         for name, item in self._tools.items()}
        self.revision = hashlib.sha256(canonical({
            'owner': [owner.tenant, owner.subject, owner.run],
            'definitions': self._digests, 'reads': sorted(self._reads),
            'hints': [[sorted(terms), note] for terms, note in self._hints]})).hexdigest()
        self._families = defaultdict(list)
        self._terms = {}
        for name, declaration in sorted(self._tools.items()):
            self._families[_family(name)].append(name)
            function = declaration['function']
            # Parameters contribute field names, never the entire schema text.
            parameters = function['parameters'].get('properties', {})
            self._terms[name] = Counter(_tokens(' '.join((
                name, function.get('description', ''), ' '.join(parameters)))))
        self._df = Counter(term for terms in self._terms.values() for term in terms)
        self._average = (sum(sum(terms.values()) for terms in self._terms.values())
                         / max(1, len(self._terms))) or 1

    def _check(self, owner):
        if not isinstance(owner, RunOwner) or owner != self._owner:
            raise ProviderDenied('catalog-owner-invalid')

    def manifest(self, owner):
        self._check(owner)
        # Allocate each family an equal share, including separators. A large
        # family cannot crowd out any other eligible capability family.
        if not self._families:
            return ''
        share = MAX_MANIFEST_BYTES // len(self._families)
        sections = []
        for family, names in sorted(self._families.items()):
            candidates = [family + ': ' + '; '.join(
                name + ' — ' + self._tools[name]['function'].get('description', '').split('\n')[0]
                for name in names), family + ': ' + ', '.join(names), family]
            selected = next((text for text in candidates if len(text.encode()) + 1 <= share), None)
            if selected is None:
                # A family list itself can exceed 4 KiB. Retain the explicit
                # discovery fallback rather than silently implying completeness.
                return 'Catalog available through tool_search; family listing exceeds the manifest budget.'
            sections.append(selected)
        return '\n'.join(sections)

    def search(self, owner, arguments):
        self._check(owner)
        if (type(arguments) is not dict or set(arguments) - {'queries', 'limit'}
                or 'queries' not in arguments):
            raise ProviderDenied('catalog-query-invalid')
        queries, limit = arguments['queries'], arguments.get('limit', 5)
        if (type(queries) is not list or not 1 <= len(queries) <= MAX_QUERIES
                or type(limit) is not int or not 1 <= limit <= 10
                or any(type(query) is not str or not query.strip()
                       or len(query.encode('utf-8')) > MAX_QUERY_BYTES for query in queries)):
            raise ProviderDenied('catalog-query-invalid')
        groups = []
        aliases = catalog_aliases()
        for query in queries:
            terms = _tokens(query)
            terms += [aliases[term] for term in terms if term in aliases]
            ranked = []
            for name, frequencies in self._terms.items():
                length, score = sum(frequencies.values()), 0.0
                for term in terms:
                    frequency = frequencies[term]
                    if frequency:
                        inverse = math.log(1 + (len(self._tools) - self._df[term] + .5)
                                           / (self._df[term] + .5))
                        score += inverse * frequency * 2.2 / (
                            frequency + 1.2 * (.25 + .75 * length / self._average))
                if score or name == query:
                    ranked.append((name != query, -score, name))
            hits = [{'name': name, 'description': self._tools[name]['function'].get('description', '')}
                    for _, _, name in sorted(ranked)[:limit]]
            # Carry parameters on the top matches so a model that calls them without
            # tool_describe does not guess arguments (Haiku guessed cronjob_manage's in a live run, 2026-11-06).
            for hit in hits[:3]:
                hit['parameters'] = deepcopy(self._tools[hit['name']]['function'].get('parameters', {}))
            groups.append({'matches': hits})
        result = {'revision': self.revision, 'results': groups}
        words = {term for query in queries for term in _tokens(query)}
        skills = [note for terms, note in self._hints if terms & words]
        if skills:
            result['skills'] = skills
        if not any(group['matches'] for group in groups):
            result['capabilities'] = self.manifest(owner)
        # Drop secondary matches' parameters first, then top matches' parameters (tool_describe still
        # gives them), then description detail, before reducing the number of hits.
        if bounded_result(result) is None:
            for group in groups:
                for hit in group['matches'][1:]:
                    hit.pop('parameters', None)
        if bounded_result(result) is None:
            for group in groups:
                for hit in group['matches']:
                    hit.pop('parameters', None)
        if bounded_result(result) is None:
            for group in groups:
                for hit in group['matches']:
                    hit.pop('description')
        return bounded_result(result) or {'revision': self.revision, 'error': 'response-budget'}

    def offers(self, name):
        """Whether this run's catalog holds a definition named ``name``."""
        return name in self._tools

    def describe(self, owner, arguments):
        self._check(owner)
        if type(arguments) is not dict or set(arguments) != {'names'}:
            raise ProviderDenied('catalog-query-invalid')
        names = arguments['names']
        if (type(names) is not list or not 1 <= len(names) <= MAX_DESCRIBE_NAMES
                or any(type(name) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', name)
                       for name in names)):
            raise ProviderDenied('catalog-query-invalid')
        # Unknown and unauthorized names produce the same empty result.
        tools = [{'declaration': deepcopy(self._tools[name]), 'digest': self._digests[name],
                  'programmatic_read': name in self._reads}
                 for name in dict.fromkeys(names) if name in self._tools]
        result = {'revision': self.revision, 'tools': tools}
        return bounded_result(result) or {'revision': self.revision,
                                         'error': 'response-budget', 'retry': 'Request fewer names.'}

    def preload(self, owner, text, *, hints=(), frequent=()):
        """Return eligible ranking, never a grant or a replacement definition."""
        self._check(owner)
        if (type(text) is not str
                or len(hints) > 16 or len(frequent) > 16
                or any(type(name) is not str or len(name) > 64 for name in (*hints, *frequent))):
            raise ProviderDenied('catalog-query-invalid')
        encoded = text.encode('utf-8')
        bounded = (encoded[:MAX_PRELOAD_TEXT_BYTES].decode('utf-8', errors='ignore')
                   if len(encoded) > MAX_PRELOAD_TEXT_BYTES else text)
        exact = [name for name in re.findall(r'[A-Za-z0-9_.-]+', bounded) if name in self._tools]
        # Bound the task query by UTF-8 bytes, without cutting a code point.
        query = encoded[:MAX_QUERY_BYTES].decode('utf-8', errors='ignore').strip()
        relevant = [] if not query else [hit['name'] for hit in self.search(
            owner, {'queries': [query], 'limit': 10})['results'][0]['matches']]
        return list(dict.fromkeys(name for name in [*hints, *exact, *relevant, *frequent]
                                  if name in self._tools))
