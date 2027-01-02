"""One-step Dezk Managed AI connection across Models, Voice, and Web Search."""
import base64
import hashlib
import http.client
import json
import re
import secrets
import ssl
import time
import threading
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from workspaces.errors import ProviderDenied
from . import model_endpoints, model_provider_keys, model_selection, voice_settings, web_search
from .capability_contract import Capability as C
from .models import (
    Membership,
    ModelEndpoint,
    ModelKey,
    ModelProviderKey,
    ModelSelection,
    SpeechSetting,
    WebSearchKey,
    WebSearchSetting,
)
from .view_session import selected

MANAGED_KEY_NAME = 'Dezk Managed AI'
MANAGED_ENDPOINT_LABEL = 'dezk-managed-ai'
MANAGED_ENDPOINT_DISPLAY_NAME = 'Dezk Managed AI'
DEFAULT_ORIGIN = 'https://models.dezk.ai'
PORTAL_URL = 'https://console.dezk.ai/managed-ai/portal/'
DEFAULT_MODEL = 'anthropic/claude-sonnet-5.5'
DEFAULT_CONTEXT_TOKENS = 200_000
DEFAULT_MAX_OUTPUT_TOKENS = 8_192
DEFAULT_STT_MODEL = 'gpt-4o-mini-transcribe'
DEFAULT_TTS_MODEL = 'gpt-4o-mini-tts'
DEFAULT_VOICE = 'alloy'
_CATALOG_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE = {}
_CATALOG_CACHE_TTL_SECONDS = 60.0
_CATALOG_NEGATIVE_TTL_SECONDS = 30.0
_CATALOG_CACHE_MAX_ENTRIES = 128
_DEFAULT_MODEL_DISPLAY_NAMES = {
    'anthropic/claude-sonnet-5.5': 'Claude Sonnet 5.5',
    'anthropic/claude-opus-5.5': 'Claude Opus 5.5',
    'anthropic/claude-haiku-5.5': 'Claude Haiku 5.5',
    'anthropic/claude-sonnet-5.5-beta': 'Claude Sonnet 5.5 (Direct Beta)',
    'anthropic/claude-sonnet-5': 'Claude Sonnet 5',
    'anthropic/claude-opus-5': 'Claude Opus 5',
    'anthropic/claude-sonnet-4.6': 'Claude Sonnet 4.6',
    'anthropic/claude-opus-4.8': 'Claude Opus 4.8',
    'anthropic/claude-opus-4.7': 'Claude Opus 4.7',
    'anthropic/claude-opus-4.6': 'Claude Opus 4.6',
    'anthropic/claude-sonnet-4.5': 'Claude Sonnet 4.5',
    'anthropic/claude-opus-4.5': 'Claude Opus 4.5',
    'anthropic/claude-haiku-4.5': 'Claude Haiku 4.5',
    'anthropic/claude-fable-5.2': 'Claude Fable 5.2',
    'anthropic/claude-fable-5.1': 'Claude Fable 5.1',
    'anthropic/claude-fable-5': 'Claude Fable 5',
    'openai/gpt-6.3-astra': 'GPT-6.3 Astra (Bedrock)',
    'openai/gpt-6.2-astra': 'GPT-6.2 Astra (Bedrock)',
    'openai/gpt-6.2-sol': 'GPT-6.2 Sol (Bedrock)',
    'openai/gpt-6.1-sol': 'GPT-6.1 Sol (Bedrock)',
    'openai/gpt-6.1-terra': 'GPT-6.1 Terra (Bedrock)',
    'openai/gpt-6-astra': 'GPT-6 Astra (Bedrock)',
    'openai/gpt-6-luna': 'GPT-6 Luna (Bedrock)',
    'openai/gpt-6-sol': 'GPT-6 Sol (Bedrock)',
    'openai/gpt-5.6-luna': 'GPT-5.6 Luna (Bedrock)',
    'openai/gpt-5.6-sol': 'GPT-5.6 Sol (Bedrock)',
    'openai/gpt-5.6-terra': 'GPT-5.6 Terra (Bedrock)',
    'openai/gpt-5.5': 'GPT-5.5 (Bedrock)',
    'openai/gpt-5.4': 'GPT-5.4 (Bedrock)',
    'openai/gpt-oss-120b': 'GPT OSS 120B',
    'openai/gpt-oss-20b': 'GPT OSS 20B',
    'openai/gpt-6': 'GPT-6',
    'openai/gpt-5': 'GPT-5',
    'openai/gpt-4o-mini': 'GPT-4o mini',
    'amazon/nova-2-lite': 'Amazon Nova 2 Lite',
    'amazon/nova-pro': 'Amazon Nova Pro',
    'amazon/nova-lite': 'Amazon Nova Lite',
    'amazon/nova-micro': 'Amazon Nova Micro',
    'amazon/ergo-1.0': 'Amazon Ergo 1.0',
    'meta/llama-4-maverick': 'Llama 4 Maverick 17B',
    'meta/llama-4-scout': 'Llama 4 Scout 17B',
    'meta/llama-3.3-70b': 'Llama 3.3 70B Instruct',
    'meta/llama-3.1-70b': 'Llama 3.1 70B Instruct',
    'meta/llama-3.1-8b': 'Llama 3.1 8B Instruct',
    'deepseek/deepseek-r1': 'DeepSeek R1',
    'deepseek/deepseek-v3.2': 'DeepSeek V3.2',
    'mistral/mistral-large-3': 'Mistral Large 3',
    'mistral/pixtral-large': 'Pixtral Large 25.02',
    'mistral/devstral-2-123b': 'Devstral 2 123B',
    'mistral/magistral-small': 'Magistral Small 2509',
    'mistral/ministral-3-14b': 'Ministral 3 14B',
    'mistral/ministral-3-8b': 'Ministral 3 8B',
    'mistral/ministral-3-3b': 'Ministral 3 3B',
    'xai/grok-4.7': 'Grok 4.7',
    'xai/grok-4.6': 'Grok 4.6',
    'moonshotai/kimi-k3.1': 'Kimi K3.1',
    'moonshotai/kimi-k3': 'Kimi K3',
    'moonshotai/kimi-k2.5': 'Kimi K2.5',
    'moonshotai/kimi-k2-thinking': 'Kimi K2 Thinking',
    'zai/glm-5.4': 'GLM 5.4',
    'zai/glm-5.3': 'GLM 5.3',
    'zai/glm-5': 'GLM 5',
    'zai/glm-4.7': 'GLM 4.7',
    'zai/glm-4.7-flash': 'GLM 4.7 Flash',
    'qwen/qwen3-coder-next': 'Qwen3 Coder Next',
    'qwen/qwen3-coder-30b': 'Qwen3 Coder 30B',
    'qwen/qwen3-vl-235b': 'Qwen3 VL 235B',
    'qwen/qwen3-next-80b': 'Qwen3 Next 80B',
    'qwen/qwen3-32b': 'Qwen3 32B',
    'minimax/minimax-m2.5': 'MiniMax M2.5',
    'minimax/minimax-m2.1': 'MiniMax M2.1',
    'minimax/minimax-m2': 'MiniMax M2',
    'nvidia/nemotron-super-3-120b': 'Nemotron 3 Super 120B',
    'nvidia/nemotron-nano-3-30b': 'Nemotron Nano 3 30B',
    'nvidia/nemotron-nano-12b-v2': 'Nemotron Nano 12B v2',
    'nvidia/nemotron-nano-9b-v2': 'Nemotron Nano 9B v2',
    'google/gemma-3-27b': 'Gemma 3 27B',
    'google/gemma-3-12b': 'Gemma 3 12B',
    'google/gemma-3-4b': 'Gemma 3 4B',
    'writer/palmyra-x5': 'Writer Palmyra X5',
    'writer/palmyra-x4': 'Writer Palmyra X4',
    'google/gemini-2.5-pro': 'Gemini 2.5 Pro',
    'google/gemini-2.5-flash': 'Gemini 2.5 Flash',
}


def _default_model_display_name(model_id):
    """Return a clean display name for a Managed AI model ID."""
    clean = str(model_id or '').strip()
    if not clean:
        return 'Managed model'
    known = _DEFAULT_MODEL_DISPLAY_NAMES.get(clean)
    if known:
        return known
    slug = clean.rsplit('/', 1)[-1].strip() or clean
    words = []
    for part in re.split(r'[-_]+', slug):
        if not part:
            continue
        low = part.lower()
        if low in ('gpt', 'oss', 'vl', 'glm'):
            words.append(low.upper())
        elif re.fullmatch(r'\d+[a-z]', low):
            words.append(low.upper())
        else:
            words.append(part.capitalize())
    label = ' '.join(words) or slug
    return label[:64]


def _managed_suffixed_name(base, suffix=' (Managed)'):
    return f'{base[:64 - len(suffix)]}{suffix}'


def _available_managed_display_name(organization, model_id):
    base = _default_model_display_name(model_id)
    used = {
        record.name
        for record in model_endpoints.current_model_endpoints(organization)
        if record.label != MANAGED_ENDPOINT_LABEL
    }
    if base not in used:
        return base
    candidate = _managed_suffixed_name(base)
    if candidate not in used:
        return candidate
    for index in range(2, 100):
        numbered = _managed_suffixed_name(base, f' (Managed {index})')
        if numbered not in used:
            return numbered
    return MANAGED_ENDPOINT_DISPLAY_NAME


TOKEN_PREFIX = 'dezk_gw_'
MIN_KEY_BYTES, MAX_KEY_BYTES = 20, 512
HANDOFF_SESSION_KEY = '_managed_ai_connect_handoff'
HANDOFF_TTL_SECONDS = 600
EXCHANGE_TIMEOUT_SECONDS = 10
EXCHANGE_MAX_BYTES = 8192
MIN_CODE_BYTES, MAX_CODE_BYTES = 32, 128


def portal_url():
    """The console of this install's gateway, or '' when none is known: a gateway refuses the keys of another console."""
    configured = str(getattr(settings, 'DEZK_MANAGED_AI_PORTAL_URL', '') or '').strip()
    if configured:
        return configured
    try:
        return PORTAL_URL if managed_ai_origin() == DEFAULT_ORIGIN else ''
    except ValueError:
        return ''


def console_connects():
    """Whether the Dezk Managed AI form offers the one-click console connection."""
    return _portal_connect_urls() is not None


def _portal_connect_urls():
    """Return ``(authorize_url, exchange_url)`` for console handoff, or None when local/invalid."""
    raw = portal_url()
    try:
        parsed = urlsplit(raw)
        _ = parsed.port
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    hostname = (parsed.hostname or '').lower()
    netloc = parsed.netloc.lower()
    if not scheme or not netloc or not hostname or parsed.username or parsed.password:
        return None
    if scheme == 'https' or (scheme == 'http' and hostname in ('localhost', '127.0.0.1')):
        return (
            f'{scheme}://{netloc}/managed-ai/connect/',
            f'{scheme}://{netloc}/managed-ai/connect/exchange/',
        )
    return None


def managed_ai_origin(raw_url=None):
    """Return normalized ``https://host[:port]`` for Dezk Managed AI."""
    candidate = str(
        raw_url or getattr(settings, 'DEZK_MANAGED_AI_GATEWAY_URL', '') or DEFAULT_ORIGIN
    ).strip()
    try:
        parsed = urlsplit(candidate)
        _ = parsed.port
    except ValueError:
        raise ValueError('Dezk Managed AI URL must be a valid https URL.') from None
    if (parsed.scheme.lower() != 'https' or not parsed.netloc or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ('', '/', '/v1', '/v1/')):
        raise ValueError('Dezk Managed AI URL must be an https URL.')
    return f'https://{parsed.netloc.lower()}'


@sensitive_variables('secret')
def _gateway_key_id(secret):
    """Derive a non-secret display fingerprint for a gateway key without storing secret bytes."""
    digest = hashlib.sha256(secret.encode('ascii')).hexdigest()[:8]
    return f'{TOKEN_PREFIX}#{digest}'


def _administrator(member):
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or not member.has_capability(C.MODELS)):
        raise ValidationError('Dezk Managed AI settings require a Company administrator.')


@sensitive_variables('secret')
def _checked_gateway_key(secret):
    secret = secret.strip() if isinstance(secret, str) else ''
    if (not secret.startswith(TOKEN_PREFIX)
            or not MIN_KEY_BYTES <= len(secret) <= MAX_KEY_BYTES
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in secret)):
        raise ValidationError('Enter a Dezk Managed AI API key starting with dezk_gw_. Nothing was stored.')
    return secret


def _managed_key(organization):
    return ModelKey.objects.filter(
        organization=organization,
        provider=ModelProviderKey.Provider.OPENAI,
        name=MANAGED_KEY_NAME,
        deleted_at__isnull=True,
    ).first()


def _is_dezk_key_version(version):
    return version is not None and str(version.key_id or '').startswith(TOKEN_PREFIX)


def is_managed_named_key(named_key, *, versions=None):
    """Return whether *named_key* is a Dezk Managed AI gateway key."""
    if named_key is None or getattr(named_key, 'deleted_at', None) is not None:
        return False
    if named_key.provider != ModelProviderKey.Provider.OPENAI or named_key.name != MANAGED_KEY_NAME:
        return False
    if versions is None:
        latest = named_key.versions.order_by('-key_version').first()
    else:
        latest = versions[0] if versions else None
    return _is_dezk_key_version(latest)


def _is_non_dezk_named_key(named_key):
    if named_key is None:
        return False
    latest = named_key.versions.order_by('-key_version').first()
    return latest is not None and not _is_dezk_key_version(latest)


def _managed_endpoint(organization):
    return (
        ModelEndpoint.objects.filter(organization=organization, label=MANAGED_ENDPOINT_LABEL)
        .order_by('-revision')
        .first()
    )


def _live_catalog_models(org, member=None, *, ttl_seconds=_CATALOG_CACHE_TTL_SECONDS):
    """Best-effort 60s-cached live catalog from the configured Managed AI gateway."""
    try:
        origin = managed_ai_origin()
    except ValueError:
        return []
    raw_key = _managed_key(org)
    named_key = None if _is_non_dezk_named_key(raw_key) else raw_key
    active_version = model_provider_keys.current_version(named_key) if named_key is not None else None
    if not _is_dezk_key_version(active_version):
        return []
    cache_key = (str(org.pk), origin, int(active_version.key_version))
    now = time.monotonic()
    if ttl_seconds > 0:
        with _CATALOG_CACHE_LOCK:
            cached = _CATALOG_CACHE.get(cache_key)
            if cached is not None:
                if cached[0] > now:
                    return list(cached[1])
                _CATALOG_CACHE.pop(cache_key, None)
    if (member is None or not member.has_capability(C.MODELS)
            or not getattr(settings, 'MODEL_SELECTION_REGISTRY_SOCKET', '')):
        return []
    def _cache_put(entries_tuple, ttl):
        if ttl <= 0:
            return
        put_now = time.monotonic()
        org_str = str(org.pk)
        with _CATALOG_CACHE_LOCK:
            for stale in [k for k, (exp, _) in _CATALOG_CACHE.items()
                          if exp <= put_now or (k[0] == org_str and k[1] == origin)]:
                _CATALOG_CACHE.pop(stale, None)
            _CATALOG_CACHE[cache_key] = (put_now + ttl, entries_tuple)
            while len(_CATALOG_CACHE) > _CATALOG_CACHE_MAX_ENTRIES:
                oldest = min(_CATALOG_CACHE, key=lambda k: _CATALOG_CACHE[k][0])
                _CATALOG_CACHE.pop(oldest, None)

    try:
        result = model_endpoints.discover_provider_models(
            member,
            kind=ModelEndpoint.Kind.OPENAI,
            base_url=origin,
            model_key_id=str(named_key.pk),
        )
    except Exception:
        _cache_put((), min(ttl_seconds, _CATALOG_NEGATIVE_TTL_SECONDS))
        return []
    if result.get('outcome') != 'ok':
        _cache_put((), min(ttl_seconds, _CATALOG_NEGATIVE_TTL_SECONDS))
        return []
    raw_models = result.get('models') or []
    entries = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        mid = str(item.get('id') or '').strip()
        if not mid:
            continue
        entry = {
            'id': mid,
            'label': str(item.get('label') or '').strip() or _default_model_display_name(mid),
            'context_tokens': item.get('context_tokens'),
            'max_output_tokens': item.get('max_output_tokens'),
            'lifecycle': str(item.get('lifecycle') or 'active'),
            'retires_on': str(item.get('retires_on') or ''),
            'replacement': str(item.get('replacement') or ''),
        }
        entries.append(entry)
    label_by_id = {entry['id']: entry['label'] for entry in entries}
    for entry in entries:
        rep = entry['replacement']
        entry['replacement_label'] = label_by_id.get(rep, _default_model_display_name(rep)) if rep else ''
    _cache_put(tuple(entries), ttl_seconds if entries else min(ttl_seconds, _CATALOG_NEGATIVE_TTL_SECONDS))
    return entries


def cached_lifecycles(organization):
    """Return cached Managed AI lifecycle metadata by model id without triggering network calls."""
    try:
        origin = managed_ai_origin()
    except ValueError:
        return {}
    org_str = str(getattr(organization, 'pk', organization))
    now = time.monotonic()
    with _CATALOG_CACHE_LOCK:
        for (k_org, k_origin, _ver), (exp, entries) in _CATALOG_CACHE.items():
            if k_org == org_str and k_origin == origin and exp > now:
                return {
                    entry['id']: {
                        'lifecycle': entry['lifecycle'],
                        'retires_on': entry['retires_on'],
                        'replacement': entry['replacement'],
                        'replacement_label': entry['replacement_label'],
                    }
                    for entry in entries
                    if entry['lifecycle'] != 'active' or entry['retires_on'] or entry['replacement']
                }
    return {}


def is_managed_endpoint(record):
    """Whether *record* points at the configured Dezk Managed AI gateway origin."""
    if record.kind != ModelEndpoint.Kind.OPENAI:
        return False
    try:
        origin = managed_ai_origin()
        record_origin = managed_ai_origin(record.base_url)
    except ValueError:
        return False
    return record_origin == origin


def snapshot(member):
    """Snapshot of the Dezk Managed AI setup card for Admin > Models."""
    org = member.organization
    try:
        origin = managed_ai_origin()
    except ValueError:
        return None
    raw_key = _managed_key(org)
    named_key = None if _is_non_dezk_named_key(raw_key) else raw_key
    active_version = model_provider_keys.current_version(named_key) if named_key is not None else None
    if not _is_dezk_key_version(active_version):
        active_version = None
    ep = _managed_endpoint(org)
    models_on = bool(ep is not None and not ep.removed and ep.enabled)

    speech = SpeechSetting.objects.filter(organization=org).first()
    dictation_managed = bool(speech is not None and speech.dictation and named_key is not None and speech.key_id == named_key.pk)
    voice_managed = bool(speech is not None and speech.provider_voice and named_key is not None and speech.voice_key_id == named_key.pk)
    if dictation_managed and voice_managed:
        voice_mode = 'managed'
    elif dictation_managed or voice_managed:
        voice_mode = 'partial'
    elif speech is not None and (speech.dictation or speech.provider_voice):
        voice_mode = 'byok'
    else:
        voice_mode = 'off'

    search_available = bool(web_search.available() and member.has_capability(C.CATALOG))
    ws_row = web_search.entry(org.pk) if search_available else None
    ws_has_key = bool(
        search_available
        and WebSearchKey.objects.filter(
            organization=org,
            provider=WebSearchSetting.Provider.DEZK,
            state=WebSearchKey.State.ACTIVE,
        ).exists()
    )
    if ws_row is not None and ws_row.enabled:
        ws_mode = 'managed' if ws_row.provider == WebSearchSetting.Provider.DEZK else 'byok'
        ws_provider_label = web_search.PROVIDER_LABELS.get(ws_row.provider, ws_row.provider)
    else:
        ws_mode = 'off'
        ws_provider_label = web_search.PROVIDER_LABELS.get(ws_row.provider, '') if ws_row is not None else ''

    return {
        'action': reverse('managed-ai-connect'),
        'connect_start_action': reverse('managed-ai-connect-start') if _portal_connect_urls() else '',
        'origin': origin,
        'portal_url': portal_url(),
        'portal_label': 'Get a key at console.dezk.ai',
        'portal_tab': '',
        'portal_tab_label': '',
        'has_key': active_version is not None,
        'catalog': _live_catalog_models(org, member=member) if active_version is not None else [],
        'models': {
            'enabled': models_on,
            'exists': ep is not None and not ep.removed,
            'model': ep.model if ep is not None and not ep.removed else DEFAULT_MODEL,
        },
        'voice': {
            'mode': voice_mode,
            'dictation': bool(speech and speech.dictation),
            'read_aloud': bool(speech and speech.provider_voice),
            'dictation_managed': dictation_managed,
            'read_aloud_managed': voice_managed,
        },
        'web_search': {
            'available': search_available,
            'mode': ws_mode,
            'has_key': ws_has_key,
            'provider_label': ws_provider_label,
        },
    }


@sensitive_variables('api_key', 'secret')
def connect(
    member,
    *,
    api_key='',
    enable_models=True,
    model_id='',
    enable_voice=None,
    enable_dictation=None,
    enable_read_aloud=None,
    enable_search=False,
):
    """Connect or update Dezk Managed AI across Models, Voice, and Web Search."""
    secret = ''
    try:
        _administrator(member)
        org = member.organization
        try:
            origin = managed_ai_origin()
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        if enable_dictation is None and enable_read_aloud is None:
            want_dictation = want_read_aloud = bool(enable_voice)
        else:
            want_dictation = bool(enable_dictation)
            want_read_aloud = bool(enable_read_aloud)
        raw = api_key.strip() if isinstance(api_key, str) else ''
        if raw:
            secret = _checked_gateway_key(raw)
        named_key = _managed_key(org)
        if _is_non_dezk_named_key(named_key):
            raise ValidationError(
                'Rename the existing "Dezk Managed AI" key in Model keys before connecting Dezk Managed AI.'
            )
        active_version = model_provider_keys.current_version(named_key) if named_key is not None else None
        if not _is_dezk_key_version(active_version):
            active_version = None
        if not secret and active_version is None and (
            enable_models or want_dictation or want_read_aloud or enable_search
        ):
            raise ValidationError('Paste your Dezk Managed AI API key to connect.')
        ep = _managed_endpoint(org)
        chosen_model = (model_id or '').strip() or (ep.model if ep is not None and not ep.removed else DEFAULT_MODEL)
        if secret:
            if not settings.MODEL_PROVIDER_KEYS_ENABLED:
                raise ValidationError('Saving model keys is unavailable on this install.')
            key_record = model_provider_keys.register_key(
                member,
                secret,
                provider_workspace=MANAGED_KEY_NAME,
                key_id=_gateway_key_id(secret),
                provider=ModelProviderKey.Provider.OPENAI,
                named_key=named_key.pk if named_key is not None else None,
                name=MANAGED_KEY_NAME if named_key is None else None,
                # The saved address can be one that the gateway left; the new key belongs to the current one.
                moved={ep.pk: {'kind': ModelEndpoint.Kind.OPENAI.value, 'base_url': origin,
                               'model': chosen_model if enable_models else ep.model}} if ep is not None else None,
            )
            named_key = key_record.named_key
            active_version = key_record
            ep = _managed_endpoint(org)  # The rotation saved a new revision with the new key.

        models_changed = False
        if enable_models:
            if ep is None or ep.removed:
                ep = model_endpoints.register_model_endpoint(
                    member,
                    label=MANAGED_ENDPOINT_LABEL,
                    kind=ModelEndpoint.Kind.OPENAI,
                    base_url=origin,
                    model=chosen_model,
                    context_tokens=DEFAULT_CONTEXT_TOKENS,
                    max_output_tokens=DEFAULT_MAX_OUTPUT_TOKENS,
                    use_key=True,
                    enabled=True,
                    display_name=_available_managed_display_name(org, chosen_model),
                    model_key=str(named_key.pk),
                )
                models_changed = True
            else:
                existing_name = (ep.display_name or '').strip()
                prev_default = _default_model_display_name(ep.model)
                auto_names = {
                    '',
                    MANAGED_ENDPOINT_DISPLAY_NAME,
                    prev_default,
                    _managed_suffixed_name(prev_default),
                }
                target_name = _available_managed_display_name(org, chosen_model)
                needs_name_upgrade = (
                    existing_name in ('', MANAGED_ENDPOINT_DISPLAY_NAME)
                    and target_name != existing_name
                )
                if (not ep.enabled or ep.kind != ModelEndpoint.Kind.OPENAI or ep.base_url != origin
                        or ep.model != chosen_model or ep.key_id != active_version.pk or needs_name_upgrade):
                    context_tokens = ep.context_tokens or DEFAULT_CONTEXT_TOKENS
                    max_output = min(ep.max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS, context_tokens - 1)
                    revised_name = target_name if existing_name in auto_names else ep.display_name
                    ep = model_endpoints.revise_model_endpoint(
                        member,
                        ep,
                        kind=ModelEndpoint.Kind.OPENAI,
                        base_url=origin,
                        model=chosen_model,
                        context_tokens=context_tokens,
                        max_output_tokens=max_output,
                        use_key=True,
                        enabled=True,
                        display_name=revised_name,
                        model_key=str(named_key.pk),
                    )
                    models_changed = True
            if model_selection.current_model_selection(org) is None and ep.enabled:
                ok, _reason = model_endpoints.selectable(ep)
                if ok:
                    model_selection.select_model(
                        member, transport=ModelSelection.Transport.ENDPOINT, endpoint=str(ep.pk),
                    )
        elif ep is not None and not ep.removed and ep.enabled:
            model_endpoints.set_enabled(member, ep, False)
            models_changed = True

        with transaction.atomic():
            speech = SpeechSetting.objects.select_for_update().filter(organization=org).first()
            dictation_managed = bool(
                speech is not None and named_key is not None and speech.dictation
                and speech.dictation_engine == SpeechSetting.DictationEngine.PROVIDER
                and speech.key_id == named_key.pk
            )
            voice_managed = bool(
                speech is not None and named_key is not None
                and speech.provider_voice and speech.voice_key_id == named_key.pk
            )
            if want_dictation:
                stt_model = (
                    speech.model if speech is not None and speech.key_id == named_key.pk and speech.model
                    else DEFAULT_STT_MODEL
                )
                voice_settings.set_dictation(member, True, str(named_key.pk), origin, stt_model)
            elif speech is not None and dictation_managed:
                voice_settings.set_dictation(member, False, speech.key_id, speech.base_url, speech.model)

            if want_read_aloud:
                tts_model = (
                    speech.voice_model
                    if speech is not None and speech.voice_key_id == named_key.pk and speech.voice_model
                    else DEFAULT_TTS_MODEL
                )
                voice_name = (
                    speech.voice_name
                    if speech is not None and speech.voice_key_id == named_key.pk and speech.voice_name
                    else DEFAULT_VOICE
                )
                voice_settings.set_provider_voice(
                    member, True, str(named_key.pk), origin, tts_model, voice_name,
                )
            elif speech is not None and voice_managed:
                voice_settings.set_provider_voice(
                    member, False, speech.voice_key_id, speech.voice_base_url,
                    speech.voice_model, speech.voice_name,
                )

        warnings = []
        search_connected = False
        if web_search.available() and member.has_capability(C.CATALOG):
            ws_row = web_search.entry(org.pk)
            audience = ws_row.audience if ws_row is not None else WebSearchSetting.EVERYONE
            daily_cap = ws_row.daily_cap if ws_row is not None else WebSearchSetting.DAILY_CAP_DEFAULT
            if enable_search:
                try:
                    if secret:
                        web_search.register_key(
                            member,
                            secret,
                            provider=WebSearchSetting.Provider.DEZK,
                            enabled=True,
                            audience=audience,
                            daily_cap=daily_cap,
                        )
                        search_connected = True
                    elif web_search.current_key(org.pk, WebSearchSetting.Provider.DEZK) is not None:
                        if ws_row is None or not ws_row.enabled or ws_row.provider != WebSearchSetting.Provider.DEZK:
                            web_search.save_settings(
                                member,
                                enabled=True,
                                audience=audience,
                                daily_cap=daily_cap,
                                provider=WebSearchSetting.Provider.DEZK,
                            )
                        search_connected = True
                    else:
                        warnings.append(
                            'Paste your Dezk Managed AI API key above to connect Web search '
                            '(search keys are stored separately).'
                        )
                except ValidationError as exc:
                    warnings.append(f'Web search was not updated: {"; ".join(exc.messages)}')
                except (ProviderDenied, OSError):
                    warnings.append('Web search could not validate the key right now.')
            elif ws_row is not None and ws_row.enabled and ws_row.provider == WebSearchSetting.Provider.DEZK:
                try:
                    web_search.save_settings(
                        member,
                        enabled=False,
                        audience=ws_row.audience,
                        daily_cap=ws_row.daily_cap,
                        provider=WebSearchSetting.Provider.DEZK,
                    )
                except ValidationError as exc:
                    warnings.append(f'Web search was not updated: {"; ".join(exc.messages)}')
                except (ProviderDenied, OSError):
                    warnings.append('Web search could not be updated right now.')

        enabled_parts = []
        if enable_models:
            enabled_parts.append('Models')
        if want_dictation and want_read_aloud:
            enabled_parts.append('Voice')
        elif want_dictation:
            enabled_parts.append('Voice dictation')
        elif want_read_aloud:
            enabled_parts.append('Voice read-aloud')
        if enable_search and search_connected:
            enabled_parts.append('Web search')
        if enabled_parts:
            notice = f'Saved Dezk Managed AI settings ({", ".join(enabled_parts)}).'
        else:
            notice = 'Updated Dezk Managed AI settings.'
        if warnings:
            notice = f'{notice} {" ".join(warnings)}'
        return {'ok': True, 'notice': notice, 'warnings': warnings, 'models_changed': models_changed}
    finally:
        del api_key, secret


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _posted_service_choices(post):
    split_voice = (
        post.get('voice_controls') == 'split'
        or 'enable_dictation' in post
        or 'enable_read_aloud' in post
    )
    if split_voice:
        enable_dictation = post.get('enable_dictation') == 'on'
        enable_read_aloud = post.get('enable_read_aloud') == 'on'
    else:
        enable_voice = post.get('enable_voice') == 'on'
        enable_dictation = enable_voice
        enable_read_aloud = enable_voice
    return {
        'enable_models': post.get('enable_models') == 'on',
        'model_id': str(post.get('model', '') or '').strip(),
        'enable_dictation': enable_dictation,
        'enable_read_aloud': enable_read_aloud,
        'enable_search': post.get('enable_search') == 'on',
    }


def _callback_redirect_uri(request, callback_path):
    raw_public = str(getattr(settings, 'PUBLIC_ORIGIN', '') or '').strip()
    if raw_public:
        try:
            parsed = urlsplit(raw_public)
            _ = parsed.port
        except ValueError:
            parsed = None
        if parsed is not None:
            scheme = parsed.scheme.lower()
            hostname = (parsed.hostname or '').lower()
            netloc = parsed.netloc.lower()
            if (netloc and hostname and not parsed.username and not parsed.password
                    and parsed.path in ('', '/') and not parsed.query and not parsed.fragment
                    and (scheme == 'https' or (scheme == 'http' and hostname in ('localhost', '127.0.0.1')))):
                return f'{scheme}://{netloc}{callback_path}'
    return request.build_absolute_uri(callback_path)


def _connect_profile():
    configured = str(getattr(settings, 'DEZK_MANAGED_AI_CONNECT_PROFILE', '') or '').strip()
    return configured or 'community'


def _redirect_home_no_referrer():
    response = redirect('home')
    response['Referrer-Policy'] = 'no-referrer'
    response['Cache-Control'] = 'no-store'
    return response


@sensitive_variables('code_verifier', 'raw_token', 'payload')
def _exchange_connect_code(exchange_url, *, code, code_verifier, redirect_uri):
    raw_token = ''
    payload = json.dumps({
        'code': code,
        'code_verifier': code_verifier,
        'redirect_uri': redirect_uri,
    }).encode('utf-8')
    try:
        opener = urllib.request.build_opener(
            _NoRedirect,
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        )
        req = urllib.request.Request(
            exchange_url,
            data=payload,
            method='POST',
            headers={
                'Accept': 'application/json',
                'Content-Type': 'application/json',
                'User-Agent': 'dezk-install/1',
            },
        )
        try:
            with opener.open(req, timeout=EXCHANGE_TIMEOUT_SECONDS) as answer:
                if getattr(answer, 'status', 200) != 200:
                    raise ProviderDenied('Dezk Managed AI portal rejected the authorization code.')
                raw_bytes = answer.read(EXCHANGE_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            raise ProviderDenied(f'Dezk Managed AI portal returned HTTP {exc.code}.') from None
        except (urllib.error.URLError, http.client.HTTPException):
            raise ProviderDenied('Could not reach Dezk Managed AI portal.') from None
        if len(raw_bytes) > EXCHANGE_MAX_BYTES:
            raise ProviderDenied('Oversized response from Dezk Managed AI portal.')
        try:
            data = json.loads(raw_bytes.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProviderDenied('Malformed response from Dezk Managed AI portal.') from None
        if not isinstance(data, dict):
            raise ProviderDenied('Malformed response from Dezk Managed AI portal.')
        token_value = data.get('token')
        if not isinstance(token_value, str):
            raise ValidationError('Dezk Managed AI portal did not return a valid API key.')
        raw_token = _checked_gateway_key(token_value)
        return {
            'token': raw_token,
            'organization_name': str(data.get('organization_name') or '').strip(),
        }
    finally:
        del raw_token, payload


@never_cache
@require_POST
@login_required
@sensitive_post_parameters('api_key')
def company_managed_ai_connect(request):
    """Connect or update Dezk Managed AI from Admin > Models."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    api_key = request.POST.get('api_key', '')
    choices = _posted_service_choices(request.POST)
    ok = False
    try:
        result = connect(
            member,
            api_key=api_key,
            **choices,
        )
        notice = result['notice']
        ok = result['ok'] and not result['warnings']
    except ValidationError as exc:
        notice = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        notice = "Dezk Managed AI could not be connected right now. Try again in a minute."
    finally:
        del api_key
    request.session['settings_tab'] = 'models'
    request.session['models_task'] = 'manage'
    if 'application/json' in request.headers.get('Accept', ''):
        return JsonResponse({'ok': ok, 'notice': notice})
    request.session['settings_notice'] = notice
    return redirect('home')


@never_cache
@require_POST
@login_required
@sensitive_variables('code_verifier')
def company_managed_ai_connect_start(request):
    """Start 1-click PKCE handoff to the Dezk Managed AI console portal."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    urls = _portal_connect_urls()
    if urls is None:
        raise Http404
    authorize_url = urls[0]
    state = secrets.token_urlsafe(32)
    code_verifier = secrets.token_urlsafe(48)
    code_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode('ascii')).digest())
        .rstrip(b'=')
        .decode('ascii')
    )
    callback_path = reverse('managed-ai-connect-callback')
    redirect_uri = _callback_redirect_uri(request, callback_path)
    choices = _posted_service_choices(request.POST)
    request.session[HANDOFF_SESSION_KEY] = {
        'state': state,
        'code_verifier': code_verifier,
        'redirect_uri': redirect_uri,
        'org_id': str(member.organization_id),
        'user_id': str(request.user.pk),
        'created_at': time.time(),
        **choices,
    }
    install_name = str(getattr(settings, 'DEZK_INSTALL_NAME', '') or member.organization.name or '').strip()[:80]
    query = urlencode({
        'redirect_uri': redirect_uri,
        'state': state,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
        'profile': _connect_profile(),
        'install_name': install_name,
    })
    response = redirect(f'{authorize_url}?{query}')
    response['Referrer-Policy'] = 'no-referrer'
    response['Cache-Control'] = 'no-store'
    return response


@never_cache
@require_GET
@login_required
@sensitive_variables('raw_token')
def company_managed_ai_connect_callback(request):
    """Complete 1-click PKCE handoff from the Dezk Managed AI console portal."""
    member = selected(request)
    if member is None or not member.has_capability(C.MODELS):
        raise Http404
    handoff = request.session.pop(HANDOFF_SESSION_KEY, None)
    request.session['settings_tab'] = 'models'
    request.session['models_task'] = 'manage'

    valid_handoff = isinstance(handoff, dict)
    if valid_handoff:
        try:
            created_at = float(handoff.get('created_at') or 0)
        except (TypeError, ValueError):
            created_at = 0.0
        returned_state = str(request.GET.get('state') or '')
        expected_state = str(handoff.get('state') or '')
        valid_handoff = (
            created_at > 0
            and (time.time() - created_at) <= HANDOFF_TTL_SECONDS
            and handoff.get('org_id') == str(member.organization_id)
            and handoff.get('user_id') == str(request.user.pk)
            and bool(returned_state)
            and bool(expected_state)
            and secrets.compare_digest(returned_state, expected_state)
        )
    if not valid_handoff:
        request.session['settings_notice'] = (
            'Dezk Managed AI connection request expired or did not match. Start again from Models.'
        )
        return _redirect_home_no_referrer()

    if request.GET.get('error'):
        request.session['settings_notice'] = 'Dezk Managed AI connection was cancelled.'
        return _redirect_home_no_referrer()

    urls = _portal_connect_urls()
    code = str(request.GET.get('code') or '').strip()
    if (urls is None or not (MIN_CODE_BYTES <= len(code) <= MAX_CODE_BYTES)
            or any(ord(ch) < 33 or ord(ch) > 126 for ch in code)):
        request.session['settings_notice'] = (
            'Dezk Managed AI connection failed: missing or invalid authorization code.'
        )
        return _redirect_home_no_referrer()

    raw_token = ''
    try:
        exchanged = _exchange_connect_code(
            urls[1],
            code=code,
            code_verifier=str(handoff.get('code_verifier') or ''),
            redirect_uri=str(handoff.get('redirect_uri') or ''),
        )
        raw_token = str(exchanged.get('token') or '')
        result = connect(
            member,
            api_key=raw_token,
            enable_models=bool(handoff.get('enable_models', True)),
            model_id=str(handoff.get('model_id') or ''),
            enable_dictation=bool(handoff.get('enable_dictation', False)),
            enable_read_aloud=bool(handoff.get('enable_read_aloud', False)),
            enable_search=bool(handoff.get('enable_search', False)),
        )
        notice = result['notice']
        org_name = str(exchanged.get('organization_name') or '').strip()
        if org_name:
            notice = f'Connected Dezk Managed AI ({org_name}). {notice}'
    except ValidationError as exc:
        notice = '; '.join(exc.messages)
    except (ProviderDenied, OSError):
        notice = "Dezk Managed AI could not be connected right now. Try again in a minute."
    finally:
        del raw_token
    request.session['settings_notice'] = notice
    return _redirect_home_no_referrer()
