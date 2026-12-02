"""One explicit Models prompt check through the existing administrative service.

The control plane never resolves a provider key or contacts its API.
These are application checks, not an operating-system boundary.
"""
import time

from django.conf import settings
from django.core.exceptions import ValidationError

from workspaces.service_rpc import rpc
from workspaces.denials import CATALOG, checked
from workspaces.firecracker import ProviderDenied
from workspaces.model_endpoint_transport import endpoint_is_loopback

PROMPT = 'Reply with the single word OK.'
OUTPUT_LIMIT = 1024
REPLY_LIMIT = 2000


def run_prompt_test(member, record):
    """A closed status and bounded plain text; never a key or provider error body."""
    from .admin_commands import AdminCommandError, AdminRoundGrant
    from .admin_round_client import (GRANT_SECONDS, ROUND_WAIT, grant_fields, new_task, reply_checked,
                                     round_reserve, selection_rates, request_fields, wire_grant)
    from .capabilities import current_member
    from .model_endpoints import _administrator, current_model_endpoints, endpoint_answer
    from .model_access import allowed
    from .models import ModelEndpoint
    member = current_member(member)
    _administrator(member)
    if (record.organization_id != member.organization_id or not record.enabled
            or record.pk not in {row.pk for row in current_model_endpoints(member.organization)}):
        raise ValidationError('This model changed. Reload Models before testing it.')
    if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
        raise ValidationError('Company security restrictions do not permit testing this model.')
    if not settings.ADMIN_ROUND_SOCKET or type(settings.ADMIN_ROUND_UID) is not int:
        return {'status': 'failed', 'message': 'The prompt test service is unavailable. Try again later.'}
    endpoint = endpoint_answer(record)
    if record.kind == ModelEndpoint.Kind.OLLAMA and endpoint_is_loopback(endpoint):
        # ADR 0076: its computation needs the host model gate, which the test service does not hold.
        return {'status': 'not-run', 'message': 'Prompt testing is unavailable for an Ollama server on this host.'}
    endpoint['max_output_tokens'] = min(endpoint['max_output_tokens'], OUTPUT_LIMIT)
    selection = {'tenant': str(member.organization_id), 'revision': record.revision,
                 'transport': 'endpoint', 'local_model': None, 'endpoint': endpoint}
    context = {'instructions': 'This is a model connection test. Return a short plain text answer.',
               'messages': [{'role': 'user', 'content': PROMPT}], 'tools': []}
    now = int(time.time())
    further = grant_fields(member)
    rates = selection_rates(member.organization, selection)
    try:
        reserve = round_reserve(selection, context, now, rates)
    except AdminCommandError:
        return {'status': 'failed', 'message': 'The prompt test exceeds the allowed cost reservation.'}
    grant = AdminRoundGrant(company=str(member.organization_id), membership=str(member.pk),
        role_revision=member.role_revision, selection_revision=record.revision, task=new_task(), round=1,
        reserve_micro_usd=reserve, expires_at=now + GRANT_SECONDS, further=further, rates=rates)
    request = {'action': 'round', 'grant': wire_grant(grant), 'selection': selection,
               'key': None, 'context': context, 'prompt_test': True}
    try:
        request.update(request_fields(grant.company))
        answer = reply_checked(rpc(settings.ADMIN_ROUND_SOCKET, request,
                                   expected_uid=settings.ADMIN_ROUND_UID, wait=ROUND_WAIT))
    except (ProviderDenied, OSError, AdminCommandError) as exc:
        diagnostic = checked(getattr(exc, 'diagnostic', None))
        code = diagnostic['code']
        return {'status': 'failed', 'message': CATALOG[code][1] if code != 'turn-failed' else
                'The prompt test did not finish. Check the model settings and try again.', 'code': code}
    if answer.get('truncated'):
        return {'status': 'failed', 'message': 'The model reached the test response limit before finishing.'}
    if answer.get('tool_calls'):
        return {'status': 'failed', 'message': 'The model returned a tool call instead of a text answer.'}
    text = answer.get('text', '').strip()
    if not text:
        return {'status': 'failed', 'message': 'The model returned no text within the test response limit.'}
    return {'status': 'passed', 'response': text[:REPLY_LIMIT], 'shortened': len(text) > REPLY_LIMIT}
