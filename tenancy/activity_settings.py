"""Company activity settings and the member notice of ADR 0178.

The activity view shows metadata only. SHARED and NOT_SHARED are the one list
of what an activity viewer sees and never sees; the member notice and the
Admin Activity tab print them, and the activity view of an internal change returns
exactly the SHARED fields. An application guard, not a security boundary:
the role check is the gate.
"""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .capability_contract import Capability as C
from .models import ActivitySettingChange, Membership
from .role_authoring import active_role_members

RETENTION_DAYS = (1, 7, 30)
PRESENCE = ('presence', 'Whether you are active, idle, without a signal, or offline, and when you were last seen')
SHARED = (
    ('bot_state', 'Each of your agents: running, idle, scheduled, failed, or lost'),
    ('tool_names', 'The names of the tools an agent uses, such as "browser" or "web search"'),
    ('run_times', 'When each agent run starts and ends'),
    ('tokens', 'Tokens each run uses'),
    ('cost', 'The estimated cost of each run'),
    ('model', 'The model each agent uses'),
)
NOT_SHARED = (
    'Your messages and the agents’ answers',
    'Tool arguments, such as a search query or a web address',
    'Tool results',
    'Files',
    'Your screen or an agent’s screen',
    'Who looked at the activity view',
)


def shared_fields(organization):
    """The fields the activity view returns for this company, in order."""
    return ([PRESENCE] if organization.activity_presence else []) + list(SHARED)


def notice(organization):
    """What a member is told about the activity view of their company."""
    return {'presence': organization.activity_presence, 'retention_days': organization.activity_retention_days,
            'shared': [label for _, label in shared_fields(organization)], 'not_shared': list(NOT_SHARED)}


def set_presence(actor, enabled):
    """Turn people's presence on or off for activity viewers; bot activity stays on."""
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    organization = actor.organization
    if organization.activity_presence == enabled:
        return False
    previous = organization.activity_presence
    organization.activity_presence = enabled
    organization.save(update_fields=['activity_presence'])
    ActivitySettingChange.objects.create(organization=organization, actor=actor, setting='presence',
                                         previous='on' if previous else 'off', current='on' if enabled else 'off')
    return True


def set_retention(actor, days):
    """Set how many days back the activity view shows bot runs (ADR 0178)."""
    if type(days) is not int or days not in RETENTION_DAYS:
        raise ValidationError('Choose one of the listed retention periods.')
    organization = actor.organization
    if organization.activity_retention_days == days:
        return False
    previous = organization.activity_retention_days
    organization.activity_retention_days = days
    organization.save(update_fields=['activity_retention_days'])
    ActivitySettingChange.objects.create(organization=organization, actor=actor, setting='retention',
                                         previous=str(previous), current=str(days))
    return True


def snapshot(member):
    """The Admin Activity tab: settings, the current viewers, and the notice members see."""
    organization = member.organization
    viewers = active_role_members(organization, [Membership.Role.ACTIVITY_VIEWER]).select_related('user').order_by('user__email')
    return {'notice': notice(organization), 'retention_choices': list(RETENTION_DAYS),
            'viewers': [{'name': viewer.user.get_full_name() or viewer.user.email, 'email': viewer.user.email} for viewer in viewers]}


@never_cache
@login_required
@require_POST
def company_activity_settings(request):
    """A security administrator changes presence or retention (ADR 0178)."""
    from .views import _people_editor, _people_locked_actor
    actor = _people_editor(request, C.SECURITY)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    if not isinstance(body, dict) or not body.keys() <= {'presence', 'retention_days'} or not body:
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.SECURITY)
            if 'presence' in body:
                set_presence(actor, body['presence'])
            if 'retention_days' in body:
                set_retention(actor, body['retention_days'])
    except ValidationError as exc:
        return JsonResponse({'error': '; '.join(exc.messages)}, status=400)
    actor.organization.refresh_from_db(fields=['activity_presence', 'activity_retention_days'])
    return JsonResponse(snapshot(actor))
