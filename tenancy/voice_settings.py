"""A company's voice settings and the dictation route (ADR 0305).

The chat page reads `shell(member)`: which browser voices it may offer for read-aloud, and whether dictation is on.
A company administrator with the Models capability changes the settings on the Models tab.
Read-aloud uses the browser's own speech synthesis; Dezk makes no network call for it.
An online browser voice sends the reply text to the browser vendor, so a company can offer local voices only, or no
browser voices.

Dictation is off by default. When an administrator turns it on, they choose a company model key of the `openai-api`
kind (the OpenAI API) or of the `openai` kind (an OpenAI-compatible server and its URL), and the transcription model.
`speech_transcribe` takes one clip of a member: it refuses before it reads the audio when dictation is off, reserves
audit, asks the edition's allowance (none in the open edition), sends the clip with the endpoint to the
model-selection registry, which resolves the key and calls the provider, records the exact outcome without audio or
text, and answers the text. The clip exists only in memory.
These are application guards, not boundaries. The key store is the boundary of the key: this process never reads it.
"""
import base64
import json
import logging
import math
import os
from typing import Protocol

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from django.conf import settings

from workspaces.firecracker import ProviderDenied
from .capability_contract import Capability as C
from .models import ModelKey, ModelProviderKey, SpeechSetting

logger = logging.getLogger(__name__)
SPEECH_ACTION = 'speech.transcribe'
KEY_KINDS = (ModelProviderKey.Provider.OPENAI_API, ModelProviderKey.Provider.OPENAI)
# Suggestions only; the administrator names the model that the endpoint serves.
SUGGESTED_MODELS = {ModelProviderKey.Provider.OPENAI_API: 'gpt-4o-mini-transcribe',
                    ModelProviderKey.Provider.OPENAI: 'whisper-1'}
CLIP_TYPES = {'audio/webm': 'webm', 'audio/mp4': 'mp4'}
# The registry's answer comes within the provider deadline; the socket wait covers it.
TRANSCRIBE_WAIT = 40
# One plain sentence for each failure class; the member can always type instead.
FAILURE_TEXT = {
    'timeout': 'The speech service took too long. Try a shorter recording, or type your message.',
    'unreachable': 'The speech service did not answer. Try again, or type your message.',
    'tls-refused': 'The speech service could not be reached securely. Ask your company administrator to check the dictation settings.',
    'key-refused': 'The speech service refused the company key. Ask your company administrator to check the dictation key.',
    'key-unavailable': 'The dictation key is not available. Ask your company administrator to check the dictation key.',
    'refused': 'The speech service could not use this recording. Try again, or type your message.',
    'provider-error': 'The speech service had a problem. Try again, or type your message.',
    'malformed': 'The speech service gave an answer that Dezk cannot read. Try again, or type your message.',
    'busy': 'Dictation is busy. Try again in a moment, or type your message.',
}
# The status of a provider failure: a proxy in front of Dezk (such as Cloudflare) replaces the body of a 502 or 504
# with its own page, and the member then sees no reason; a 424 keeps the plain sentence.
PROVIDER_FAILED = 424
# Failure classes after which no provider call took place: the edition's allowance gives the seconds back.
NO_CALL = ('key-unavailable', 'busy')


class SpeechAllowance(Protocol):
    """The ``speech_records`` part that an edition extension can give (ADR 0305 section 5). The open edition gives
    none and has no allowance. ``reserve`` adds the clip's seconds to the company's use of the day and answers False,
    adding nothing, when they pass its allowance; ``release`` gives the seconds back when no provider call took place.
    Both run before or after the registry call, never inside a transaction of this route."""

    def reserve(self, organization_id, seconds: int) -> bool: ...

    def release(self, organization_id, seconds: int) -> None: ...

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


def _row(organization_id):
    return SpeechSetting.objects.filter(organization_id=organization_id).select_related('key', 'organization').first()


def dictation_endpoint(organization_id, row=None):
    """The endpoint that a clip of this company goes to, or None when dictation is off or cannot work: no current key
    version, or a provider origin that company security does not permit. Never a secret: the key reference names the
    key store handle only."""
    row = _row(organization_id) if row is None else row
    if row is None or not row.dictation or row.key is None or row.key.deleted_at is not None or not row.model:
        return None
    from .model_access import origin_allowed
    from .model_provider_keys import current_version
    version = current_version(row.key)
    if version is None or not origin_allowed(row.organization, row.base_url):
        return None
    return {'provider': row.key.provider, 'base_url': row.base_url, 'model': row.model,
            'key': {'handle': str(version.handle), 'provider_workspace': version.provider_workspace,
                    'key_id': version.key_id, 'key_version': version.key_version}}


def shell(member):
    """What the chat page of this member may offer; display data only. The route checks again."""
    if member is None:
        return {'browser_voices': BROWSER_VOICES.OFF, 'dictation': False}
    row = _row(member.organization_id)
    return {'browser_voices': row.browser_voices if row else BROWSER_VOICES.LOCAL_AND_ONLINE,
            'dictation': dictation_endpoint(member.organization_id, row) is not None}


def snapshot(member):
    """The voice card of the Models tab."""
    from workspaces.model_endpoint import OPENAI_API_BASE
    row = _row(member.organization_id)
    keys = ModelKey.objects.filter(organization_id=member.organization_id, provider__in=KEY_KINDS).order_by('name')
    return {'browser_voices': row.browser_voices if row else BROWSER_VOICES.LOCAL_AND_ONLINE,
            'browser_voice_choices': [{'value': value, 'label': label, 'help': BROWSER_VOICE_HELP[value]}
                                      for value, label in BROWSER_VOICES.choices],
            'dictation': bool(row and row.dictation), 'key': str(row.key_id) if row and row.key_id else '',
            'base_url': row.base_url if row else '', 'model': row.model if row else '',
            'working': dictation_endpoint(member.organization_id, row) is not None,
            'keys': [{'id': str(key.pk), 'name': key.name, 'provider': key.provider,
                      'kind': ModelProviderKey.Provider(key.provider).label} for key in keys],
            'openai_api_base': OPENAI_API_BASE, 'suggested_models': dict(SUGGESTED_MODELS)}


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


def _locked_row(actor):
    return (SpeechSetting.objects.select_for_update().filter(organization_id=actor.organization_id).first()
            or SpeechSetting(organization_id=actor.organization_id))


def set_dictation(actor, enabled, key, base_url, model):
    """Save the dictation switch and its endpoint. Turning dictation on needs a key of a matching kind, a permitted
    base URL and a model; turning it off keeps the endpoint for later."""
    from workspaces.model_endpoint import EndpointInvalid, OPENAI_API_BASE, normalized_base_url
    from workspaces.speech_transcription import model_checked
    from .model_access import origin_allowed
    from .model_provider_keys import named_key_checked
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    row = _locked_row(actor)
    named = None
    if key not in (None, ''):
        named = named_key_checked(actor, key)
        if named.provider not in KEY_KINDS:
            raise ValidationError('Choose an OpenAI API key or an OpenAI-compatible key.')
    if named is not None and named.provider == ModelProviderKey.Provider.OPENAI_API:
        base_url = OPENAI_API_BASE
    elif base_url not in (None, ''):
        try:
            base_url = normalized_base_url(base_url, allow_path=True)
        except EndpointInvalid as exc:
            raise ValidationError(str(exc)) from None
        if base_url == OPENAI_API_BASE:
            raise ValidationError('For the OpenAI API, choose an OpenAI API key.')
    else:
        base_url = ''
    model = model.strip() if isinstance(model, str) else ''
    if model:
        try:
            model_checked(model)
        except ProviderDenied:
            raise ValidationError('Enter the model name without spaces, at most 128 characters.') from None
    if enabled:
        if named is None:
            raise ValidationError('Choose the company key that dictation uses.')
        if not base_url:
            raise ValidationError('Enter the URL of the OpenAI-compatible server.')
        if not model:
            raise ValidationError('Enter the transcription model, such as ' + SUGGESTED_MODELS[named.provider] + '.')
        if not origin_allowed(actor.organization, base_url):
            raise ValidationError('Company security restrictions do not permit this provider origin.')
    row.dictation, row.key, row.base_url, row.model, row.updated_by = enabled, named, base_url, model, actor
    row.save()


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
    dictation = {'dictation', 'key', 'base_url', 'model'}
    if (not isinstance(body, dict) or not body or not body.keys() <= {'browser_voices', *dictation}
            or (body.keys() & dictation and not dictation <= body.keys())):
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.MODELS)
            if 'browser_voices' in body:
                set_browser_voices(actor, body['browser_voices'])
            if 'dictation' in body:
                set_dictation(actor, body['dictation'], body['key'], body['base_url'], body['model'])
    except ValidationError as exc:
        return JsonResponse({'error': '; '.join(exc.messages)}, status=400)
    return JsonResponse(snapshot(actor))


def _allowance() -> SpeechAllowance | None:
    """The edition's speech allowance part (:class:`SpeechAllowance`), or None in the open edition. A part without
    both operations refuses (``EditionRefused``) before anything is reserved."""
    from workspaces.edition import EditionRefused
    from workspaces.extensions import provided
    part = provided('speech_records')
    if part is not None and not all(callable(getattr(part, name, None)) for name in ('reserve', 'release')):
        raise EditionRefused('The speech_records part is malformed.')
    return part


def _registry(request):
    from workspaces.service_rpc import rpc
    from workspaces.speech_transcription import answer_checked
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ProviderDenied('The model registry is not configured.')
    peer_uid = settings.MODEL_SELECTION_REGISTRY_UID
    if peer_uid is None:
        peer_uid = os.getuid()
    return answer_checked(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request, expected_uid=peer_uid,
                              wait=TRANSCRIBE_WAIT, response_limit=256 * 1024))


def _refused(text, status):
    return JsonResponse({'error': text}, status=status)


@never_cache
@require_POST
def speech_transcribe(request):
    """ADR 0305 section 3: one dictation clip of the signed-in member, answered as text for the composer.

    The order: the member and the company setting, then the declared size, type and length, all before the body is
    read; then the body and its container; then the audit reservation, the edition's allowance, the registry call
    with its deadline, and the exact outcome. The outcome names the endpoint, the model, the clip seconds, the text
    size and the failure class, never the audio or the text. The clip is dropped when the request ends."""
    from workspaces.speech_transcription import MAX_CLIP_BYTES, MAX_CLIP_SECONDS, container_of
    from . import audit_sink
    from .views import selected
    member = selected(request) if request.user.is_authenticated else None
    if member is None:
        return _refused('Sign in again to use dictation.', 401)
    endpoint = dictation_endpoint(member.organization_id)
    if endpoint is None:
        return _refused('Dictation is off for your company.', 404)
    try:
        size = int(request.META.get('CONTENT_LENGTH') or 0)
        seconds = float(request.headers.get('X-Clip-Seconds', ''))
    except ValueError:
        return _refused('The recording was not understood.', 400)
    container = CLIP_TYPES.get(request.content_type)
    if not 0 < size <= MAX_CLIP_BYTES or not math.isfinite(seconds) or not 0 < seconds <= MAX_CLIP_SECONDS + 1:
        return _refused(f'A recording can be at most {MAX_CLIP_SECONDS} seconds and 4 MiB.', 413)
    if container is None:
        return _refused('This browser records in a format that dictation does not take.', 415)
    language = request.headers.get('X-Clip-Language') or None
    if language is not None and not (len(language) == 2 and language.isalpha() and language.islower()):
        language = None
    clip = request.read(MAX_CLIP_BYTES + 1)
    if len(clip) != size or container_of(clip) != container:
        return _refused('The recording was not understood.', 400)
    composer = audit_sink.records()
    # The edition's part is checked before anything is reserved; the open edition has none.
    from workspaces.edition import EditionRefused
    try:
        allowance = _allowance()
    except EditionRefused:
        logger.warning('Dictation refused: the edition gives a malformed speech_records part.')
        return _refused('Dictation is not available right now. Try again, or type your message.', 503)
    fields = {'tenant': str(member.organization_id), 'member': str(member.pk), 'endpoint': endpoint['base_url'],
              'model': endpoint['model'], 'key_version': endpoint['key']['key_version'],
              'clip_seconds': math.ceil(seconds), 'clip_bytes': size, 'request': base64.b32encode(os.urandom(10)).decode(),
              # Every record of a clip names the same fields, so an edition composer reads one shape; unused ones are None.
              'failure': None, 'text_chars': None}
    try:
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'reserved'}, composer), required=True)
    except audit_sink.AuditUnavailable:
        return _refused('Dictation is not available right now. Try again, or type your message.', 503)
    # Only a literal True admits the clip: any other answer of the part refuses it.
    if allowance is not None and allowance.reserve(member.organization_id, math.ceil(seconds)) is not True:
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'refused', 'failure': 'allowance'},
                                            composer))
        return _refused("Your company has used today's dictation allowance. Type your message instead.", 429)
    try:
        answer = _registry({'action': 'transcribe', 'tenant': str(member.organization_id), 'endpoint': endpoint,
                            'clip': base64.b64encode(clip).decode(), 'container': container, 'language': language})
    except (ProviderDenied, OSError, ValueError) as exc:
        logger.warning('Dictation registry call failed: %s', type(exc).__name__)
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'unknown'}, composer))
        return _refused(FAILURE_TEXT['unreachable'], PROVIDER_FAILED)
    finally:
        del clip
    if answer['outcome'] != 'succeeded':
        if allowance is not None and answer['failure'] in NO_CALL:
            allowance.release(member.organization_id, math.ceil(seconds))
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'failed', 'failure': answer['failure']},
                                            composer))
        return _refused(FAILURE_TEXT[answer['failure']], PROVIDER_FAILED)
    text = answer['text']
    audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'succeeded', 'text_chars': len(text)},
                                        composer))
    return JsonResponse({'text': text})
