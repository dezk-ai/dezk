"""Selecting the company's review model (ADR 0083 amendment, 2026-10-02).

A security administrator chooses one of the company's enabled, tested Anthropic
endpoints whose model is on the trusted supported list and which uses the
company's current Anthropic key, or clears the choice. Each change is an
immutable revision written through the authority outbox and recorded as a
restriction, like a review mode change. Without a review model the configurable
classes resolve to `off`; earlier review revisions are kept.

These are application guards over desired state. Nothing here reaches a model.
"""
from django.core.exceptions import ValidationError
from django.db import transaction

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from workspaces.firecracker import ProviderDenied
from workspaces.review_model import (REVIEW_API_ORIGIN, SUPPORTED_REVIEW_MODELS, profile_digest)

from .groups import administrator
from .capability_contract import Capability as C
from .model_endpoints import current_model_endpoints, is_current, last_test
from .model_provider_keys import current_version
from .models import Membership, ModelEndpoint, ModelEndpointTest, ModelProviderKey, Organization, ReviewModelSelection


def current_review_model_selection(organization):
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    return organization.review_model_selections.select_related('endpoint__key').order_by('-revision').first()


def selected_review_endpoint(organization):
    """The endpoint revision the company's current review model names, or None."""
    current = current_review_model_selection(organization)
    return None if current is None else current.endpoint


def eligibility(record, organization=None):
    """Whether this endpoint revision may be selected as the review model, and why not otherwise."""
    organization = organization or record.organization
    from .model_access import allowed
    if not allowed(organization,f'endpoint:{record.pk}'):
        return False,'blocked by company model security restrictions'
    if record.organization_id != organization.pk or record.kind != ModelEndpoint.Kind.ANTHROPIC:
        return False, 'not an Anthropic endpoint'
    if record.model not in SUPPORTED_REVIEW_MODELS:
        return False, 'its model is not a supported review model'
    if record.base_url != REVIEW_API_ORIGIN:
        return False, 'it does not use the Anthropic API'
    if not record.enabled:
        return False, 'disabled'
    if not is_current(record):
        return False, 'replaced by a newer revision'
    # ADR 0199: any named Anthropic key serves, at its current version.
    if record.key is None or record.key.provider != 'anthropic':
        return False, 'the company has no current Anthropic key'
    if current_version(record.key.named_key) != record.key:
        return False, 'it does not use the company\'s current Anthropic key'
    test = last_test(record)
    if test is None or test.outcome != ModelEndpointTest.Outcome.REACHABLE:
        return False, 'Test required'
    return True, ''


def review_endpoint_choices(organization):
    """Every current Anthropic endpoint with whether it may be the review model."""
    rows = []
    for record in current_model_endpoints(organization):
        if record.kind != ModelEndpoint.Kind.ANTHROPIC:
            continue
        ok, reason = eligibility(record, organization)
        rows.append({'record': record, 'eligible': ok, 'reason': reason})
    return rows


@transaction.atomic
def select_review_model(member, *, endpoint, expected_revision=None):
    """Write one immutable review model revision, or clear it with ``endpoint=None``."""
    member = administrator(member, C.MODELS)
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    Membership.objects.select_for_update().get(pk=member.pk)
    member = administrator(member, C.MODELS)
    current = current_review_model_selection(organization)
    if expected_revision != (None if current is None else current.revision):
        raise ValidationError('The review model changed. Reload before saving.')
    chosen = None
    if endpoint is not None:
        if not ModelProviderKey.objects.filter(organization=organization, provider='anthropic',
                                               state=ModelProviderKey.State.ACTIVE).exists():
            raise ValidationError('Register the company\'s Anthropic API key before choosing a review model.')
        try:
            chosen = ModelEndpoint.objects.select_related('key').get(
                pk=endpoint.pk if isinstance(endpoint, ModelEndpoint) else endpoint,
                organization_id=organization.pk)
        except (ModelEndpoint.DoesNotExist, ValueError, TypeError, ValidationError):
            raise ValidationError('Choose one of the listed review model endpoints.') from None
        ok, reason = eligibility(chosen, organization)
        if not ok:
            raise ValidationError(f'The endpoint {chosen.name} cannot be the review model: {reason}.')
    previous = None if current is None else current.endpoint_id
    if (None if chosen is None else chosen.pk) == previous:
        return current
    if chosen is None and previous is not None and not member.has_capability(C.SECURITY):
        raise ValidationError('A Security administrator must disable automated review.')
    record = reserve_authority_change(
        organization_id=organization.pk,
        kind=AuthorityRecord.Kind.RESTRICTION,
        payload={
            'schema': 1,
            'operation': 'review-model-update',
            'actor': str(member.pk),
            'previous_revision': None if current is None else current.revision,
            'endpoint': None if chosen is None else str(chosen.pk),
            'model': None if chosen is None else chosen.model,
        },
    )
    return ReviewModelSelection.objects.create(
        organization=organization, revision=record.revision, endpoint=chosen, created_by=member)


def published_review_model(organization):
    """The node document's ``review_model`` entry: the selected endpoint revision,
    model, profile digest and key reference, never key bytes; None without one.

    A selection whose key was later retired is still published; the reviewer
    then cannot resolve the key, so required review holds and advisory review
    records unavailable (ADR 0083 failure rules).
    """
    endpoint = selected_review_endpoint(organization)
    if endpoint is None:
        return None
    from .model_access import allowed
    if not allowed(organization,f'endpoint:{endpoint.pk}'):
        raise ProviderDenied('The selected reviewer is blocked by company model security restrictions. Choose an approved reviewer.')
    key = endpoint.key
    if key is None or endpoint.model not in SUPPORTED_REVIEW_MODELS:
        # Selection refuses both; a row that has neither cannot be published.
        raise ProviderDenied('The selected review model is unavailable.')
    return {'endpoint_revision': str(endpoint.pk), 'model': endpoint.model,
            'profile_digest': profile_digest(endpoint.model),
            'key': {'handle': str(key.handle), 'provider_workspace': key.provider_workspace,
                    'key_id': key.key_id, 'key_version': key.key_version}}
