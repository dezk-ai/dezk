"""Shared validation for managed-policy identifiers, revisions and canonical bytes."""
import re

from .firecracker import ProviderDenied
from .identifiers import bounded_int, canonical_json, canonical_uuid

_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,255}\Z')


def _uuid(value):
    return canonical_uuid(value, ProviderDenied, 'Invalid policy binding.')


def _integer(value):
    return bounded_int(value, ProviderDenied, 'Invalid policy revision or time.', maximum=2 ** 63 - 1)


def _closed(value, fields):
    if type(value) is not dict or set(value) != set(fields):
        raise ProviderDenied('Unsupported policy payload shape.')


def _identifier(value):
    if type(value) is not str or not _IDENTIFIER.fullmatch(value):
        raise ProviderDenied('Invalid policy payload identifier.')


def _canonical(value):
    return canonical_json(value, ProviderDenied, 'Policy payload is not canonical JSON.')
