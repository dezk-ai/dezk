"""Company model ceiling; published selection is still owner bound."""
from django.core.exceptions import ValidationError
from django.db import transaction
from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from workspaces.model_endpoint import normalized_base_url, EndpointInvalid
from .capabilities import require
from .capability_contract import Capability as C
from .models import ModelAccessPolicy, ModelEndpoint, Organization


UNRESOLVED = object()

def current(organization):
    return ModelAccessPolicy.objects.filter(organization=organization).order_by('-revision').first()


def _canonical_origin(value):
    if type(value) is not str:
        return None
    from urllib.parse import urlsplit
    parts = urlsplit(value)
    if parts.scheme and parts.netloc and parts.path:
        return f'{parts.scheme}://{parts.netloc}'
    return value


def origin_allowed(organization, origin):
    policy=current(organization)
    if policy is None or policy.allowed_origins is None:
        return True
    return type(policy.allowed_origins) is list and _canonical_origin(origin) in policy.allowed_origins


def allowed(organization, key, *, policy=UNRESOLVED, endpoint=None):
    if type(key) is not str:
        return False
    if policy is UNRESOLVED:
        policy = current(organization)
    if policy is None:
        return True
    company_id = getattr(organization, 'pk', organization)
    if policy.organization_id != company_id:
        return False
    if ((policy.allowed_models is not None and type(policy.allowed_models) is not list)
            or (policy.allowed_origins is not None and type(policy.allowed_origins) is not list)):
        return False
    if policy.allowed_models is not None and key not in policy.allowed_models:
        return False
    if policy.allowed_origins is None or not key.startswith('endpoint:'):
        return True
    if endpoint is None:
        try:
            endpoint = ModelEndpoint.objects.get(pk=key.removeprefix('endpoint:'), organization=organization)
        except (ValueError, ValidationError, ModelEndpoint.DoesNotExist):
            return False
    if (not isinstance(endpoint, ModelEndpoint) or endpoint.organization_id != company_id
            or key != f'endpoint:{endpoint.pk}'):
        return False
    return _canonical_origin(endpoint.base_url) in policy.allowed_origins


@transaction.atomic
def save(actor, *, expected_revision, allowed_models, allowed_origins):
    Organization.objects.select_for_update().get(pk=actor.organization_id)
    actor=require(actor,C.SECURITY)
    if expected_revision is not None and (type(expected_revision) is not int or expected_revision<1):
        raise ValidationError('Invalid model security revision.')
    policy=current(actor.organization)
    if expected_revision != (None if policy is None else policy.revision):
        raise ValidationError('Model security restrictions changed. Reload before saving.')
    from .group_model_policy import model_choices
    choices={row['key'] for row in model_choices(actor.organization,ignore_security=True)}
    if allowed_models is not None:
        if (type(allowed_models) is not list or len(allowed_models)>256
                or any(type(value) is not str or value not in choices for value in allowed_models)):
            raise ValidationError('Choose current company model identifiers.')
        allowed_models=sorted(set(allowed_models))
    if allowed_origins is not None:
        if type(allowed_origins) is not list or len(allowed_origins)>64:
            raise ValidationError('Choose at most 64 exact provider origins.')
        try:
            allowed_origins=sorted({normalized_base_url(value) for value in allowed_origins})
        except (EndpointInvalid,TypeError):
            raise ValidationError('Enter exact provider origins without paths.') from None
    if policy is not None and (policy.allowed_models,policy.allowed_origins)==(allowed_models,allowed_origins):
        return policy
    record=reserve_authority_change(organization_id=actor.organization_id,kind=AuthorityRecord.Kind.RESTRICTION,
        payload={'schema':1,'operation':'model-access-policy','actor':str(actor.pk),
                 'allowed_models':allowed_models,'allowed_origins':allowed_origins})
    return ModelAccessPolicy.objects.create(organization=actor.organization,revision=record.revision,
        allowed_models=allowed_models,allowed_origins=allowed_origins,created_by=actor)
