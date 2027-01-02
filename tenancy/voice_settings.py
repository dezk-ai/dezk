"""A company's voice settings and the dictation route (ADR 0305).

The chat page reads `shell(member)`: which browser voices it may offer for read-aloud, and whether dictation is on.
A company administrator with the Models capability changes the settings on the Voice tab of Admin.
Read-aloud uses the browser's own speech synthesis; Dezk makes no network call for it.
An online browser voice sends the reply text to the browser vendor, so a company can offer local voices only, or no
browser voices.

Dictation is off by default. When an administrator turns it on, they choose a company model key of the `openai-api`
kind (the OpenAI API) or of the `openai` kind (an OpenAI-compatible server and its URL), and the transcription model.
`speech_transcribe` takes one clip of a member: it refuses before it reads the audio when dictation is off, reserves
audit, asks the edition's allowance (none in the open edition), sends the clip with the endpoint to the
model-selection registry, which resolves the key and calls the provider, records the exact outcome without audio or
text, and answers the text. The clip exists only in memory.

The provider voice (slice 2) is off by default. When an administrator turns it on, with a key, an endpoint, a speech
model and a voice by the rules of the dictation key, "Listen" and "Auto-read replies" play audio that the host makes
in place of a browser voice. The chat edge reads the reply from the member's own conversation, makes its speech text
and sends one part of it to `speech_speak`, a route that only the edge reaches. That route has the order of a clip:
the member and the company setting, the audit reservation, the edition's allowance (estimated spoken seconds), the
registry call with its deadline, and the exact outcome without text or audio. It answers the MP3 audio.
These are application guards, not boundaries. The key store is the boundary of the key: this process never reads it.
"""
import base64
import json
import logging
import math
import os
import threading
import time
from datetime import date, datetime, timezone
from typing import Protocol

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from django.conf import settings

from workspaces.errors import ProviderDenied
from .capability_contract import Capability as C
from .models import ModelKey, ModelProviderKey, SpeechSetting

logger = logging.getLogger(__name__)
SPEECH_ACTION = 'speech.transcribe'
SPEAK_ACTION = 'speech.speak'
# ADR 0305 slice 2: the chat edge sets this header on the one request it makes to `speech_speak`; the edge's proxy
# refuses that path from a browser and passes no copy of the header (scripts/desktop_edge.py).
EDGE_SPEECH_HEADER = 'X-Dezk-Speech-Edge'
KEY_KINDS = (ModelProviderKey.Provider.OPENAI_API, ModelProviderKey.Provider.OPENAI)
# Suggestions only; the administrator names the model that the endpoint serves.
SUGGESTED_MODELS = {ModelProviderKey.Provider.OPENAI_API: 'gpt-4o-mini-transcribe',
                    ModelProviderKey.Provider.OPENAI: 'whisper-1'}
CLIP_TYPES = {'audio/webm': 'webm', 'audio/mp4': 'mp4', 'audio/wav': 'wav'}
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
    'credit-exhausted': 'The speech service account is out of credit. Ask your company administrator to add credit, or type your message.',
    'rate-limited': 'The speech service has too many requests now. Wait a moment and try again, or type your message.',
}
# The status of a provider failure: a proxy in front of Dezk (such as Cloudflare) replaces the body of a 502 or 504
# with its own page, and the member then sees no reason; a 424 keeps the plain sentence.
PROVIDER_FAILED = 424
# Failure classes after which no provider call took place: the edition's allowance gives the seconds back.
NO_CALL = ('key-unavailable', 'busy')
# ADR 0305 slice 2: one plain sentence for each failure class of the provider voice.
SPEAK_FAILURE_TEXT = {
    'timeout': 'The company voice took too long. Try again.',
    'unreachable': 'The company voice did not answer. Try again.',
    'tls-refused': 'The company voice could not be reached securely. Ask your company administrator to check the voice settings.',
    'key-refused': 'The company voice refused the company key. Ask your company administrator to check the voice key.',
    'key-unavailable': 'The voice key is not available. Ask your company administrator to check the voice key.',
    'refused': 'The company voice could not read this reply. Ask your company administrator to check the voice and model.',
    'provider-error': 'The company voice had a problem. Try again.',
    'malformed': 'The company voice gave audio that Dezk cannot play. Ask your company administrator to check the voice settings.',
    'busy': 'The company voice is busy. Try again in a moment.',
    'credit-exhausted': 'The company voice account is out of credit. Ask your company administrator to add credit.',
    'rate-limited': 'The company voice has too many requests now. Wait a moment and try again.',
}
# The registry's answer to `speak` comes within the provider deadline, as for a clip.
SPEAK_WAIT = TRANSCRIBE_WAIT


class SpeechAllowance(Protocol):
    """The ``speech_records`` part that an edition extension can give (ADR 0305 section 5). The open edition gives
    none and has no allowance. ``reserve`` adds the clip's seconds to the company's use of the day and answers False,
    adding nothing, when they pass its allowance; ``release`` gives the seconds back when no provider call took place.
    An edition may also provide ``reserve_stream(organization_id, seconds, request_id, ttl_seconds)`` and
    ``release_stream(organization_id, request_id, unused_seconds)`` to track and consume cross-request streaming
    reservations atomically in shared storage. Both run before or after the registry call, never inside a transaction
    of this route."""

    def reserve(self, organization_id, seconds: int) -> bool: ...
    # ADR 0305 slice 2: a part of provider speech output reserves its estimated spoken seconds the same way.

    def release(self, organization_id, seconds: int) -> None: ...

BROWSER_VOICES = SpeechSetting.BrowserVoices
DICTATION_ENGINES = SpeechSetting.DictationEngine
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


def local_dictation_enabled(row):
    """Whether this company enables on-device browser dictation (TinyASR, no host audio upload).
    A company with no SpeechSetting row defaults to on-device TinyASR."""
    return True if row is None else bool(row.dictation and row.dictation_engine == DICTATION_ENGINES.LOCAL)


def dictation_endpoint(organization_id, row=None):
    """The endpoint that a clip of this company goes to, or None when dictation is off, runs locally in the browser,
    or cannot work: no current key version, or a provider origin that company security does not permit. Never a secret:
    the key reference names the key store handle only."""
    row = _row(organization_id) if row is None else row
    if (row is None or not row.dictation or row.dictation_engine != DICTATION_ENGINES.PROVIDER
            or row.key is None or row.key.deleted_at is not None or not row.model):
        return None
    from .model_access import origin_allowed
    from .model_provider_keys import current_version
    version = current_version(row.key)
    if version is None or not origin_allowed(row.organization, row.base_url):
        return None
    return {'provider': row.key.provider, 'base_url': row.base_url, 'model': row.model,
            'key': {'handle': str(version.handle), 'provider_workspace': version.provider_workspace,
                    'key_id': version.key_id, 'key_version': version.key_version}}


def voice_endpoint(organization_id, row=None):
    """The endpoint and voice that a part of provider speech output of this company goes to, or None when the
    provider voice is off or cannot work, by the rules of :func:`dictation_endpoint`."""
    row = _row(organization_id) if row is None else row
    if (row is None or not row.provider_voice or row.voice_key is None or row.voice_key.deleted_at is not None
            or not row.voice_model or not row.voice_name):
        return None
    from .model_access import origin_allowed
    from .model_provider_keys import current_version
    version = current_version(row.voice_key)
    if version is None or not origin_allowed(row.organization, row.voice_base_url):
        return None
    return {'provider': row.voice_key.provider, 'base_url': row.voice_base_url, 'model': row.voice_model,
            'key': {'handle': str(version.handle), 'provider_workspace': version.provider_workspace,
                    'key_id': version.key_id, 'key_version': version.key_version}, 'voice': row.voice_name}


def shell(member):
    """What the chat page of this member may offer; display data only. The route checks again."""
    from workspaces.speech_output import voice_choices_for
    from workspaces.speech_stream import supports_streaming
    if member is None:
        return {'browser_voices': BROWSER_VOICES.OFF, 'dictation': False, 'dictation_engine': 'off',
                'provider_voice': False, 'voice_name': '', 'voice_choices': [], 'wake_word': False,
                'streaming_dictation': False}
    row = _row(member.organization_id)
    endpoint = dictation_endpoint(member.organization_id, row)
    local_on = local_dictation_enabled(row)
    dictation_on = endpoint is not None or local_on
    engine = 'local' if local_on else ('provider' if endpoint is not None else 'off')
    voice_ep = voice_endpoint(member.organization_id, row)
    return {'browser_voices': row.browser_voices if row else BROWSER_VOICES.LOCAL_AND_ONLINE,
            'dictation': dictation_on,
            'dictation_engine': engine,
            'provider_voice': voice_ep is not None,
            'voice_name': voice_ep['voice'] if voice_ep is not None else '',
            'voice_choices': voice_choices_for(voice_ep['provider'], voice_ep['model'], voice_ep['voice'],
                                               base_url=voice_ep['base_url'])
            if voice_ep is not None else [],
            'wake_word': bool(dictation_on and (row is None or row.wake_word)),
            'streaming_dictation': bool(endpoint is not None and supports_streaming(endpoint))}


def snapshot(member):
    """The Voice tab of Admin."""
    from workspaces.model_endpoint import OPENAI_API_BASE
    from workspaces.speech_output import SUGGESTED_MODELS as VOICE_MODELS, SUGGESTED_VOICE, voice_choices_for
    from workspaces.speech_stream import supports_streaming
    from .bootstrap_view import extended
    from .managed_ai_connect import is_managed_named_key, managed_ai_origin
    row = _row(member.organization_id)
    dictation_ep = dictation_endpoint(member.organization_id, row)
    voice_ep = voice_endpoint(member.organization_id, row)
    keys = (ModelKey.objects.filter(organization_id=member.organization_id, provider__in=KEY_KINDS)
            .prefetch_related('versions').order_by('name'))
    provider_urls = {}
    if str(getattr(settings, 'DEZK_MANAGED_AI_GATEWAY_URL', '') or '').strip():
        try:
            provider_urls['dezk-managed-ai'] = managed_ai_origin()
        except ValueError:
            pass
    payload = {'browser_voices': row.browser_voices if row else BROWSER_VOICES.LOCAL_AND_ONLINE,
               'browser_voice_choices': [{'value': value, 'label': label, 'help': BROWSER_VOICE_HELP[value]}
                                         for value, label in BROWSER_VOICES.choices],
               'dictation': True if row is None else bool(row.dictation),
               'dictation_engine': DICTATION_ENGINES.LOCAL if row is None else row.dictation_engine,
               'key': str(row.key_id) if row and row.key_id else '',
               'base_url': row.base_url if row else '', 'model': row.model if row else '',
               'working': local_dictation_enabled(row) or (dictation_ep is not None),
               'streaming_dictation': bool(dictation_ep is not None and supports_streaming(dictation_ep)),
               'keys': [{'id': str(key.pk), 'name': key.name, 'provider': key.provider,
                         'kind': ModelProviderKey.Provider(key.provider).label,
                         'managed': is_managed_named_key(
                             key, versions=sorted(key.versions.all(), key=lambda r: -r.key_version),
                         )} for key in keys],
               'openai_api_base': OPENAI_API_BASE, 'suggested_models': dict(SUGGESTED_MODELS),
               'managed_ai_tab': 'models',
               'managed_ai_tab_label': 'Manage in Models',
               # ADR 0305 slice 2: the provider voice, off by default.
               'provider_voice': bool(row and row.provider_voice),
               'voice_key': str(row.voice_key_id) if row and row.voice_key_id else '',
               'voice_base_url': row.voice_base_url if row else '', 'voice_model': row.voice_model if row else '',
               'voice_name': row.voice_name if row else '',
               'voice_working': voice_ep is not None,
               'voice_choices': voice_choices_for(voice_ep['provider'], voice_ep['model'], voice_ep['voice'],
                                                  base_url=voice_ep['base_url'])
               if voice_ep is not None else [],
               'suggested_voice_models': dict(VOICE_MODELS), 'suggested_voice': SUGGESTED_VOICE,
               # ADR 0312: always-on local wake-word standby, allowed by default when dictation is on.
               'wake_word': bool(row.wake_word) if row is not None else True}
    if provider_urls:
        payload['provider_urls'] = provider_urls
    return extended('voice_settings', payload, {'selected': member})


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


def _endpoint_checked(actor, enabled, key, base_url, model, use, suggested):
    """The key, base URL and model of a speech endpoint (dictation or the provider voice), checked by one rule: a
    key of a matching kind of the actor's company, a permitted base URL and a model. Turning it on needs all three;
    turning it off keeps them for later."""
    from workspaces.model_endpoint import EndpointInvalid, OPENAI_API_BASE, normalized_base_url
    from workspaces.speech_transcription import model_checked
    from .model_access import origin_allowed
    from .model_provider_keys import named_key_checked
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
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
            raise ValidationError(f'Choose the company key that {use} uses.')
        if not base_url:
            raise ValidationError('Enter the URL of the OpenAI-compatible server.')
        if not model:
            raise ValidationError(f'Enter the {"transcription" if use == "dictation" else "speech"} model, such as '
                                  + suggested[named.provider] + '.')
        if not origin_allowed(actor.organization, base_url):
            raise ValidationError('Company security restrictions do not permit this provider origin.')
    return named, base_url, model


def set_dictation(actor, enabled, key, base_url, model, *, engine=None):
    """Save the dictation switch, engine, and endpoint. Turning provider dictation on needs a key of a matching kind,
    a permitted base URL and a model; turning local dictation on needs no key; turning either off keeps the saved
    provider endpoint for later."""
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    chosen_engine = DICTATION_ENGINES.PROVIDER if engine is None else engine
    if chosen_engine not in DICTATION_ENGINES.values:
        raise ValidationError('Choose a speech provider or on-device dictation.')
    row = _locked_row(actor)
    if chosen_engine == DICTATION_ENGINES.LOCAL:
        row.dictation, row.dictation_engine, row.updated_by = enabled, DICTATION_ENGINES.LOCAL, actor
        row.save()
        return
    named, base_url, model = _endpoint_checked(actor, enabled, key, base_url, model, 'dictation', SUGGESTED_MODELS)
    row.dictation, row.dictation_engine = enabled, DICTATION_ENGINES.PROVIDER
    row.key, row.base_url, row.model, row.updated_by = named, base_url, model, actor
    row.save()


def set_provider_voice(actor, enabled, key, base_url, model, voice):
    """ADR 0305 slice 2: save the provider voice switch, its endpoint and its voice, by the rules of the dictation
    endpoint. Turning it on also needs a voice name; turning it off keeps them for later."""
    from workspaces.speech_output import SUGGESTED_MODELS as VOICE_MODELS, voice_checked
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    row = _locked_row(actor)
    named, base_url, model = _endpoint_checked(actor, enabled, key, base_url, model, 'the provider voice', VOICE_MODELS)
    voice = voice.strip() if isinstance(voice, str) else ''
    if voice:
        try:
            voice_checked(voice)
        except ProviderDenied:
            raise ValidationError('Enter the voice name in letters and digits, at most 64 characters.') from None
    elif enabled:
        raise ValidationError('Enter the voice, such as alloy.')
    row.provider_voice, row.voice_key, row.voice_base_url = enabled, named, base_url
    row.voice_model, row.voice_name, row.updated_by = model, voice, actor
    row.save()


def set_wake_word(actor, enabled):
    """ADR 0312: save whether members of this company may opt into local wake-word standby."""
    if type(enabled) is not bool:
        raise ValidationError('Choose on or off.')
    row = _locked_row(actor)
    if row.pk is not None and row.wake_word == enabled:
        return False
    row.wake_word, row.updated_by = enabled, actor
    row.save()
    return True


@never_cache
@login_required
@require_POST
def company_voice_settings(request):
    """A company administrator with the Models capability changes the voice settings (ADR 0305, ADR 0312)."""
    from .views import _people_editor, _people_locked_actor
    actor = _people_editor(request, C.MODELS)
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    dictation = {'dictation', 'key', 'base_url', 'model'}
    provider_voice = {'provider_voice', 'voice_key', 'voice_base_url', 'voice_model', 'voice_name'}
    engine_in_body = 'dictation_engine' in body if isinstance(body, dict) else False
    local_dictation = (
        isinstance(body, dict)
        and 'dictation' in body
        and body.get('dictation_engine') == DICTATION_ENGINES.LOCAL
    )
    if (not isinstance(body, dict) or not body
            or not body.keys() <= {'browser_voices', 'wake_word', 'dictation_engine', *dictation, *provider_voice}
            or (engine_in_body and 'dictation' not in body)
            or (local_dictation and bool(body.keys() & {'key', 'base_url', 'model'}))
            or (not local_dictation and (body.keys() & dictation) and not dictation <= body.keys())
            or (body.keys() & provider_voice and not provider_voice <= body.keys())):
        return JsonResponse({'error': 'The request was not understood.'}, status=400)
    try:
        with transaction.atomic():
            actor = _people_locked_actor(actor, C.MODELS)
            if 'browser_voices' in body:
                set_browser_voices(actor, body['browser_voices'])
            if 'dictation' in body:
                if local_dictation:
                    set_dictation(actor, body['dictation'], None, '', '', engine=DICTATION_ENGINES.LOCAL)
                else:
                    set_dictation(actor, body['dictation'], body['key'], body['base_url'], body['model'],
                                  engine=body.get('dictation_engine'))
            if 'provider_voice' in body:
                set_provider_voice(actor, body['provider_voice'], body['voice_key'], body['voice_base_url'],
                                   body['voice_model'], body['voice_name'])
            if 'wake_word' in body:
                set_wake_word(actor, body['wake_word'])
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


def _further_headers(member, endpoint):
    # An extension can name further headers for a request of this member; the open edition names none.
    from workspaces.provider_headers import member_headers
    headers = member_headers(member.organization_id, member.pk, endpoint)
    return {'headers': headers} if headers else {}


def _registry(request):
    from workspaces.service_rpc import RPC_SPEECH_OUTPUT_RESPONSE_LIMIT, rpc
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ProviderDenied('The model registry is not configured.')
    peer_uid = settings.MODEL_SELECTION_REGISTRY_UID
    if peer_uid is None:
        peer_uid = os.getuid()
    if request['action'] == 'speak':
        # ADR 0305 slice 2: the answer holds the MP3 audio of one part as base64.
        from workspaces.speech_output import answer_checked as spoken
        return spoken(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request, expected_uid=peer_uid, wait=SPEAK_WAIT,
                          response_limit=RPC_SPEECH_OUTPUT_RESPONSE_LIMIT, response_profile='speech-output'))
    if request['action'] == 'transcribe_session':
        from workspaces.speech_stream import session_answer_checked
        return session_answer_checked(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request, expected_uid=peer_uid,
                                          wait=TRANSCRIBE_WAIT, response_limit=64 * 1024))
    from workspaces.speech_transcription import answer_checked
    return answer_checked(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request, expected_uid=peer_uid,
                              wait=TRANSCRIBE_WAIT, response_limit=256 * 1024))


def _refused(text, status):
    return JsonResponse({'error': text}, status=status)


_FINISHED_STREAMS_LOCK = threading.Lock()
_FINISHED_STREAMS = {}
_FINISHED_STREAMS_CAP = 4096


def _mark_stream_finished(req_id, ttl):
    """Best-effort per-worker replay guard so a duplicate finish call cannot double-release allowance."""
    now = time.monotonic()
    with _FINISHED_STREAMS_LOCK:
        if len(_FINISHED_STREAMS) >= _FINISHED_STREAMS_CAP:
            expired = [k for k, exp in _FINISHED_STREAMS.items() if exp <= now]
            for k in expired:
                _FINISHED_STREAMS.pop(k, None)
            if len(_FINISHED_STREAMS) >= _FINISHED_STREAMS_CAP:
                for k in list(_FINISHED_STREAMS)[:_FINISHED_STREAMS_CAP // 2]:
                    _FINISHED_STREAMS.pop(k, None)
        if _FINISHED_STREAMS.get(req_id, 0) > now:
            return False
        _FINISHED_STREAMS[req_id] = now + ttl
        return True


def _release_stream_start(allowance, organization_id, req_id, reserved_seconds):
    """Release a streaming dictation reservation when session startup fails before returning a token."""
    if allowance is None:
        return
    if _has_stream_allowance(allowance):
        released = allowance.release_stream(organization_id, req_id, reserved_seconds)
        if released != 'consumed':
            logger.warning('Streaming dictation session rollback did not consume reservation %s (%s).',
                           req_id, released)
    else:
        allowance.release(organization_id, reserved_seconds)


def _unmark_stream_finished(req_id):
    """Remove ``req_id`` from the per-worker replay guard if legacy release fails before completing."""
    with _FINISHED_STREAMS_LOCK:
        _FINISHED_STREAMS.pop(req_id, None)


def _has_stream_allowance(allowance) -> bool:
    """True only when an edition implements both halves of the atomic streaming reservation contract."""
    return (allowance is not None
            and callable(getattr(allowance, 'reserve_stream', None))
            and callable(getattr(allowance, 'release_stream', None)))


def _reserve_speech(action, org_id, seconds, fields, *, unavailable_text, allowance_text,
                    request_id=None, ttl_seconds=None):
    """Fail-closed audit and daily-allowance reservation shared by batch dictation, TTS, and streaming dictation.

    Returns ``(composer, allowance, None)`` when admitted, or ``(None, None, JsonResponse)`` when refused."""
    from workspaces.edition import EditionRefused
    from . import audit_sink
    composer = audit_sink.records()
    try:
        allowance = _allowance()
    except EditionRefused:
        logger.warning('%s refused: malformed speech_records part.', action)
        return None, None, _refused(unavailable_text, 503)
    try:
        audit_sink.emit(audit_sink.composed(action, {**fields, 'outcome': 'reserved'}, composer), required=True)
    except audit_sink.AuditUnavailable:
        return None, None, _refused(unavailable_text, 503)
    if allowance is not None:
        admitted = (allowance.reserve_stream(org_id, seconds, request_id, ttl_seconds)
                    if request_id and _has_stream_allowance(allowance) else allowance.reserve(org_id, seconds))
        if admitted is not True:
            audit_sink.emit(audit_sink.composed(action, {**fields, 'outcome': 'refused', 'failure': 'allowance'},
                                                composer))
            return None, None, _refused(allowance_text, 429)
    return composer, allowance, None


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
    row = _row(member.organization_id)
    endpoint = dictation_endpoint(member.organization_id, row)
    if endpoint is None:
        if local_dictation_enabled(row):
            return _refused('Dictation now runs on your device. Reload Dezk and try again.', 404)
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
    fields = {'tenant': str(member.organization_id), 'member': str(member.pk), 'endpoint': endpoint['base_url'],
              'model': endpoint['model'], 'key_version': endpoint['key']['key_version'],
              'clip_seconds': math.ceil(seconds), 'clip_bytes': size, 'request': base64.b32encode(os.urandom(10)).decode(),
              # Every record of a clip names the same fields, so an edition composer reads one shape; unused ones are None.
              'failure': None, 'text_chars': None}
    composer, allowance, refused = _reserve_speech(
        SPEECH_ACTION, member.organization_id, math.ceil(seconds), fields,
        unavailable_text='Dictation is not available right now. Try again, or type your message.',
        allowance_text="Your company has used today's dictation allowance. Type your message instead.")
    if refused is not None:
        return refused
    try:
        answer = _registry({'action': 'transcribe', 'tenant': str(member.organization_id), 'endpoint': endpoint,
                            'clip': base64.b64encode(clip).decode(), 'container': container, 'language': language,
                            **_further_headers(member, endpoint)})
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


@never_cache
@require_POST
def speech_speak(request):
    """ADR 0305 slice 2: one part of the speech text of a reply in the member's own conversation, answered as MP3
    audio of the company's provider voice.

    Only the chat edge reaches this route: the edge authorizes the member and the conversation as a chat read does,
    reads the reply, makes its speech text and parts, and sends one part here with the member's session. A
    conversation of another member or company is not found at the edge. Here the order is the order of a clip: the
    member and the company setting, the part's shape, the audit reservation, the edition's allowance of estimated
    spoken seconds, the registry call with its deadline, and the exact outcome. The outcome names the conversation,
    the message, the part, the endpoint, the model, the voice, the text size, the estimated seconds, the audio size
    and the failure class, never the text or the audio."""
    from django.http import Http404, HttpResponse
    from workspaces.conversations import identifier
    from workspaces.speech_output import PART_CHARS, WAKE_GREETING_TEXT, preview_text, spoken_seconds, voice_choices_for
    from . import audit_sink
    from .views import selected
    if request.headers.get(EDGE_SPEECH_HEADER) != '1':
        raise Http404
    member = selected(request) if request.user.is_authenticated else None
    if member is None:
        return _refused('Sign in again to listen.', 401)
    endpoint = voice_endpoint(member.organization_id)
    if endpoint is None:
        return _refused('The company voice is off for your company.', 404)
    try:
        body = json.loads(request.read(16 * 1024 + 1) or b'{}')
    except ValueError:
        body = None
    allowed_voices = voice_choices_for(endpoint['provider'], endpoint['model'], endpoint['voice'],
                                       base_url=endpoint['base_url'])
    chosen_voice = endpoint['voice']
    try:
        if not isinstance(body, dict):
            raise ProviderDenied('Invalid speech part.')
        if 'preview' in body:
            if not set(body) <= {'preview', 'voice'} or body['preview'] is not True:
                raise ProviderDenied('Invalid speech preview.')
            if 'voice' in body and body['voice'] not in (None, ''):
                if type(body['voice']) is not str or body['voice'] not in allowed_voices:
                    raise ProviderDenied('Invalid speech voice.')
                chosen_voice = body['voice']
            text = preview_text(chosen_voice)
            conversation_id, message_id, part_index = None, None, None
        elif 'greeting' in body:
            if not set(body) <= {'greeting', 'voice'} or body['greeting'] is not True:
                raise ProviderDenied('Invalid speech greeting.')
            if 'voice' in body and body['voice'] not in (None, ''):
                if type(body['voice']) is not str or body['voice'] not in allowed_voices:
                    raise ProviderDenied('Invalid speech voice.')
                chosen_voice = body['voice']
            text = WAKE_GREETING_TEXT
            conversation_id, message_id, part_index = None, None, None
        else:
            required_keys = {'conversation', 'message', 'part', 'text'}
            if not required_keys <= set(body) or not set(body) <= (required_keys | {'voice'}):
                raise ProviderDenied('Invalid speech part.')
            identifier(body['conversation'])
            identifier(body['message'])
            if (type(body['part']) is not int or body['part'] < 0 or type(body['text']) is not str
                    or not 1 <= len(body['text']) <= PART_CHARS or not body['text'].strip()):
                raise ProviderDenied('Invalid speech part.')
            if 'voice' in body and body['voice'] not in (None, ''):
                if type(body['voice']) is not str or body['voice'] not in allowed_voices:
                    raise ProviderDenied('Invalid speech voice.')
                chosen_voice = body['voice']
            text = body['text']
            conversation_id, message_id, part_index = body['conversation'], body['message'], body['part']
    except ProviderDenied:
        return _refused('The reply could not be read aloud.', 400)
    seconds = spoken_seconds(text)
    fields = {'tenant': str(member.organization_id), 'member': str(member.pk), 'endpoint': endpoint['base_url'],
              'model': endpoint['model'], 'voice': chosen_voice, 'key_version': endpoint['key']['key_version'],
              'conversation': conversation_id, 'message': message_id, 'part': part_index,
              'text_chars': len(text), 'spoken_seconds': seconds,
              'request': base64.b32encode(os.urandom(10)).decode(),
              # Every record of a part names the same fields; unused ones are None.
              'failure': None, 'audio_bytes': None}
    composer, allowance, refused = _reserve_speech(
        SPEAK_ACTION, member.organization_id, seconds, fields,
        unavailable_text='The company voice is not available right now. Try again.',
        allowance_text="Your company has used today's speech allowance. Read the reply instead.")
    if refused is not None:
        return refused
    request_fields = {key: value for key, value in endpoint.items() if key != 'voice'}
    try:
        answer = _registry({'action': 'speak', 'tenant': str(member.organization_id), 'endpoint': request_fields,
                            'text': text, 'voice': chosen_voice, **_further_headers(member, endpoint)})
    except (ProviderDenied, OSError, ValueError) as exc:
        logger.warning('Speech output registry call failed: %s', type(exc).__name__)
        audit_sink.emit(audit_sink.composed(SPEAK_ACTION, {**fields, 'outcome': 'unknown'}, composer))
        return _refused(SPEAK_FAILURE_TEXT['unreachable'], PROVIDER_FAILED)
    finally:
        del text
    if answer['outcome'] != 'succeeded':
        if allowance is not None and answer['failure'] in NO_CALL:
            allowance.release(member.organization_id, seconds)
        audit_sink.emit(audit_sink.composed(SPEAK_ACTION, {**fields, 'outcome': 'failed', 'failure': answer['failure']},
                                            composer))
        return _refused(SPEAK_FAILURE_TEXT[answer['failure']], PROVIDER_FAILED)
    audio = answer['audio']
    audit_sink.emit(audit_sink.composed(SPEAK_ACTION, {**fields, 'outcome': 'succeeded', 'audio_bytes': len(audio)},
                                        composer))
    return HttpResponse(audio, content_type='audio/mpeg')


@never_cache
@require_POST
def speech_stream_session(request):
    """Edge-only route that reserves audit and allowance and mints one ephemeral OpenAI Realtime transcription
    session for `/chat/speech/stream`. Never exposed to browsers (scripts/desktop_edge.py blocks it)."""
    from django.core import signing
    from django.http import Http404
    from workspaces.speech_stream import MAX_STREAM_SECONDS, stream_dialect, supports_streaming
    from . import audit_sink
    from .views import selected
    if request.headers.get(EDGE_SPEECH_HEADER) != '1':
        raise Http404
    member = selected(request) if request.user.is_authenticated else None
    if member is None:
        return _refused('Sign in again to use dictation.', 401)
    endpoint = dictation_endpoint(member.organization_id)
    if endpoint is None or not supports_streaming(endpoint):
        return _refused('Streaming dictation is not available for this company.', 404)
    try:
        body = json.loads(request.read(4096) or b'{}')
    except ValueError:
        body = None
    if not isinstance(body, dict) or not set(body) <= {'language'}:
        return _refused('The streaming dictation request was not understood.', 400)
    language = body.get('language')
    if language is not None and (type(language) is not str or len(language) != 2 or not language.isalpha()
                                 or not language.islower()):
        language = None
    req_id = base64.b32encode(os.urandom(10)).decode()
    reserved_seconds = MAX_STREAM_SECONDS
    fields = {'tenant': str(member.organization_id), 'member': str(member.pk), 'endpoint': endpoint['base_url'],
              'model': endpoint['model'], 'key_version': endpoint['key']['key_version'],
              'clip_seconds': reserved_seconds, 'clip_bytes': 0, 'request': req_id,
              'failure': None, 'text_chars': None}
    composer, allowance, refused = _reserve_speech(
        SPEECH_ACTION, member.organization_id, reserved_seconds, fields,
        unavailable_text='Dictation is not available right now. Try again, or type your message.',
        allowance_text="Your company has used today's dictation allowance. Type your message instead.",
        request_id=req_id, ttl_seconds=MAX_STREAM_SECONDS + 180)
    if refused is not None:
        return refused
    try:
        answer = _registry({'action': 'transcribe_session', 'tenant': str(member.organization_id),
                            'endpoint': endpoint, 'language': language})
    except (ProviderDenied, OSError, ValueError) as exc:
        logger.warning('Streaming dictation registry call failed: %s', type(exc).__name__)
        try:
            _release_stream_start(allowance, member.organization_id, req_id, reserved_seconds)
        except Exception as release_exc:
            logger.warning('Streaming dictation session rollback failed for %s: %s',
                           req_id, type(release_exc).__name__)
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'unknown'}, composer))
        return _refused(FAILURE_TEXT['unreachable'], PROVIDER_FAILED)
    if answer['outcome'] != 'succeeded':
        _release_stream_start(allowance, member.organization_id, req_id, reserved_seconds)
        audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': 'failed', 'failure': answer['failure']},
                                            composer))
        return _refused(FAILURE_TEXT[answer['failure']], PROVIDER_FAILED)
    day_fn = getattr(allowance, 'reservation_day', None) if allowance is not None else None
    reserved_day = day_fn() if callable(day_fn) else None
    if not isinstance(reserved_day, date) or isinstance(reserved_day, datetime):
        reserved_day = datetime.now(timezone.utc).date()
    token = signing.dumps({'t': str(member.organization_id), 'm': str(member.pk), 'r': req_id,
                           's': reserved_seconds, 'd': reserved_day.isoformat(),
                           'e': endpoint['base_url'], 'mo': endpoint['model'],
                           'kv': endpoint['key']['key_version']}, salt='speech-stream')
    return JsonResponse({'client_secret': answer['client_secret'], 'expires_at': answer['expires_at'],
                         'dialect': stream_dialect(endpoint), 'model': endpoint['model'], 'token': token})


@never_cache
@require_POST
def speech_stream_finish(request):
    """Edge-only route that records the final audit outcome and releases unused allowance after a stream ends."""
    from django.core import signing
    from django.http import Http404
    from workspaces.edition import EditionRefused
    from workspaces.speech_stream import MAX_STREAM_SECONDS
    from workspaces.speech_transcription import FAILURES, MAX_TEXT_CHARS
    from . import audit_sink
    from .views import selected
    if request.headers.get(EDGE_SPEECH_HEADER) != '1':
        raise Http404
    member = selected(request) if request.user.is_authenticated else None
    if member is None:
        return _refused('Sign in again to use dictation.', 401)
    try:
        body = json.loads(request.read(8192) or b'{}')
    except ValueError:
        return _refused('Invalid stream finish payload.', 400)
    if (not isinstance(body, dict)
            or not set(body) <= {'token', 'seconds', 'audio_bytes', 'text_chars', 'outcome', 'failure'}
            or type(body.get('token')) is not str):
        return _refused('Invalid stream finish payload.', 400)
    try:
        claim = signing.loads(body['token'], salt='speech-stream', max_age=MAX_STREAM_SECONDS + 60)
    except signing.BadSignature:
        return _refused('Invalid stream finish token.', 400)
    if claim.get('t') != str(member.organization_id) or claim.get('m') != str(member.pk):
        return _refused('Invalid stream finish token.', 400)
    raw_seconds = body.get('seconds', 0)
    if type(raw_seconds) not in (int, float) or not math.isfinite(raw_seconds) or raw_seconds < 0:
        return _refused('Invalid stream finish payload.', 400)
    reserved = int(claim['s'])
    actual_seconds = min(reserved, max(0, math.ceil(raw_seconds)))
    audio_bytes = body.get('audio_bytes', 0)
    if type(audio_bytes) is not int or audio_bytes < 0:
        audio_bytes = 0
    text_chars = body.get('text_chars')
    if text_chars is not None and (type(text_chars) is not int or not 0 <= text_chars <= MAX_TEXT_CHARS):
        text_chars = None
    outcome = body.get('outcome')
    if outcome not in ('succeeded', 'failed', 'unknown'):
        outcome = 'unknown'
    failure_kind = body.get('failure')
    if failure_kind is not None and failure_kind not in FAILURES:
        failure_kind = 'provider-error'
    unused = max(0, reserved - actual_seconds)
    consumed_atomically = False
    try:
        allowance = _allowance()
    except EditionRefused:
        allowance = None
    if _has_stream_allowance(allowance):
        # Shared storage is the atomic replay guard: never populate the per-worker cache before it succeeds,
        # so a transient DB failure and rollback can be retried on the same worker.
        state = allowance.release_stream(member.organization_id, claim['r'], unused)
        if state == 'duplicate':
            return JsonResponse({'ok': True})
        if state == 'consumed':
            consumed_atomically = True
        else:
            logger.warning('Streaming dictation finish did not consume reservation %s (%s).',
                           claim['r'], state)
    if not consumed_atomically:
        if not _mark_stream_finished(claim['r'], MAX_STREAM_SECONDS + 120):
            return JsonResponse({'ok': True})
        if allowance is not None and not _has_stream_allowance(allowance) and unused > 0:
            raw_day = claim.get('d')
            reserved_day = None
            if type(raw_day) is str:
                try:
                    reserved_day = date.fromisoformat(raw_day)
                except ValueError:
                    reserved_day = None
            release_day = getattr(allowance, 'release_day', None)
            try:
                if callable(release_day) and reserved_day is not None:
                    release_day(member.organization_id, unused, reserved_day)
                else:
                    allowance.release(member.organization_id, unused)
            except BaseException:
                _unmark_stream_finished(claim['r'])
                raise
    composer = audit_sink.records()
    fields = {'tenant': claim['t'], 'member': claim['m'], 'endpoint': claim['e'], 'model': claim['mo'],
              'key_version': claim['kv'], 'clip_seconds': actual_seconds, 'clip_bytes': audio_bytes,
              'request': claim['r'], 'failure': failure_kind, 'text_chars': text_chars}
    audit_sink.emit(audit_sink.composed(SPEECH_ACTION, {**fields, 'outcome': outcome}, composer))
    return JsonResponse({'ok': True})
