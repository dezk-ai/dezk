"""Closed public metadata and native source-resolution seam for an internal issue."""
from dataclasses import dataclass
import re
from typing import Any, Protocol, TypedDict
from urllib.parse import urlsplit


class PublicSkillMetadata(TypedDict):
    name: str
    description: str
    source: str
    identifier: str
    trust_level: str
    publisher: str
    installable: bool
    install_reason: str


class NativeSkillSource(Protocol):
    def source_id(self) -> str: ...
    def inspect(self, identifier: str) -> Any: ...
    def fetch(self, identifier: str) -> Any: ...


class NativeSkillResolver(Protocol):
    def __call__(self, identifier: str, sources: list[NativeSkillSource]) -> tuple[Any, Any, Any]: ...


_PATH = re.compile(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\Z')
_OWNER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
_PREFIXES = {'official': 'official', 'clawhub': 'clawhub', 'skills-sh': 'skills-sh',
             'skills.sh': 'skills-sh', 'lobehub': 'lobehub', 'browse-sh': 'browse-sh', 'github': 'github'}


class UnsupportedSkillIdentifier(ValueError):
    pass


class SkillLookupUnavailable(Exception):
    pass


class SkillIdentityMismatch(Exception):
    pass


@dataclass(frozen=True)
class SkillBinding:
    source: str
    identifier: str
    canonical: str
    publisher: str


def install_binding(identifier):
    """Bind the closed install syntax without a source search or a network call."""
    if (type(identifier) is not str or len(identifier.encode('utf-8')) > 256
            or not _PATH.fullmatch(identifier) or any(p in ('.', '..') for p in identifier.split('/'))):
        raise UnsupportedSkillIdentifier
    prefix, rest = identifier.split('/', 1)
    source = _PREFIXES.get(prefix, 'github')
    target = rest if prefix == 'github' else identifier
    publisher = ''
    if source == 'clawhub':
        parts = rest.split('/')
        if len(parts) != 3 or parts[1] != 'skills' or not _OWNER.fullmatch(parts[0]):
            raise UnsupportedSkillIdentifier
        publisher = parts[0]
    elif source in ('github', 'skills-sh'):
        path = rest if prefix in ('skills-sh', 'skills.sh') else target
        if len(path.split('/')) < 2 or not _OWNER.fullmatch(path.split('/')[0]):
            raise UnsupportedSkillIdentifier
        publisher = path.split('/')[0]
    canonical = 'skills-sh/' + rest if prefix == 'skills.sh' else target
    return SkillBinding(source, target, canonical, publisher)


def _text(value, limit):
    return str(value if value is not None else '').encode('utf-8')[:limit].decode('utf-8', errors='ignore')


def _family(source):
    return _PREFIXES.get(source, source)


def search_metadata(item, *, description_limit=512) -> PublicSkillMetadata:
    """Retain native identity; a display name never establishes a publisher."""
    value = item if isinstance(item, dict) else vars(item)
    raw = value.get('identifier', '')
    source = value.get('source', '')
    publisher, reason = '', ''
    identifier = raw
    if source == 'clawhub':
        from tools.skills_hub_clawhub import ClawHubSource
        parsed = ClawHubSource._parse_identifier(raw) if type(raw) is str else None
        extra = value.get('extra') or {}
        owner = extra.get('owner') if type(extra) is dict else None
        if parsed is None:
            reason = 'The source did not provide a supported skill identifier.'
        else:
            slug, named_owner = parsed
            if owner and named_owner and str(owner).casefold() != named_owner.casefold():
                reason = 'The source supplied conflicting publisher identities.'
            else:
                publisher = named_owner or owner or ''
                if type(publisher) is not str or not _OWNER.fullmatch(publisher):
                    reason = 'The source did not provide a publisher identity; this result cannot be installed.'
                else:
                    identifier = f'clawhub/{publisher}/skills/{slug}'
    binding = None
    if not reason:
        try:
            binding = install_binding(identifier)
        except UnsupportedSkillIdentifier:
            reason = 'This source identifier is not supported by the current computer runtime.'
        else:
            if binding.source != _family(source):
                reason = 'The source and install identifier do not match.'
            else:
                identifier, publisher = binding.canonical, binding.publisher or publisher
                repo = value.get('repo')
                if not publisher and type(repo) is str and '/' in repo and _OWNER.fullmatch(repo.split('/')[0]):
                    publisher = repo.split('/')[0]
                if repo and publisher and str(repo).split('/')[0].casefold() != publisher.casefold():
                    reason = 'The source supplied conflicting publisher identities.'
    return {'name': _text(value.get('name'), 64), 'description': _text(value.get('description'), description_limit),
            'source': _text(source, 32), 'identifier': _text(identifier, 256),
            'trust_level': _text(value.get('trust_level', 'community'), 32),
            'publisher': _text(publisher, 64), 'installable': not bool(reason), 'install_reason': _text(reason, 256)}


def resolve_native_bundle(identifier, sources, resolver: NativeSkillResolver):
    """Reuse the native resolver, with no adapter from another source family."""
    binding = install_binding(identifier)
    selected = []
    for source in sources:
        source_id = source.source_id()
        if source_id == binding.source:
            selected.append(source)
        elif source_id == 'hermes-index' and binding.source in ('github', 'skills-sh'):
            try:
                meta = source.inspect(binding.identifier)
            except Exception:
                continue  # Match native resolver lookup failure handling, within this source family.
            if (meta is not None and meta.identifier == binding.canonical
                    and _family(meta.source) == binding.source):
                selected.append(source)
    if not selected:
        raise SkillLookupUnavailable
    _meta, bundle, _source = resolver(binding.identifier, selected)
    if bundle is None:
        raise SkillLookupUnavailable
    actual = search_metadata(bundle)
    if (not actual['installable'] or _family(bundle.source) != binding.source
            or actual['identifier'] != binding.canonical):
        raise SkillIdentityMismatch
    return bundle, binding.canonical


def require_native_provenance(identifier, bundle):
    binding = install_binding(identifier)
    if binding.source in ('github', 'skills-sh'):
        metadata = getattr(bundle, 'metadata', {})
        url = metadata.get('source_url') if type(metadata) is dict else None
        try:
            parsed = urlsplit(url) if type(url) is str else None
        except ValueError:
            raise SkillIdentityMismatch from None
        expected = binding.canonical.split('/')[1:] if binding.source == 'skills-sh' else binding.canonical.split('/')
        parts = parsed.path.strip('/').split('/') if parsed else []
        if (parsed is None or parsed.scheme != 'https' or parsed.netloc != 'github.com'
                or len(parts) < 4 or parts[2] != 'tree'
                or [p.casefold() for p in parts[:2]] != [p.casefold() for p in expected[:2]]
                or (binding.source == 'github' and parts[4:] != expected[2:])):
            raise SkillIdentityMismatch
