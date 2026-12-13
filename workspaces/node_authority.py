"""Closed complete-document seam for one tenant's node authority.

This is an application guard and an in-process reference store.
The deployment adapter must authenticate the publisher and node, protect the
snapshot at rest, and install kernel and broker enforcement before returning.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from hashlib import sha256
from functools import cached_property
import threading
import time

from .metric_hooks import publish_authority_state
from .errors import FreshnessUnavailable, ProviderDenied
from .identifiers import bounded_int, canonical_json, canonical_uuid, strict_loads


SCHEMA = 2
MAX_DOCUMENT_BYTES = 16 * 1024 * 1024
MAX_AUTHORITY_MS = 600_000
MAX_POLICIES = 4096
MAX_SESSIONS = 4096
# The last checked policy of each subject, by its canonical JSON (SubjectAuthority.from_value).
_CHECKED_POLICIES = {}
_CHECKED_POLICIES_LOCK = threading.Lock()
MAX_VALUES = 4096
MAX_VALUE_BYTES = 512
CLOCK_MARGIN_MS = 2_000


_node_decode_attempt = ContextVar('node_authority_decode_attempt', default=None)


@contextmanager
def _reuse_node_document():
    """Reuse one static decode once within a synchronous fetch/install attempt."""
    token = _node_decode_attempt.set([])
    try:
        yield
    finally:
        _node_decode_attempt.reset(token)


def checked_uuid(value):
    return canonical_uuid(value, ProviderDenied, 'Invalid node authority binding.')


_uuid = checked_uuid


def checked_integer(value, minimum=0):
    return bounded_int(value, ProviderDenied, 'Invalid node authority revision or time.',
                       minimum=minimum, maximum=2 ** 63 - 1)


_integer = checked_integer


def _digest(value):
    if (type(value) is not str or len(value) != 64
            or any(character not in '0123456789abcdef' for character in value)):
        raise ProviderDenied('Invalid node authority digest.')


def checked_text(value):
    if (type(value) is not str or not value or len(value.encode('utf-8')) > MAX_VALUE_BYTES
            or any(ord(character) < 32 or ord(character) == 127 for character in value)):
        raise ProviderDenied('Invalid node authority value.')


_text = checked_text


def checked_ordered(values, *, maximum=MAX_VALUES):
    if type(values) is not tuple or len(values) > maximum:
        raise ProviderDenied('Invalid node authority set.')
    for value in values:
        _text(value)
    if list(values) != sorted(set(values)):
        raise ProviderDenied('Node authority sets must be unique and ordered.')


_ordered = checked_ordered


def _canonical(value):
    return canonical_json(value, ProviderDenied, 'Node authority is not canonical JSON.')


def _decode(raw):
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_DOCUMENT_BYTES:
        raise ProviderDenied('Node authority size is invalid.')
    try:
        value = strict_loads(raw.decode('ascii'))
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied('Malformed node authority.') from exc
    if _canonical(value) != raw:
        raise ProviderDenied('Noncanonical node authority.')
    return value


def checked_closed(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise ProviderDenied('Unsupported node authority shape.')


_closed = checked_closed


@dataclass(frozen=True)
class NodeAuthorityBinding:
    node: str
    tenant: str
    tenant_epoch: str

    def __post_init__(self):
        _uuid(self.node)
        _uuid(self.tenant)
        _uuid(self.tenant_epoch)


def checked_hostname_policy(raw):
    """Validate immutable output from the existing trusted hostname compiler."""
    from .hostname_policy import (_address_rules, _normalized_document, _rules,
                                  MODES, MAX_SOURCE_BYTES, MAX_TIMESTAMP)
    if type(raw) is not bytes or not 0 < len(raw) <= MAX_SOURCE_BYTES:
        raise ProviderDenied('Invalid node hostname policy.')
    try:
        value = strict_loads(raw.decode('ascii'))
        if _canonical(value) != raw:
            raise ValueError
        value = _normalized_document(value)
        body = {key: item for key, item in value.items() if key != 'digest'}
        if body['mode'] not in MODES or type(body['schema']) is not int or body['schema'] != 1:
            raise ValueError
        for key in ('policy_revision', 'platform_revision', 'evaluated_at', 'expires_at'):
            _integer(body[key])
        if body['expires_at'] <= body['evaluated_at']:
            raise ValueError
        _digest(body['public_suffix_digest'])
        for key in ('allows', 'restrictions', 'locks', 'platform_denials', 'mandatory_mediation'):
            # The authenticated publisher already compiled against its suffix list.
            # Validate structure without pretending an empty list can recompile wildcards.
            if _rules(body[key], MAX_TIMESTAMP, (), validate_public_suffix=False) != body[key]:
                raise ValueError
        for key in ('address_allows', 'address_restrictions', 'address_locks',
                    'address_platform_denials', 'mandatory_address_mediation'):
            if _address_rules(body[key], MAX_TIMESTAMP) != body[key]:
                raise ValueError
        return value
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
        raise ProviderDenied('Invalid node hostname policy.') from exc


def _checked_hostname_wire(raw):
    normalized = _canonical(checked_hostname_policy(raw))
    return normalized


# ADR 0157: optional subject keys that a restricting company profile publishes,
# each only as False. An older reader refuses the unknown key and fails closed.
FALSE_ONLY_FLAGS = ('remembered_approvals', 'hub_skills', 'package_installs')
# Optional subject keys published only as True. An older reader refuses
# the key, so only a company that turned the control on fails closed until it updates.
TRUE_ONLY_FLAGS = ('hub_skill_install',)


def _subject_fields():
    """The further fields of a member's policy (the providers part of the policy fields): its ``names``, the
    frozenset of the stored keys that it reads, and its ``decoded``, ``checked`` and ``encoded``. None in an open tree,
    which publishes and accepts no further field; a commercial tree decides by its tree, not by the environment, and
    refuses a missing or malformed part (``EditionRefused``, docs/editions.md). An application
    guard."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    from .extensions import provided
    part = provided('node_subject_fields', {'DEZK_EDITION': COMMERCIAL})
    if (type(getattr(part, 'names', None)) is not frozenset
            or not all(callable(getattr(part, name, None)) for name in ('decoded', 'checked', 'encoded'))):
        raise EditionRefused('The node policy fields part is malformed.')
    return part


def _connector_grants():
    """The connector grants of a policy (the providers part of the grants: its ``decoded`` and ``checked``,
    docs/editions.md). Only an extension's publisher publishes one; the open edition refuses a policy that holds one
    (:class:`NotOffered`). An application guard."""
    from .extensions import require_provided
    return require_provided('node_grant_list')


def unsupported_destinations(destinations):
    """The policy destinations of ``destinations`` that a node policy check of this host does not support: docs/editions.md
 each destination that the providers part of the destinations does not name. The open tree has no such
    part, so it supports none and each check refuses a policy with a destination; a commercial tree decides by its
    tree, not by the environment, and refuses at the check when the part is missing. An application guard."""
    from .edition import COMMERCIAL, EditionRefused, open_tree
    from .extensions import provided
    if not destinations or open_tree():
        return set(destinations)
    supported = provided('node_destinations', {'DEZK_EDITION': COMMERCIAL})
    if type(supported) is not frozenset or any(type(item) is not str for item in supported):
        raise EditionRefused('The node policy destinations part is malformed.')
    return set(destinations) - supported


@dataclass(frozen=True)
class SubjectAuthority:
    subject: str
    operations: tuple
    destinations: tuple
    obligations: tuple
    resource_ceilings: tuple
    hostname_policy: bytes | None = None
    connector_grants: tuple = ()
    # ADR 0120 observe mode: the compiled candidate restriction the host
    # evaluates beside the enforced policy. It never admits a flow.
    observed_policy: bytes | None = None
    # ADR 0157 item 6: under a restricting company profile no remembered
    # approval admits an effect. Published only when False.
    remembered_approvals: bool = True
    # ADR 0157 item 4 (amendment 2026-10-13): no Hermes hub skill, attached to a
    # conversation or selected for a bot, reaches a run. Published only when False.
    hub_skills: bool = True
    # ADR 0157 item 3 (amendment 2026-10-13): the generation gets no durable
    # package install target. Published only when False.
    package_installs: bool = True
    # The guest may search and install public Hermes hub skills.
    # Published only when True; off by default.
    hub_skill_install: bool = False
    # The further fields of an extension, as (name, value) pairs in name order (``_subject_fields``).
    # Published only when not empty; the open edition has none.
    further: tuple = ()

    def __post_init__(self):
        _uuid(self.subject)
        if self.observed_policy is not None:
            _ = self._observed_wire
        for name in (*FALSE_ONLY_FLAGS, *TRUE_ONLY_FLAGS):
            if type(getattr(self, name)) is not bool:
                raise ProviderDenied(f'Invalid node {name.replace("_", " ")}.')
        if type(self.further) is not tuple:
            raise ProviderDenied('Invalid node policy fields.')
        if self.further != ():
            fields = _subject_fields()
            if fields is None:
                raise ProviderDenied('Invalid node policy fields.')
            fields.checked(self.further)
        if self.connector_grants != ():
            _connector_grants().checked(self.connector_grants)
        if self.hostname_policy is not None:
            _ = self._hostname_wire
        for values in (self.operations, self.destinations, self.obligations):
            _ordered(values)
        if type(self.resource_ceilings) is not tuple or len(self.resource_ceilings) > MAX_VALUES:
            raise ProviderDenied('Invalid node authority resource ceilings.')
        names = []
        for item in self.resource_ceilings:
            if type(item) is not tuple or len(item) != 2:
                raise ProviderDenied('Invalid node authority resource ceiling.')
            name, limit = item
            _text(name)
            _integer(limit)
            names.append(name)
        if names != sorted(set(names)):
            raise ProviderDenied('Resource ceilings must be unique and ordered.')

    @cached_property
    def _hostname_wire(self):
        return _checked_hostname_wire(self.hostname_policy)

    @cached_property
    def _observed_wire(self):
        return _checked_hostname_wire(self.observed_policy)

    @classmethod
    def from_value(cls, item):
        """The checked policy of ``item``. The content service reads one policy for each request,
        and checking its hostname policy again took about a fifth of its CPU. The check depends only on
        the input and the record is frozen, so the last result for each subject is reused while the
        input's canonical JSON is the same. A refused input is never kept and is checked each time."""
        if cls is not SubjectAuthority or type(item) is not dict or type(item.get('subject')) is not str:
            return cls._from_value(item)
        try:
            key = canonical_json(item)
        except (TypeError, ValueError, RecursionError):
            return cls._from_value(item)
        kept = _CHECKED_POLICIES.get(item['subject'])
        if kept is not None and kept[0] == key:
            return kept[1]
        result = cls._from_value(item)
        with _CHECKED_POLICIES_LOCK:
            if len(_CHECKED_POLICIES) >= MAX_POLICIES and result.subject not in _CHECKED_POLICIES:
                _CHECKED_POLICIES.clear()
            _CHECKED_POLICIES[result.subject] = (key, result)
        return result

    @classmethod
    def _from_value(cls, item):
        fields = _subject_fields()
        _closed(item, {'subject', 'operations', 'destinations', 'obligations', 'resource_ceilings', 'hostname_policy'}
                | ({'connector_grants'} if type(item) is dict and 'connector_grants' in item else set())
                | ({'observed_policy'} if type(item) is dict and 'observed_policy' in item else set())
                | ({name for name in fields.names if name in item}
                   if fields is not None and type(item) is dict else set())
                | ({name for name in (*FALSE_ONLY_FLAGS, *TRUE_ONLY_FLAGS) if name in item}
                   if type(item) is dict else set()))
        for name in FALSE_ONLY_FLAGS:
            if name in item and item[name] is not False:
                raise ProviderDenied(f'Invalid node {name.replace("_", " ")}.')
        for name in TRUE_ONLY_FLAGS:
            if name in item and item[name] is not True:
                raise ProviderDenied(f'Invalid node {name.replace("_", " ")}.')
        if 'connector_grants' in item and (type(item['connector_grants']) is not list or not item['connector_grants']):
            raise ProviderDenied('Invalid node connector grants.')
        if 'observed_policy' in item and item['observed_policy'] is None:
            raise ProviderDenied('Invalid node observed policy.')
        if (type(item['operations']) is not list or type(item['destinations']) is not list
                or type(item['obligations']) is not list or type(item['resource_ceilings']) is not dict):
            raise ProviderDenied('Invalid node authority policy values.')
        result = cls(item['subject'], tuple(item['operations']), tuple(item['destinations']),
                   tuple(item['obligations']), tuple(sorted(item['resource_ceilings'].items())),
                   None if item['hostname_policy'] is None else _canonical(item['hostname_policy']),
                   _connector_grants().decoded(item['connector_grants']) if 'connector_grants' in item else (),
                   None if 'observed_policy' not in item else _canonical(item['observed_policy']),
                   *(name not in item for name in FALSE_ONLY_FLAGS),
                   *(name in item for name in TRUE_ONLY_FLAGS),
                   () if fields is None else fields.decoded(item))
        # The constructor checked and normalized these immutable inputs once.
        # Finish factory normalization before the frozen record escapes.
        if result.hostname_policy is not None:
            object.__setattr__(result, 'hostname_policy', result._hostname_wire)
        if result.observed_policy is not None:
            object.__setattr__(result, 'observed_policy', result._observed_wire)
        return result

    def value(self):
        return {
            **({'connector_grants': [grant.value() for grant in self.connector_grants]} if self.connector_grants else {}),
            **({'observed_policy': _decode(self._observed_wire)}
               if self.observed_policy is not None else {}),
            **{name: False for name in FALSE_ONLY_FLAGS if getattr(self, name) is False},
            **{name: True for name in TRUE_ONLY_FLAGS if getattr(self, name) is True},
            **(_subject_fields().encoded(self.further) if self.further else {}),
            'hostname_policy': None if self.hostname_policy is None else _decode(self._hostname_wire),
            'subject': self.subject,
            'operations': list(self.operations),
            'destinations': list(self.destinations),
            'obligations': list(self.obligations),
            'resource_ceilings': {name: limit for name, limit in self.resource_ceilings},
        }


@dataclass(frozen=True)
class SessionEligibility:
    session_digest: str
    subject: str
    workspace: str
    session_epoch: int
    permission_revision: int
    expires_at_ms: int
    timezone: str | None = None
    csrf: str | None = None
    # ADR 0136: present only on a member login, never on a schedule's standing
    # authority. A session without it is unattended, so an older document fails closed.
    interactive: bool | None = None

    def __post_init__(self):
        _digest(self.session_digest)
        _uuid(self.subject)
        _uuid(self.workspace)
        _integer(self.session_epoch, 1)
        _integer(self.permission_revision)
        _integer(self.expires_at_ms, 1)
        from .timezones import zone_name
        if self.timezone is not None and zone_name(self.timezone) != self.timezone:
            raise ProviderDenied('Invalid node session time zone.')
        if self.csrf is not None and (type(self.csrf) is not str or not self.csrf.isascii()
                                     or not 16 <= len(self.csrf) <= 256):
            raise ProviderDenied('Invalid node session CSRF binding.')
        if self.interactive is not None and self.interactive is not True:
            raise ProviderDenied('Invalid node session interaction marker.')

    @classmethod
    def from_value(cls, item):
        fields = {'session_digest', 'subject', 'workspace', 'session_epoch', 'permission_revision', 'expires_at_ms'}
        _closed(item, fields | ({'timezone', 'csrf', 'interactive'} & item.keys()
                                if type(item) is dict else set()))
        return cls(item['session_digest'], item['subject'], item['workspace'],
                   item['session_epoch'], item['permission_revision'], item['expires_at_ms'], item.get('timezone'),
                   item.get('csrf'), item.get('interactive'))

    def value(self):
        return {
            'session_digest': self.session_digest,
            'subject': self.subject,
            'workspace': self.workspace,
            'session_epoch': self.session_epoch,
            'permission_revision': self.permission_revision,
            'expires_at_ms': self.expires_at_ms,
            **({'timezone': self.timezone} if self.timezone is not None else {}),
            **({'csrf': self.csrf} if self.csrf is not None else {}),
            **({'interactive': True} if self.interactive else {}),
        }


@dataclass(frozen=True)
class NodeAuthorityDocument:
    binding: NodeAuthorityBinding
    revision: int
    restriction_high_water: int
    issued_at_ms: int
    expires_at_ms: int
    policies: tuple
    sessions: tuple
    model_settings: bytes | None = None
    network_attachment: bytes | None = None

    def __post_init__(self):
        if type(self.binding) is not NodeAuthorityBinding:
            raise ProviderDenied('Trusted node authority binding required.')
        if self.model_settings is not None:
            from .node_model_registry import settings_checked
            checked_settings = settings_checked(_decode(self.model_settings), self.binding.tenant)
            if _canonical(checked_settings) != self.model_settings:
                raise ProviderDenied('Invalid node model settings encoding.')
        if self.network_attachment is not None:
            # docs/editions.md: an extension checks this section and gives the subjects that it names; the open edition
            # refuses it. The core admits only subjects of the document's own policies.
            from .extensions import require_provided
            subjects = require_provided('node_document_section')(_decode(self.network_attachment))
            if (not isinstance(subjects, frozenset)
                    or not subjects.issubset(frozenset(p.subject for p in self.policies))):
                raise ProviderDenied('Attachment subjects exceed node eligibility.')
        _integer(self.revision, 1)
        _integer(self.restriction_high_water)
        _integer(self.issued_at_ms)
        _integer(self.expires_at_ms, 1)
        if (self.restriction_high_water > self.revision
                or not 0 < self.expires_at_ms - self.issued_at_ms <= MAX_AUTHORITY_MS):
            raise ProviderDenied('Invalid node authority lifetime or restriction revision.')
        if (type(self.policies) is not tuple or len(self.policies) > MAX_POLICIES
                or any(type(item) is not SubjectAuthority for item in self.policies)):
            raise ProviderDenied('Invalid node authority policies.')
        subjects = [item.subject for item in self.policies]
        if subjects != sorted(set(subjects)):
            raise ProviderDenied('Node subject policies must be unique and ordered.')
        if (self.model_settings is not None and 'subjects' in checked_settings
                and set(checked_settings['subjects']) != set(subjects)):
            raise ProviderDenied('Node model subjects do not match subject policies.')
        if (type(self.sessions) is not tuple or len(self.sessions) > MAX_SESSIONS
                or any(type(item) is not SessionEligibility for item in self.sessions)):
            raise ProviderDenied('Invalid node authority sessions.')
        digests = [item.session_digest for item in self.sessions]
        if digests != sorted(set(digests)):
            raise ProviderDenied('Node sessions must be unique and ordered.')
        if any(item.subject not in subjects
               or not self.issued_at_ms < item.expires_at_ms <= self.expires_at_ms
               for item in self.sessions):
            raise ProviderDenied('Node session exceeds its complete tenant authority.')
        if len(self.encode()) > MAX_DOCUMENT_BYTES:
            raise ProviderDenied('Node authority is too large.')

    @property
    def schema(self):
        """Schema 3 added model settings; schema 4 (ADR 0120 observe mode)
        adds an observed candidate policy per subject and keeps model
        settings optional. A document uses the lowest schema that carries it."""
        if self.network_attachment is not None:
            return 5
        if any(item.observed_policy is not None for item in self.policies):
            return 4
        return SCHEMA if self.model_settings is None else 3

    def _body(self):
        return {
            'schema': self.schema,
            'node': self.binding.node,
            'tenant': self.binding.tenant,
            'tenant_epoch': self.binding.tenant_epoch,
            'revision': self.revision,
            'restriction_high_water': self.restriction_high_water,
            'issued_at_ms': self.issued_at_ms,
            'expires_at_ms': self.expires_at_ms,
            'policies': [item.value() for item in self.policies],
            'sessions': [item.value() for item in self.sessions],
            **({'model_settings': _decode(self.model_settings)} if self.model_settings is not None else {}),
            **({'network_attachment': _decode(self.network_attachment)} if self.network_attachment is not None else {}),
        }

    def renews(self, current):
        """Whether this document changes nothing a reader could act on
        differently from ``current``: the same binding, policies, sessions
        (their expiries aside), restriction mark, model settings and observed
        candidate policies, with the revision advanced and the expiry no
        earlier. The publisher reissues
        the document every few seconds with only the times moved; readers
        keep the current document through such an install (ADR 0068
        amendment, 2026-09-20). Anything else is a change and is enforced
        before any reader sees either document."""
        if type(current) is not NodeAuthorityDocument or current.binding != self.binding:
            return False
        def sessions(document):
            return sorted(tuple(sorted((k, v) for k, v in item.value().items() if k != 'expires_at_ms'))
                          for item in document.sessions)
        return (self.revision > current.revision
                and self.restriction_high_water == current.restriction_high_water
                and self.expires_at_ms >= current.expires_at_ms
                and [item.value() for item in self.policies] == [item.value() for item in current.policies]
                and sessions(self) == sessions(current)
                and self.model_settings == current.model_settings
                and self.network_attachment == current.network_attachment)

    def shortens(self, current):
        """Whether a session of ``current`` ends earlier here, or is gone (ADR 0282).

        ``renews`` leaves session expiries aside, so a renewal can move a login's
        end earlier; a kept dispatch check result must then end too."""
        mine = {item.session_digest: item.expires_at_ms for item in self.sessions}
        return any(mine.get(item.session_digest, -1) < item.expires_at_ms for item in current.sessions)

    @cached_property
    def _wire(self):
        # Every validated input is immutable. Keep only the bounded wire bytes
        # and hash, never a mutable body or a process-wide document cache.
        body = self._body()
        digest = sha256(_canonical(body)).hexdigest()
        return _canonical({'document': body, 'sha256': digest}), digest

    @property
    def digest(self):
        return self._wire[1]

    def encode(self):
        return self._wire[0]

    @classmethod
    def decode(cls, raw):
        attempt = _node_decode_attempt.get()
        if attempt and attempt[0] is cls and attempt[1] is raw:
            candidate = attempt[2]
            attempt.clear()  # Consume before installation checks or effects.
            return candidate
        if attempt is not None:
            attempt.clear()
        value = _decode(raw)
        _closed(value, {'document', 'sha256'})
        _digest(value['sha256'])
        body = value['document']
        schema = body.get('schema') if type(body) is dict else None
        _closed(body, {'schema', 'node', 'tenant', 'tenant_epoch', 'revision',
                       'restriction_high_water', 'issued_at_ms', 'expires_at_ms',
                       'policies', 'sessions'}
                | ({'model_settings'} if schema == 3 or (schema in (4, 5) and 'model_settings' in body) else set())
                | ({'network_attachment'} if schema == 5 else set()))
        if body['schema'] not in (SCHEMA, 3, 4, 5) or type(body['policies']) is not list or type(body['sessions']) is not list:
            raise ProviderDenied('Unsupported node authority schema.')
        if body['schema'] not in (4, 5) and any(type(item) is dict and 'observed_policy' in item for item in body['policies']):
            raise ProviderDenied('Unsupported node authority schema.')
        if (_canonical(value) != raw
                or sha256(_canonical(body)).hexdigest() != value['sha256']):
            raise ProviderDenied('Corrupt node authority document.')
        policies = [SubjectAuthority.from_value(item) for item in body['policies']]
        # The factory already validates and normalizes each hostname policy.
        # A stored document can hold a field that the further fields part reads and no longer publishes. Its
        # digest over the stored body passed above, and re-encoding it cannot give the same bytes.
        fields = _subject_fields()
        normalized_legacy_policy = any(
            (fields is not None and any(name in item and name not in dict(policy.further) for name in fields.names))
            or (policy.hostname_policy is not None
                and policy.hostname_policy != _canonical(item['hostname_policy']))
            for policy, item in zip(policies, body['policies'], strict=True)
        )
        sessions = [SessionEligibility.from_value(item) for item in body['sessions']]
        result = cls(
            NodeAuthorityBinding(body['node'], body['tenant'], body['tenant_epoch']),
            body['revision'], body['restriction_high_water'], body['issued_at_ms'],
            body['expires_at_ms'], tuple(policies), tuple(sessions),
            _canonical(body['model_settings']) if 'model_settings' in body else None,
            _canonical(body['network_attachment']) if 'network_attachment' in body else None)
        if not normalized_legacy_policy and (
                result.digest != value['sha256'] or result.encode() != raw):
            raise ProviderDenied('Corrupt node authority document.')
        if attempt is not None:
            attempt[:] = (cls, raw, result)
        return result


@dataclass(frozen=True)
class AppliedNodeAuthority:
    binding: NodeAuthorityBinding
    revision: int
    restriction_high_water: int
    digest: str
    expires_at_ms: int


@dataclass(frozen=True)
class ResolvedNodeAuthority:
    applied: AppliedNodeAuthority
    session: SessionEligibility
    policy: SubjectAuthority

    def value(self):
        return {'applied': asdict(self.applied),
                'session': self.session.value(), 'policy': self.policy.value()}


class AtomicNodeAuthority:
    """Reference reader for one node and tenant with one shared revision barrier."""

    def __init__(self, binding, *, wall_ms=None):
        if type(binding) is not NodeAuthorityBinding:
            raise ProviderDenied('Trusted node authority binding required.')
        self.binding = binding
        self.wall_ms = wall_ms or (lambda: time.time_ns() // 1_000_000)
        self._lock = threading.RLock()
        self._document = None
        self._candidate = None
        self._unavailable = True
        self._required_revision = 0
        self._installing = False
        # ADR 0282 decision 2: told when reads close or a restriction rises (the dispatch change feed).
        self.on_change = None
        publish_authority_state(self)

    def _changed(self):
        if self.on_change is not None:
            self.on_change()

    def _now(self):
        value = self.wall_ms()
        _integer(value)
        return value

    def _remember(self, candidate, required_revision):
        """Durable adapters commit the candidate and barrier before effects."""

    def _before_ack(self):
        """Durable adapters refuse acknowledgement after closing or storage failure."""

    def require_revision(self, revision):
        _integer(revision)
        with self._lock:
            revision = max(self._required_revision, revision)
            if revision == self._required_revision:
                return
            # Even a failed disk write must not reopen stale in-process readers.
            self._required_revision = revision
            publish_authority_state(self)
            self._changed()
            try:
                self._remember(self._candidate, revision)
            except Exception:
                self._unavailable = True
                publish_authority_state(self)
                raise

    def install(self, raw, enforcer):
        candidate = NodeAuthorityDocument.decode(raw)
        if candidate.binding != self.binding:
            raise ProviderDenied('Node authority scope mismatch.')
        now = self._now()
        if candidate.issued_at_ms > now + CLOCK_MARGIN_MS or now >= candidate.expires_at_ms:
            raise ProviderDenied('Node authority is unavailable or expired.')
        with self._lock:
            if self._installing:
                raise ProviderDenied('Node authority installation is already active.')
            current = self._candidate
            if current is not None:
                if candidate.revision < current.revision:
                    raise ProviderDenied('Node authority rollback denied.')
                if candidate.revision == current.revision and candidate.digest != current.digest:
                    raise ProviderDenied('Conflicting node authority revision.')
            if candidate.restriction_high_water < self._required_revision:
                raise ProviderDenied('Node authority misses a required restriction.')
            if not self._unavailable and candidate == self._document:
                return self._receipt(candidate)
            # A renewal (only the times moved) keeps the current document
            # readable while it is enforced: nothing a reader acts on differs,
            # and the current document has not expired. A change of any other
            # kind closes reads until enforcement completes, as before.
            renewal = (not self._unavailable and self._document is not None
                       and candidate.renews(self._document) and now < self._document.expires_at_ms)
            if not renewal:
                self._unavailable = True
            required = self._required_revision
            self._required_revision = max(self._required_revision, candidate.restriction_high_water)
            publish_authority_state(self)
            # A renewal that moves no login's end earlier leaves a kept check result on the safe side.
            if not renewal or self._required_revision != required or candidate.shortens(self._document):
                self._changed()
            try:
                self._remember(candidate, self._required_revision)
            except Exception as exc:
                publish_authority_state(self)
                raise ProviderDenied('Node authority persistence is unavailable.') from exc
            self._candidate = candidate
            self._installing = not renewal
            publish_authority_state(self)
        try:
            try:
                enforced = enforcer.apply(candidate)
            except ProviderDenied:
                raise
            except Exception as exc:
                raise ProviderDenied('Node authority enforcement outcome is unknown.') from exc
            if enforced is not True:
                raise ProviderDenied('Node authority enforcement was not acknowledged.')
            with self._lock:
                if candidate.restriction_high_water < self._required_revision:
                    raise ProviderDenied('Node authority changed during enforcement.')
                if self._now() >= candidate.expires_at_ms:
                    raise ProviderDenied('Node authority expired during enforcement.')
                self._before_ack()
                self._document = candidate
                self._unavailable = False
                publish_authority_state(self)
                return self._receipt(candidate)
        finally:
            # A failed renewal leaves the current document as it was (never
            # marked unavailable); it expires on its own schedule and the
            # next install is judged against it.
            with self._lock:
                self._installing = False
                publish_authority_state(self)

    def _current(self, minimum_revision=0):
        _integer(minimum_revision)
        with self._lock:
            document = self._document
            if self._installing:
                raise FreshnessUnavailable('Current node authority is unavailable during installation.')
            if (self._unavailable or document is None
                    or document.revision < minimum_revision
                    or document.restriction_high_water < self._required_revision
                    or self._now() >= document.expires_at_ms):
                # The next document is being enforced, a restriction is ahead
                # of the applied one, or the publisher's cycle is late: a
                # lapse of published freshness, not a judgement on the
                # request (ADR 0073). Every reader was refused finally here
                # while each new document was enforced, so every turn on the
                # shared install died within its first rounds (iteration 51,
                # 2026-09-19); the callers bound their wait.
                raise FreshnessUnavailable('Current node authority is unavailable.')
            return document

    def resolve(self, session_digest, *, minimum_revision=0):
        """Resolve eligibility and policy from the same locked snapshot."""
        _digest(session_digest)
        with self._lock:
            document = self._current(minimum_revision)
            now = self._now()
            session = next((item for item in document.sessions if item.session_digest == session_digest), None)
            if session is not None and now >= session.expires_at_ms and now < document.expires_at_ms:
                # The same final refusal, named apart in the service log: the login is
                # in the current document but its lease ran out before a renewal reached this node.
                raise ProviderDenied('Current node session lease has lapsed.')
            if session is None or now >= document.expires_at_ms:
                raise ProviderDenied('Current node session is unavailable.')
            policy = next((item for item in document.policies if item.subject == session.subject), None)
            if policy is None:
                raise ProviderDenied('Current node subject policy is unavailable.')
            return ResolvedNodeAuthority(self._receipt(document), session, policy)

    def resolve_owner(self, owner, *, minimum_revision=0):
        """Host generation eligibility from one snapshot, never a guest selector."""
        from .admission_owner import owner_checked
        owner_checked(owner)
        with self._lock:
            document = self._current(minimum_revision)
            if owner['tenant'] != self.binding.tenant:
                raise ProviderDenied('Current node owner is unavailable.')
            sessions = [item for item in document.sessions
                        if item.subject == owner['subject'] and item.workspace == owner['workspace']
                        and self._now() < item.expires_at_ms]
            if not sessions:
                raise ProviderDenied('Current node owner is unavailable.')
            return self.resolve(max(sessions, key=lambda item: item.expires_at_ms).session_digest,
                                minimum_revision=minimum_revision)

    def session(self, session_digest, *, minimum_revision=0):
        return self.resolve(session_digest, minimum_revision=minimum_revision).session

    def policy(self, subject, *, minimum_revision=0):
        _uuid(subject)
        document = self._current(minimum_revision)
        for policy in document.policies:
            if policy.subject == subject:
                return policy
        raise ProviderDenied('Current node subject policy is unavailable.')

    def invalidate(self):
        """Stop local readers after the supervisor loses its trusted source."""
        with self._lock:
            self._unavailable = True
            publish_authority_state(self)
            self._changed()

    def model_settings(self, minimum_revision=0):
        with self._lock:
            document = self._current(minimum_revision)
            if document.model_settings is None:
                raise ProviderDenied('Node model settings unavailable.')
            return {'applied': asdict(self._receipt(document)), 'settings': _decode(document.model_settings)}

    def applied(self, minimum_revision=0):
        return self._receipt(self._current(minimum_revision))

    def revocation(self, session_digest, restriction_revision):
        """Confirm one login is absent from a current document carrying its restriction."""
        _digest(session_digest)
        _integer(restriction_revision, 1)
        with self._lock:
            document = self._current()
            if document.restriction_high_water < restriction_revision:
                raise FreshnessUnavailable('Node revocation restriction is not yet applied.')
            if any(item.session_digest == session_digest for item in document.sessions):
                raise ProviderDenied('Node session is still published.')
            return self._receipt(document)

    def _receipt(self, document):
        return AppliedNodeAuthority(
            self.binding, document.revision, document.restriction_high_water,
            document.digest, document.expires_at_ms)
