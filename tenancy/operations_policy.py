"""Initialize a missing policy through the company Security page.

These application guards do not grant access to a member computer.
The existing publication and broker checks still apply.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Membership, Organization, PolicyProfile
from . import audit_sink
from .company_defaults import default_operations_policy


@transaction.atomic
def initialize(member):
    Organization.objects.select_for_update().get(pk=member.organization_id)
    actor = Membership.objects.select_for_update().filter(
        pk=member.pk, organization_id=member.organization_id,
        status=Membership.Status.ACTIVE, user__is_active=True).first()
    if actor is None or not actor.has_role(Membership.Role.SECURITY_ADMIN):
        raise ValidationError('Only an active security administrator can initialize the operations policy.')
    if PolicyProfile.objects.filter(organization_id=actor.organization_id).exists():
        return None
    audit_sink.reserve_then_record(audit_sink.composed('policy.operations.initialize', {
        'tenant': str(actor.organization_id), 'member': str(actor.pk), 'outcome': 'succeeded'},
        audit_sink.records()))
    return default_operations_policy(actor.organization, actor=actor.pk)
