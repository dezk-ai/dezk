"""The closed normalized policy of one subject and its canonical bytes (ADR 0012)."""
from dataclasses import dataclass

from .firecracker import ProviderDenied
from .managed_policy_contract import _canonical, _closed, _identifier, _integer, _uuid

MAX_NORMALIZED_POLICY_BYTES = 1024 * 1024
DIMENSION_TYPES = frozenset({
    'boolean', 'allowed-set', 'destination-set', 'ceiling', 'obligations',
    'visibility', 'expiry', 'retention', 'content-capture',
})
VISIBILITY = ('private', 'named', 'team', 'company')
CAPTURE = frozenset({'forbidden', 'disabled', 'required'})


def _string_set(value):
    if (type(value) is not list or len(value) > 4096
            or any(type(item) is not str for item in value)):
        raise ProviderDenied('Invalid normalized policy set.')
    for item in value:
        _identifier(item)
    if value != sorted(set(value)):
        raise ProviderDenied('Normalized policy sets must be unique and ordered.')
    return tuple(value)


def _value(kind, value):
    if kind == 'boolean':
        if type(value) is not bool:
            raise ProviderDenied('Invalid normalized boolean.')
        return value
    if kind in {'allowed-set', 'destination-set', 'obligations'}:
        return _string_set(value)
    if kind == 'ceiling':
        _integer(value)
        return value
    if kind == 'visibility':
        if value not in VISIBILITY:
            raise ProviderDenied('Invalid normalized visibility.')
        return value
    if kind == 'expiry':
        if value is not None:
            _integer(value)
        return value
    if kind == 'retention':
        _closed(value, {'minimum_ms', 'maximum_ms'})
        _integer(value['minimum_ms'])
        _integer(value['maximum_ms'])
        if value['minimum_ms'] > value['maximum_ms']:
            raise ProviderDenied('Impossible normalized retention interval.')
        return (value['minimum_ms'], value['maximum_ms'])
    if kind == 'content-capture':
        if value not in CAPTURE:
            raise ProviderDenied('Invalid normalized content capture state.')
        return value
    raise ProviderDenied('Unsupported normalized policy dimension.')


def _encoded_value(kind, value):
    if kind in {'allowed-set', 'destination-set', 'obligations'}:
        return list(value)
    if kind == 'retention':
        return {'minimum_ms': value[0], 'maximum_ms': value[1]}
    return value


@dataclass(frozen=True)
class Dimension:
    name: str
    kind: str
    value: object

    def __post_init__(self):
        _identifier(self.name)
        if self.kind not in DIMENSION_TYPES:
            raise ProviderDenied('Unsupported normalized policy dimension.')
        object.__setattr__(self, 'value', _value(self.kind, self.value))

    def encoded(self):
        return {'name': self.name, 'type': self.kind,
                'value': _encoded_value(self.kind, self.value)}


@dataclass(frozen=True)
class NormalizedPolicy:
    tenant: str
    tenant_epoch: str
    subject: str
    evaluation_time_ms: int
    next_reevaluation_ms: int
    input_sha256: str
    contributing_revisions: tuple
    dimensions: tuple

    def encode(self):
        _uuid(self.tenant)
        _uuid(self.tenant_epoch)
        _uuid(self.subject)
        _integer(self.evaluation_time_ms)
        _integer(self.next_reevaluation_ms)
        if self.next_reevaluation_ms < self.evaluation_time_ms:
            raise ProviderDenied('Normalized policy reevaluation is already stale.')
        if (type(self.input_sha256) is not str or len(self.input_sha256) != 64
                or any(item not in '0123456789abcdef' for item in self.input_sha256)):
            raise ProviderDenied('Invalid normalized policy input digest.')
        if (type(self.contributing_revisions) is not tuple
                or not self.contributing_revisions
                or len(self.contributing_revisions) > 4096):
            raise ProviderDenied('Invalid contributing policy revisions.')
        for revision in self.contributing_revisions:
            _integer(revision)
        if list(self.contributing_revisions) != sorted(set(self.contributing_revisions)):
            raise ProviderDenied('Contributing revisions must be unique and ordered.')
        if (type(self.dimensions) is not tuple or not self.dimensions
                or len(self.dimensions) > 1024
                or any(type(item) is not Dimension for item in self.dimensions)):
            raise ProviderDenied('Invalid normalized policy dimensions.')
        names = [item.name for item in self.dimensions]
        if names != sorted(set(names)):
            raise ProviderDenied('Normalized dimensions must be unique and ordered.')
        raw = _canonical({
            'schema': 1,
            'tenant': self.tenant,
            'tenant_epoch': self.tenant_epoch,
            'subject': self.subject,
            'evaluation_time_ms': self.evaluation_time_ms,
            'next_reevaluation_ms': self.next_reevaluation_ms,
            'input_sha256': self.input_sha256,
            'contributing_revisions': list(self.contributing_revisions),
            'dimensions': [item.encoded() for item in self.dimensions],
        })
        if len(raw) > MAX_NORMALIZED_POLICY_BYTES:
            raise ProviderDenied('Normalized policy is too large.')
        return raw
