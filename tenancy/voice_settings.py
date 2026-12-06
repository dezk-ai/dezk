"""A company's voice settings (ADR 0305).

The chat page reads `shell(member)`: which browser voices it may offer for read-aloud.
A company administrator with the Models capability changes the settings on the Models tab.
Read-aloud uses the browser's own speech synthesis; Dezk makes no network call for it.
An online browser voice sends the reply text to the browser vendor, so a company can offer local voices only, or no
browser voices.
These are application guards, not boundaries: a member can still use another reader on the page text.
"""
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from .capability_contract import Capability as C
from .models import SpeechSetting

BROWSER_VOICES = SpeechSetting.BrowserVoices
BROWSER_VOICE_HELP = {
    BROWSER_VOICES.LOCAL_AND_ONLINE: 'Members can choose any voice of their browser. An online voice sends the reply '
                                     'text to the browser vendor.',
    BROWSER_VOICES.LOCAL_ONLY: 'Members can choose only voices that speak on their own device. A device with no local '
                               'voice shows no Listen button.',
    BROWSER_VOICES.OFF: 'The chat shows no Listen button and no Auto-read replies.',
}


def browser_voices(organization_id):
    """The company's browser voice setting, or the default when it has no row."""
    value = (SpeechSetting.objects.filter(organization_id=organization_id)
             .values_list('browser_voices', flat=True).first())
    return value or BROWSER_VOICES.LOCAL_AND_ONLINE


def shell(member):
    """What the chat page of this member may offer; display data only."""
    if member is None:
        return {'browser_voices': BROWSER_VOICES.OFF}
    return {'browser_voices': browser_voices(member.organization_id)}


def snapshot(member):
    """The voice card of the Models tab."""
    return {'browser_voices': browser_voices(member.organization_id),
            'browser_voice_choices': [{'value': value, 'label': label, 'help': BROWSER_VOICE_HELP[value]}
                                      for value, label in BROWSER_VOICES.choices]}


def set_browser_voices(actor, value):
    """Save which browser voices the chat page offers. Answers whether the value changed."""
    if value not in BROWSER_VOICES.values:
        raise ValidationError('Choose one of the listed browser voice settings.')
    row = SpeechSetting.objects.select_for_update().filter(organization_id=actor.organization_id).first()
    if row is not None and row.browser_voices == value:
        return False
    row = row or SpeechSetting(organization_id=actor.organization_id)
    row.browser_voices, row.updated_by = value, actor
    row.save()
    return True


@never_cache
@login_required
@require_POST
def company_voice_settings(request):
    """A company administrator with the Models capability changes the voice settings (ADR 0305)."""
    from .views import _people_editor, _people_locked_actor
    actor = _people_editor(request, C.MODELS)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    if not isinstance(body, dict) or not body or not body.keys() <= {'browser_voices'}:
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.MODELS)
            set_browser_voices(actor, body['browser_voices'])
    except ValidationError as exc:
        return JsonResponse({'error': '; '.join(exc.messages)}, status=400)
    return JsonResponse(snapshot(actor))
