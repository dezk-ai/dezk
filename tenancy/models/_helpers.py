"""Shared model default/validator callables kept under the ``tenancy.models`` module path."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone


LABEL_CHARACTERS = re.compile(r'[^A-Za-z0-9._-]')


def _canonical_uuid_list(value, label, *, required=False):
    if (not isinstance(value, list) or required and not value
            or any(not isinstance(item, str) for item in value)
            or value != sorted(set(value))):
        raise ValidationError(f"{label} must be a canonical UUID list.")
    try:
        canonical = [str(uuid.UUID(item)) for item in value]
    except ValueError as exc:
        raise ValidationError(f"{label} must be a canonical UUID list.") from exc
    if canonical != value:
        raise ValidationError(f"{label} must be a canonical UUID list.")
    return value


def connection_label(value):
    """A connection's name as a tool-name segment: the local part of an address
    keeps its letters, digits, dots, dashes and underscores; anything else is
    a dash; at most 63 characters (``connector_tools.ACCOUNT_LABEL``)."""
    local = value.split('@', 1)[0] if '@' in value else value
    label = LABEL_CHARACTERS.sub('-', local).strip('.-') or 'connection'
    return label[:63]


def default_model_key(organization, provider, created_by=None):
    """ADR 0199: the provider's default named key, created on first use."""
    from .ai_models import ModelKey, ModelProviderKey
    named = ModelKey.objects.filter(organization=organization, provider=provider, default=True).first()
    if named is not None:
        return named
    label = ModelProviderKey.Provider(provider).label
    taken = set(ModelKey.objects.filter(organization=organization).values_list("name", flat=True))
    name = label if label not in taken else next(f"{label} {n}" for n in range(2, 1000) if f"{label} {n}" not in taken)
    return ModelKey.objects.create(organization=organization, provider=provider, name=name,
                                   default=True, created_by=created_by)


def _is_uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False


def everyone_audience():
    from .connectors import Connector
    return Connector.EVERYONE


def _retention_changed(organization_id):
    """ADR 0229: the publisher sends the company's retention facts again at once."""
    from publication.authority_changes import record_changes
    record_changes([organization_id], 'retention')


# Keep Django migration serialization identical to the former single-file tenancy/models.py.
_canonical_uuid_list.__module__ = 'tenancy.models'
connection_label.__module__ = 'tenancy.models'
default_model_key.__module__ = 'tenancy.models'
_is_uuid.__module__ = 'tenancy.models'
everyone_audience.__module__ = 'tenancy.models'
_retention_changed.__module__ = 'tenancy.models'
