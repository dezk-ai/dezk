"""One-step Dezk Managed AI connection across Models, Voice, and Web Search."""
import base64
import hashlib
import http.client
import json
import secrets
import ssl
import time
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
from . import model_access, model_endpoints, model_provider_keys, model_selection, voice_settings, web_search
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
DEFAULT_STT_MODEL = 'whisper-1'
DEFAULT_TTS_MODEL = 'gpt-4o-mini-tts'
DEFAULT_VOICE = 'alloy'
TOKEN_PREFIX = 'dezk_gw_'
MIN_KEY_BYTES, MAX_KEY_BYTES = 20, 512
HANDOFF_SESSION_KEY = '_managed_ai_connect_handoff'
HANDOFF_TTL_SECONDS = 600
EXCHANGE_TIMEOUT_SECONDS = 10
EXCHANGE_MAX_BYTES = 8192
MIN_CODE_BYTES, MAX_CODE_BYTES = 32, 128


def _portal_url():
    return str(getattr(settings, 'DEZK_MANAGED_AI_PORTAL_URL', '') or PORTAL_URL).strip()


def _portal_connect_urls():
    """Return ``(authorize_url, exchange_url)`` for console handoff, or None when local/invalid."""
    raw = _portal_url()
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
        'portal_url': _portal_url(),
        'portal_label': 'Get a key at console.dezk.ai',
        'portal_tab': '',
        'portal_tab_label': '',
        'has_key': active_version is not None,
        'models': {
            'enabled': models_on,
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
            want_dictation = want_read_aloud = bool(True if enable_voice is None else enable_voice)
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
            if ep is not None and ep.enabled and not model_access.origin_allowed(org, origin):
                # The Test of the new key goes to this address, so refuse before any request carries the key there.
                raise ValidationError('Company security restrictions do not permit this provider origin.')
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
                    display_name=MANAGED_ENDPOINT_DISPLAY_NAME,
                    model_key=str(named_key.pk),
                )
                models_changed = True
            elif (not ep.enabled or ep.kind != ModelEndpoint.Kind.OPENAI or ep.base_url != origin
                  or ep.model != chosen_model or ep.key_id != active_version.pk):
                context_tokens = ep.context_tokens or DEFAULT_CONTEXT_TOKENS
                max_output = min(ep.max_output_tokens or DEFAULT_MAX_OUTPUT_TOKENS, context_tokens - 1)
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
                    display_name=ep.display_name or MANAGED_ENDPOINT_DISPLAY_NAME,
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
                speech is not None and named_key is not None and speech.dictation and speech.key_id == named_key.pk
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
