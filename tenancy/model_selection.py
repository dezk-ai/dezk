"""Selecting a tenant's model from the Company drawer's Models tab.

ADR 0074 extends ADR 0070's registry pattern: a security administrator writes
an immutable revision naming the model the tenant's bots answer with. ADR 0076
makes that one of the tenant's own registered endpoints, and ADR 0200 removed
the built-in choices (Platform default, the Local pins, the former host pin and
Anthropic direct): a selection names a registered endpoint, or the company has no model.
The runtime asks the control plane for the newest revision before each turn.
Nothing here starts, stops or reaches a model; the page only records the choice.
"""
from .capability_contract import Capability as C
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from .models import Membership, ModelEndpoint, ModelSelection, Organization

SELECTION_ROLES = (Membership.Role.SECURITY_ADMIN,)



def no_model_text():
    """The plain notice for a company without a model (ADR 0200)."""
    from workspaces.denials import CATALOG
    return CATALOG['no-company-model'][1]


def current_model_selection(organization):
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    return organization.model_selections.order_by('-revision').first()


def company_model_name(organization):
    """The display name of the company's selected model, or '' when it has none.
    The assistants' About sections show it; it comes from the server, never the client."""
    record = current_model_selection(organization)
    if record is None or record.transport != ModelSelection.Transport.ENDPOINT or record.endpoint_id is None:
        return ''
    return record.endpoint.name


def selection_available(record):
    """Whether this deployment serves the selection: True, False, or None when
    there is no usable selection."""
    if record is None or record.transport != ModelSelection.Transport.ENDPOINT:
        return None
    if record.endpoint is not None and record.endpoint.key_id is not None:
        # ADR 0076: a keyed endpoint needs the custody of model-provider keys,
        # which the launcher names when it runs (the key form's socket).
        return bool(settings.MODEL_PROVIDER_KEYS_ENABLED)
    return True


def _administrator(member):
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or not member.has_capability(C.MODELS)):
        raise ValidationError('Model selection requires a Company administrator.')


@transaction.atomic
def select_model(member, *, transport, local_model='', endpoint=None):
    """Record a new immutable revision of the tenant's model selection.

    `endpoint` names one of the tenant's registered endpoint revisions (its
    id): it must be the newest revision of its label, enabled, and (an Ollama
    endpoint) tested once so its digest is recorded, or (a keyed endpoint)
    still hold an active key. ADR 0200: no other transport can be chosen."""
    _administrator(member)
    if transport != ModelSelection.Transport.ENDPOINT or (isinstance(local_model, str) and local_model.strip()):
        raise ValidationError('Choose one of the registered models.')
    from .model_endpoints import is_current, selectable
    try:
        chosen = ModelEndpoint.objects.select_related('key').get(pk=endpoint, organization_id=member.organization_id)
    except (ModelEndpoint.DoesNotExist, ValueError, ValidationError, TypeError):
        raise ValidationError('Choose one of the registered models.') from None
    if not is_current(chosen):
        raise ValidationError('That endpoint revision has been replaced; choose the current one.')
    ok, reason = selectable(chosen)
    if not ok:
        raise ValidationError(f'The endpoint {chosen.name} cannot be selected: {reason}.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    _administrator(member)
    from .model_access import allowed
    if not allowed(organization, f'endpoint:{chosen.pk}'):
        raise ValidationError('Company security restrictions do not permit this model.')
    current = current_model_selection(organization)
    if current is None or current.endpoint is None or current.endpoint.label != chosen.label:
        from .model_endpoints import endpoint_lifecycles
        lc = (endpoint_lifecycles(organization, [chosen]).get(str(chosen.pk)) or {})
        state = lc.get('lifecycle', 'active')
        if state == 'retired':
            raise ValidationError(f'The endpoint {chosen.name} is retired and cannot be selected.')
        if state == 'retiring':
            date_note = f" on {lc['retires_on']}" if lc.get('retires_on') else ''
            raise ValidationError(f'The endpoint {chosen.name} is retiring{date_note} and cannot be selected as a new company default.')
        if state == 'legacy':
            raise ValidationError(f'The endpoint {chosen.name} is legacy and cannot be selected as a new company default.')
    record = ModelSelection(
        organization=organization,
        revision=1 if current is None else current.revision + 1,
        transport=ModelSelection.Transport.ENDPOINT, local_model='', endpoint=chosen, created_by=member)
    record.save()
    return record
