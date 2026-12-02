"""Shared catalog administrator application guard.

This module does not grant database or broker authority.
"""
from django.core.exceptions import ValidationError

from .capability_contract import Capability as C
from .models import Membership


def require_catalog_administrator(member, message):
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or not member.has_capability(C.CATALOG)):
        raise ValidationError(message)
