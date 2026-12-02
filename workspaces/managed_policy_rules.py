"""Deterministic trusted-bundle rule resolution for normalized subject policy."""
from dataclasses import dataclass
from hashlib import sha256

from .firecracker import ProviderDenied
from .managed_policy_compiler import Dimension, NormalizedPolicy, VISIBILITY
from .managed_policy_contract import _canonical, _integer, _uuid

MAX_TEAM_EXCEPTION_MS = 90 * 24 * 60 * 60 * 1000
MAX_RULES = 4096
MAX_EXPLANATION_BYTES = 2 * 1024 * 1024


def _active(starts_at_ms, expires_at_ms, now):
    return starts_at_ms <= now and (expires_at_ms is None or now < expires_at_ms)


def _times(starts_at_ms, expires_at_ms):
    _integer(starts_at_ms)
    if expires_at_ms is not None:
        _integer(expires_at_ms)
        if expires_at_ms <= starts_at_ms:
            raise ProviderDenied('Invalid policy rule lifetime.')


@dataclass(frozen=True)
class Membership:
    team: str
    revision: int
    expires_at_ms: int | None
    starts_at_ms: int = 0

    def __post_init__(self):
        _uuid(self.team)
        _integer(self.revision)
        _times(self.starts_at_ms, self.expires_at_ms)


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    tenant: str
    dimension: Dimension
    operation: str
    tier: str
    owner: str
    actor: str
    actor_authority: str
    administered_teams: tuple
    revision: int
    starts_at_ms: int
    expires_at_ms: int | None
    locked: bool
    reason: str

    def __post_init__(self):
        _uuid(self.rule_id)
        _uuid(self.tenant)
        _uuid(self.owner)
        _uuid(self.actor)
        _integer(self.revision)
        _times(self.starts_at_ms, self.expires_at_ms)
        if (type(self.dimension) is not Dimension
                or self.operation not in {'grant', 'restrict'}
                or self.tier not in {'team', 'user', 'company-lock'}
                or self.actor_authority not in {'subject', 'team-admin', 'company-security'}
                or type(self.administered_teams) is not tuple
                or type(self.locked) is not bool
                or type(self.reason) is not str or not 0 < len(self.reason) <= 512):
            raise ProviderDenied('Invalid policy rule.')
        for team in self.administered_teams:
            _uuid(team)
        if list(self.administered_teams) != sorted(set(self.administered_teams)):
            raise ProviderDenied('Rule administrator scope must be unique and ordered.')
        if self.actor_authority == 'team-admin' and self.owner not in self.administered_teams:
            raise ProviderDenied('Team rule exceeds actor scope.')
        if self.locked and self.operation != 'restrict':
            raise ProviderDenied('Only restrictions may be locked.')
        if self.tier == 'company-lock' and (self.operation != 'restrict' or not self.locked):
            raise ProviderDenied('Invalid company lock.')


@dataclass(frozen=True)
class PolicyException:
    exception_id: str
    tenant: str
    subject: str
    dimension: Dimension
    displaced_rule_ids: tuple
    actor: str
    actor_authority: str
    administered_teams: tuple
    revision: int
    starts_at_ms: int
    expires_at_ms: int | None
    reason: str

    def __post_init__(self):
        for value in (self.exception_id, self.tenant, self.subject, self.actor):
            _uuid(value)
        _integer(self.revision)
        _times(self.starts_at_ms, self.expires_at_ms)
        if (type(self.dimension) is not Dimension
                or self.actor_authority not in {'team-admin', 'company-security'}
                or type(self.displaced_rule_ids) is not tuple
                or not self.displaced_rule_ids
                or len(self.displaced_rule_ids) > MAX_RULES
                or type(self.administered_teams) is not tuple
                or type(self.reason) is not str or not 0 < len(self.reason) <= 512):
            raise ProviderDenied('Invalid policy exception.')
        for value in (*self.displaced_rule_ids, *self.administered_teams):
            _uuid(value)
        if (list(self.displaced_rule_ids) != sorted(set(self.displaced_rule_ids))
                or list(self.administered_teams) != sorted(set(self.administered_teams))):
            raise ProviderDenied('Policy exception references must be unique and ordered.')
        if self.actor_authority == 'team-admin':
            if self.expires_at_ms is None or self.expires_at_ms - self.starts_at_ms > MAX_TEAM_EXCEPTION_MS:
                raise ProviderDenied('Team exception exceeds its lifetime ceiling.')


@dataclass(frozen=True)
class RuleBundle:
    tenant: str
    tenant_epoch: str
    subject: str
    revision: int
    evaluation_time_ms: int
    platform_envelope: tuple
    company_defaults: tuple
    team_delegation_ceiling: tuple
    memberships: tuple
    rules: tuple
    exceptions: tuple


@dataclass(frozen=True)
class ResolvedPolicy:
    policy: NormalizedPolicy
    applied_rule_ids: tuple
    applied_exception_ids: tuple
    ignored_exception_ids: tuple
    explanation: object


@dataclass(frozen=True)
class RuleTrace:
    rule_id: str
    revision: int
    operation: str
    tier: str
    owner: str
    actor: str
    actor_authority: str
    value: object
    starts_at_ms: int
    expires_at_ms: int | None
    locked: bool
    reason: str

    def encoded(self):
        return {
            'rule_id': self.rule_id, 'revision': self.revision,
            'operation': self.operation, 'tier': self.tier,
            'owner': self.owner, 'actor': self.actor,
            'actor_authority': self.actor_authority,
            'value': self.value.encoded()['value'],
            'starts_at_ms': self.starts_at_ms,
            'expires_at_ms': self.expires_at_ms, 'locked': self.locked,
            'reason': self.reason,
        }


@dataclass(frozen=True)
class ExceptionTrace:
    exception_id: str
    revision: int
    actor: str
    actor_authority: str
    value: object
    displaced_rule_ids: tuple
    starts_at_ms: int
    expires_at_ms: int | None
    state: str
    reason: str

    def encoded(self):
        return {
            'exception_id': self.exception_id, 'revision': self.revision,
            'actor': self.actor, 'actor_authority': self.actor_authority,
            'value': self.value.encoded()['value'],
            'displaced_rule_ids': list(self.displaced_rule_ids),
            'starts_at_ms': self.starts_at_ms,
            'expires_at_ms': self.expires_at_ms, 'state': self.state,
            'reason': self.reason,
        }


@dataclass(frozen=True)
class DimensionExplanation:
    name: str
    kind: str
    result: object
    company_default: object
    delegation_ceiling: object
    platform_envelope: object
    grants: tuple
    restrictions: tuple
    displaced_restrictions: tuple
    locks: tuple
    exceptions: tuple
    decisive_operation: str

    def encoded(self):
        return {
            'name': self.name, 'type': self.kind,
            'result': self.result.encoded()['value'],
            'company_default': self.company_default.encoded()['value'],
            'delegation_ceiling': self.delegation_ceiling.encoded()['value'],
            'platform_envelope': self.platform_envelope.encoded()['value'],
            'grants': [item.encoded() for item in self.grants],
            'restrictions': [item.encoded() for item in self.restrictions],
            'displaced_restrictions': [item.encoded()
                                       for item in self.displaced_restrictions],
            'locks': [item.encoded() for item in self.locks],
            'exceptions': [item.encoded() for item in self.exceptions],
            'decisive_operation': self.decisive_operation,
        }


@dataclass(frozen=True)
class PolicyExplanation:
    tenant: str
    tenant_epoch: str
    subject: str
    evaluation_time_ms: int
    input_sha256: str
    dimensions: tuple

    def encode(self):
        raw = _canonical({
            'schema': 1, 'tenant': self.tenant,
            'tenant_epoch': self.tenant_epoch, 'subject': self.subject,
            'evaluation_time_ms': self.evaluation_time_ms,
            'input_sha256': self.input_sha256,
            'dimensions': [item.encoded() for item in self.dimensions],
        })
        if len(raw) > MAX_EXPLANATION_BYTES:
            raise ProviderDenied('Policy explanation is too large.')
        return raw

    @property
    def digest(self):
        return sha256(self.encode()).hexdigest()


def _maps(bundle):
    collections = (bundle.platform_envelope, bundle.company_defaults,
                   bundle.team_delegation_ceiling)
    result = []
    for dimensions in collections:
        if (type(dimensions) is not tuple or not dimensions
                or any(type(item) is not Dimension for item in dimensions)):
            raise ProviderDenied('Invalid policy dimension catalog.')
        mapping = {item.name: item for item in dimensions}
        if len(mapping) != len(dimensions):
            raise ProviderDenied('Duplicate policy dimension.')
        result.append(mapping)
    if not result[0].keys() == result[1].keys() == result[2].keys():
        raise ProviderDenied('Incomplete policy dimension catalog.')
    for name in result[0]:
        if len({mapping[name].kind for mapping in result}) != 1:
            raise ProviderDenied('Policy dimension type mismatch.')
    return result


def _meet(left, right):
    if left.kind != right.kind or left.name != right.name:
        raise ProviderDenied('Cannot combine different policy dimensions.')
    kind, a, b = left.kind, left.value, right.value
    if kind == 'boolean':
        value = a and b
    elif kind in {'allowed-set', 'destination-set'}:
        value = sorted(set(a) & set(b))
    elif kind == 'obligations':
        value = sorted(set(a) | set(b))
    elif kind == 'ceiling':
        value = min(a, b)
    elif kind == 'visibility':
        value = VISIBILITY[min(VISIBILITY.index(a), VISIBILITY.index(b))]
    elif kind == 'expiry':
        value = b if a is None else a if b is None else min(a, b)
    elif kind == 'retention':
        minimum, maximum = max(a[0], b[0]), min(a[1], b[1])
        if minimum > maximum:
            raise ProviderDenied('Policy retention constraints conflict.')
        value = {'minimum_ms': minimum, 'maximum_ms': maximum}
    elif kind == 'content-capture':
        if a != b and {a, b} == {'forbidden', 'required'}:
            raise ProviderDenied('Policy capture constraints conflict.')
        value = b if a == 'disabled' else a if b == 'disabled' else a
    else:
        raise ProviderDenied('Unsupported policy dimension combination.')
    return Dimension(left.name, kind, value)


def _join(left, right):
    if left.kind != right.kind or left.name != right.name:
        raise ProviderDenied('Cannot combine different policy dimensions.')
    kind, a, b = left.kind, left.value, right.value
    if kind == 'boolean':
        value = a or b
    elif kind in {'allowed-set', 'destination-set'}:
        value = sorted(set(a) | set(b))
    elif kind == 'obligations':
        value = sorted(set(a) & set(b))
    elif kind == 'ceiling':
        value = max(a, b)
    elif kind == 'visibility':
        value = VISIBILITY[max(VISIBILITY.index(a), VISIBILITY.index(b))]
    elif kind == 'expiry':
        value = None if a is None or b is None else max(a, b)
    elif kind == 'retention':
        value = {'minimum_ms': min(a[0], b[0]), 'maximum_ms': max(a[1], b[1])}
    else:
        raise ProviderDenied('Unsupported policy grant dimension.')
    return Dimension(left.name, kind, value)


def _bounded_join(current, grant, ceiling, envelope):
    return _meet(_meet(_join(current, grant), ceiling), envelope)


def _rule_trace(rule):
    return RuleTrace(
        rule.rule_id, rule.revision, rule.operation, rule.tier, rule.owner,
        rule.actor, rule.actor_authority, rule.dimension, rule.starts_at_ms,
        rule.expires_at_ms, rule.locked, rule.reason)


def _exception_trace(exception, state):
    return ExceptionTrace(
        exception.exception_id, exception.revision, exception.actor,
        exception.actor_authority, exception.dimension,
        exception.displaced_rule_ids, exception.starts_at_ms,
        exception.expires_at_ms, state, exception.reason)


def _bundle_value(bundle):
    def dimensions(items):
        return [item.encoded() for item in sorted(items, key=lambda item: item.name)]
    return {
        'schema': 1, 'tenant': bundle.tenant, 'tenant_epoch': bundle.tenant_epoch,
        'subject': bundle.subject, 'revision': bundle.revision,
        'evaluation_time_ms': bundle.evaluation_time_ms,
        'platform_envelope': dimensions(bundle.platform_envelope),
        'company_defaults': dimensions(bundle.company_defaults),
        'team_delegation_ceiling': dimensions(bundle.team_delegation_ceiling),
        'memberships': [{'team': item.team, 'revision': item.revision,
                         'expires_at_ms': item.expires_at_ms,
                         'starts_at_ms': item.starts_at_ms}
                        for item in sorted(bundle.memberships, key=lambda item: item.team)],
        'rules': [{'rule_id': item.rule_id, 'tenant': item.tenant,
                   'dimension': item.dimension.encoded(), 'operation': item.operation,
                   'tier': item.tier, 'owner': item.owner, 'actor': item.actor,
                   'actor_authority': item.actor_authority,
                   'administered_teams': list(item.administered_teams),
                   'revision': item.revision,
                   'starts_at_ms': item.starts_at_ms, 'expires_at_ms': item.expires_at_ms,
                   'locked': item.locked, 'reason': item.reason}
                  for item in sorted(bundle.rules, key=lambda item: item.rule_id)],
        'exceptions': [{'exception_id': item.exception_id, 'tenant': item.tenant,
                        'subject': item.subject, 'dimension': item.dimension.encoded(),
                        'displaced_rule_ids': list(item.displaced_rule_ids),
                        'actor': item.actor, 'actor_authority': item.actor_authority,
                        'administered_teams': list(item.administered_teams),
                        'revision': item.revision, 'starts_at_ms': item.starts_at_ms,
                        'expires_at_ms': item.expires_at_ms, 'reason': item.reason}
                       for item in sorted(bundle.exceptions,
                                          key=lambda item: item.exception_id)],
    }


def resolve(bundle):
    if type(bundle) is not RuleBundle:
        raise ProviderDenied('Trusted policy rule bundle required.')
    for value in (bundle.tenant, bundle.tenant_epoch, bundle.subject):
        _uuid(value)
    _integer(bundle.revision)
    _integer(bundle.evaluation_time_ms)
    if (type(bundle.memberships) is not tuple or type(bundle.rules) is not tuple
            or type(bundle.exceptions) is not tuple
            or len(bundle.rules) > MAX_RULES or len(bundle.exceptions) > MAX_RULES):
        raise ProviderDenied('Policy bundle exceeds its bounds.')
    if (len(bundle.memberships) > MAX_RULES
            or any(type(item) is not Membership for item in bundle.memberships)):
        raise ProviderDenied('Invalid policy memberships.')
    membership_ids = [item.team for item in bundle.memberships]
    if len(set(membership_ids)) != len(membership_ids):
        raise ProviderDenied('Duplicate team membership.')
    envelope, defaults, ceilings = _maps(bundle)
    for name in defaults:
        if (_meet(defaults[name], envelope[name]).value != defaults[name].value
                or _meet(ceilings[name], envelope[name]).value != ceilings[name].value):
            raise ProviderDenied('Company policy exceeds the platform envelope.')
    now = bundle.evaluation_time_ms
    memberships = {item.team: item for item in bundle.memberships
                   if type(item) is Membership
                   and _active(item.starts_at_ms, item.expires_at_ms, now)}
    active_rules = []
    rule_ids = set()
    for rule in bundle.rules:
        if type(rule) is not PolicyRule or rule.tenant != bundle.tenant:
            raise ProviderDenied('Foreign or invalid policy rule.')
        if rule.rule_id in rule_ids:
            raise ProviderDenied('Duplicate policy rule.')
        rule_ids.add(rule.rule_id)
        if rule.dimension.name not in defaults or rule.dimension.kind != defaults[rule.dimension.name].kind:
            raise ProviderDenied('Rule uses an unsupported dimension.')
        if not _active(rule.starts_at_ms, rule.expires_at_ms, now):
            continue
        if rule.tier == 'team':
            if rule.owner not in memberships or rule.actor_authority not in {'team-admin', 'company-security'}:
                continue
        elif rule.tier == 'user':
            if (rule.owner != bundle.subject or rule.operation != 'restrict'
                    or rule.actor != bundle.subject or rule.actor_authority != 'subject'
                    or rule.locked):
                raise ProviderDenied('Invalid user self-restriction.')
        elif rule.owner != bundle.tenant or rule.actor_authority != 'company-security':
            raise ProviderDenied('Invalid company lock authority.')
        active_rules.append(rule)
    active_rules.sort(key=lambda item: item.rule_id)
    by_id = {item.rule_id: item for item in active_rules}
    for rule in active_rules:
        if rule.tier == 'company-lock':
            name = rule.dimension.name
            if (_meet(defaults[name], rule.dimension).value != defaults[name].value
                    or _meet(ceilings[name], rule.dimension).value != ceilings[name].value):
                raise ProviderDenied('Company policy exceeds its lock.')
    ignored, accepted, displaced = [], [], set()
    exception_ids = set()
    for exception in sorted(bundle.exceptions, key=lambda item: item.exception_id):
        if (type(exception) is not PolicyException or exception.tenant != bundle.tenant
                or exception.subject != bundle.subject):
            raise ProviderDenied('Foreign or invalid policy exception.')
        if exception.exception_id in exception_ids:
            raise ProviderDenied('Duplicate policy exception.')
        exception_ids.add(exception.exception_id)
        if not _active(exception.starts_at_ms, exception.expires_at_ms, now):
            continue
        targets = [by_id.get(rule_id) for rule_id in exception.displaced_rule_ids]
        valid = (exception.dimension.name in defaults
                 and exception.dimension.kind == defaults[exception.dimension.name].kind
                 and all(target is not None and target.operation == 'restrict'
                         and target.dimension.name == exception.dimension.name
                         and not target.locked for target in targets))
        if valid and exception.actor_authority == 'team-admin':
            teams = set(exception.administered_teams) & memberships.keys()
            valid = (bool(teams) and all(target.tier == 'team' and target.owner in teams
                                        for target in targets))
            if valid:
                capped = _bounded_join(defaults[exception.dimension.name], exception.dimension,
                                       ceilings[exception.dimension.name], envelope[exception.dimension.name])
                valid = capped.value == exception.dimension.value
        elif valid:
            capped = _meet(exception.dimension, envelope[exception.dimension.name])
            valid = capped.value == exception.dimension.value
        if not valid:
            ignored.append(exception.exception_id)
            continue
        displaced.update(exception.displaced_rule_ids)
        accepted.append(exception)
    values = dict(defaults)
    applied = []
    for rule in active_rules:
        if rule.operation == 'grant':
            values[rule.dimension.name] = _bounded_join(
                values[rule.dimension.name], rule.dimension,
                ceilings[rule.dimension.name], envelope[rule.dimension.name])
            applied.append(rule.rule_id)
    for exception in accepted:
        values[exception.dimension.name] = _meet(
            _join(values[exception.dimension.name], exception.dimension),
            envelope[exception.dimension.name])
    for rule in active_rules:
        if rule.operation == 'restrict' and rule.rule_id not in displaced:
            values[rule.dimension.name] = _meet(values[rule.dimension.name], rule.dimension)
            applied.append(rule.rule_id)
    for name in values:
        values[name] = _meet(values[name], envelope[name])
    deadlines = [item.expires_at_ms for item in (*bundle.memberships, *active_rules, *accepted)
                 if item.expires_at_ms is not None and item.expires_at_ms > now]
    deadlines.extend(item.starts_at_ms for item in (*bundle.rules, *bundle.exceptions)
                     if item.starts_at_ms > now)
    deadlines.extend(item.starts_at_ms for item in bundle.memberships
                     if item.starts_at_ms > now)
    next_reevaluation = min(deadlines, default=2 ** 63 - 1)
    input_digest = sha256(_canonical(_bundle_value(bundle))).hexdigest()
    revisions = {bundle.revision}
    revisions.update(item.revision for item in memberships.values())
    revisions.update(item.revision for item in active_rules)
    revisions.update(item.revision for item in accepted)
    policy = NormalizedPolicy(bundle.tenant, bundle.tenant_epoch, bundle.subject,
                              now, next_reevaluation, input_digest,
                              tuple(sorted(revisions)),
                              tuple(values[name] for name in sorted(values)))
    policy.encode()
    ignored_ids = set(ignored)
    accepted_ids = {item.exception_id for item in accepted}
    rules_by_dimension = {name: [] for name in values}
    for rule in active_rules:
        rules_by_dimension[rule.dimension.name].append(rule)
    exceptions_by_dimension = {name: [] for name in values}
    for exception in sorted(bundle.exceptions, key=lambda value: value.exception_id):
        if (exception.dimension.name in exceptions_by_dimension
                and _active(exception.starts_at_ms, exception.expires_at_ms, now)
                and exception.exception_id in accepted_ids | ignored_ids):
            exceptions_by_dimension[exception.dimension.name].append(exception)
    explanations = []
    for name in sorted(values):
        named_rules = rules_by_dimension[name]
        grants = tuple(_rule_trace(item) for item in named_rules
                       if item.operation == 'grant')
        displaced_rules = tuple(_rule_trace(item) for item in named_rules
                                if item.rule_id in displaced)
        locks = tuple(_rule_trace(item) for item in named_rules
                      if item.operation == 'restrict' and item.rule_id not in displaced
                      and item.locked)
        restrictions = tuple(_rule_trace(item) for item in named_rules
                             if item.operation == 'restrict' and item.rule_id not in displaced
                             and not item.locked)
        named_exceptions = tuple(
            _exception_trace(item, 'ignored' if item.exception_id in ignored_ids else 'applied')
            for item in exceptions_by_dimension[name])
        if locks:
            decisive = 'lock'
        elif restrictions:
            decisive = 'restriction'
        elif any(item.state == 'applied' for item in named_exceptions):
            decisive = 'exception'
        elif grants:
            decisive = 'grant'
        else:
            decisive = 'company-default'
        explanations.append(DimensionExplanation(
            name, values[name].kind, values[name], defaults[name], ceilings[name],
            envelope[name], grants, restrictions, displaced_rules, locks,
            named_exceptions, decisive))
    explanation = PolicyExplanation(
        bundle.tenant, bundle.tenant_epoch, bundle.subject, now, input_digest,
        tuple(explanations))
    explanation.encode()
    return ResolvedPolicy(policy, tuple(sorted(applied)),
                          tuple(item.exception_id for item in accepted),
                          tuple(sorted(ignored)), explanation)
