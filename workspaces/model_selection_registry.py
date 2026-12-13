"""The tenant's current model selection, answered from the control plane.

ADR 0074 lets a security administrator choose, from the Company drawer's
Models tab, which model the tenant's bots answer with. Django holds the
selection as immutable revisions; this module lets the runtime follow it. The
model fixture asks before each turn which selection is current and builds
that turn's worker from the answer. ADR 0200 removed the built-in choices: a
selection names a registered endpoint, and without one there is no model.

ADR 0076 adds the tenant's registered endpoints: a selection may name one,
and the answer then carries the endpoint's fields (kind, base URL, model,
bounds, recorded digest, key reference) so the worker builds its transport
without touching Django. It carries no secret: the key reference is a
key store handle the model service resolves under an admitted round. Whether
the launcher can serve the named transport is the launcher's knowledge
(`resolve_turn_model`), never the registry's.

The registry also answers `test` for the control plane's own identity: it
runs the endpoint probe of `model_endpoint.probe` against a registered
endpoint and returns the fixed outcome, so the page's Test button never
connects to a model server itself.

ADR 0305: the same identity sends `transcribe`, one member's dictation clip
and the company's chosen speech endpoint. The registry resolves the key with
the reason `speech.transcribe`, sends the clip (`speech_transcription`), and
answers the text or a fixed failure class. It keeps no clip and no text.
ADR 0305 slice 2: the same identity sends `speak`, one part of a reply's speech
text, the voice and the company's chosen speech endpoint. The registry resolves
the key with the reason `speech.speak`, sends the text (`speech_output`), and
answers MP3 audio or a fixed failure class. It keeps no text and no audio.
"""
import base64
import binascii
import threading
from uuid import UUID

from .service_rpc import rpc
from .key_protocol import MODEL_PROVIDERS, REGISTRY_KEY_REASONS, SPEECH_KEY_REASON, SPEECH_OUTPUT_KEY_REASON
from .denials import DiagnosticDenied
from .firecracker import ProviderDenied
from .model_endpoint import (discover_models, discover_result_checked, discover_target_checked,
                             endpoint_checked, endpoint_key_provider, key_reference_checked, probe,
                             probe_target_checked, result_checked)

TRANSPORTS = ('endpoint',)
# ADR 0200: the built-in transports a saved or published answer may still name;
# such an answer is read as no selection. An extension adds the further removed transports that the saved
# selections of its older installs hold (the ``model.removed`` hook); the open edition refuses them.
REMOVED_TRANSPORTS = ('default', 'local', 'anthropic-direct')
ANSWER_FIELDS = {'tenant', 'revision', 'transport', 'local_model', 'endpoint'}


def _tenant(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied('Invalid model-selection registry tenant.') from None
    return value


def _subject(value):
    try:
        if str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ProviderDenied('Invalid model-selection registry subject.') from None
    return value


def removed_labels():
    """The further removed model keys and transports of an extension, each with its former choice label.
    The open edition has none."""
    from .extensions import contribute
    return contribute('model.removed')


def removed_alias(value):
    """Whether an extension reads ``value``, a model key or a transport, as a further removed choice.
    The one test of both guards: this registry and ``tenancy.removed_models.removed_key``."""
    if type(value) is not str or not value or value in TRANSPORTS or value.startswith('endpoint:'):
        return False
    return value in removed_labels()


def selection_checked(value, tenant):
    """A registry answer: None, or the tenant's current registered endpoint.
    An answer that still names a removed built-in transport (ADR 0200) is
    read as no selection."""
    if value is None:
        return None
    if type(value) is not dict or set(value) != ANSWER_FIELDS:
        raise ProviderDenied('Invalid model-selection registry answer.')
    if value['tenant'] != tenant:
        raise ProviderDenied('Model-selection registry answer names another tenant.')
    if type(value['revision']) is not int or value['revision'] < 1:
        raise ProviderDenied('Invalid model-selection registry answer.')
    if value['transport'] in REMOVED_TRANSPORTS or removed_alias(value['transport']):
        return None
    if value['transport'] not in TRANSPORTS or value['local_model'] is not None:
        raise ProviderDenied('Invalid model-selection registry answer.')
    return {'tenant': tenant, 'revision': value['revision'], 'transport': 'endpoint',
            'local_model': None, 'endpoint': endpoint_checked(value['endpoint'])}


def custody_credential(socket_path, expected_uid):
    """`credential(tenant, key)` over the model-provider key store socket: the
    key's text for a Test (reason `model.test`), which the caller uses for one
    request header and then drops. The key store admits the reason to its explicit
    tester or registrar identity; authority admits only the tenant's current binding."""
    if not isinstance(socket_path, str) or not socket_path:
        raise ProviderDenied('Invalid model-provider custody socket.')
    if type(expected_uid) is not int or expected_uid < 0:
        raise ProviderDenied('Invalid model-provider custody identity.')

    def resolve(request):
        return rpc(socket_path, request, expected_uid=expected_uid)
    return lambda tenant, key, provider="anthropic", reason="model.test": resolved_credential(
        resolve, tenant, key, provider=provider, reason=reason)


def resolved_credential(resolve, tenant, key, provider="anthropic", reason="model.test"):
    """One Test resolve of a key reference through `resolve(request)`: the
    key's text, or a denial. Nothing about the secret is kept or logged."""
    tenant = _tenant(tenant)
    if provider not in MODEL_PROVIDERS:
        raise ProviderDenied('Invalid model-key provider.')
    if reason not in REGISTRY_KEY_REASONS:
        raise ProviderDenied('Invalid model-key reason.')
    key = key_reference_checked(key)
    binding = {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': provider,
               'provider_workspace': key['provider_workspace'], 'key_id': key['key_id'],
               'key_version': key['key_version']}
    secret = resolve({'action': 'resolve', 'handle': key['handle'], 'binding': binding, 'reason': reason})
    try:
        raw = base64.b64decode(secret, validate=True)
        text = raw.decode('ascii')
    except (binascii.Error, UnicodeError, TypeError, ValueError):
        raise ProviderDenied('Model endpoint test credential unavailable.') from None
    if not text or len(raw) > 4096:
        raise ProviderDenied('Model endpoint test credential unavailable.')
    return text


class ModelSelectionRegistry:
    """Answer `current` for one caller identity from a trusted lookup, and
    `test` for the control plane's own identity by running the probe."""

    def __init__(self, current, *, allowed_uid, tester_uid=None, probe=probe, credential=None, transcribe=None,
                 discover=discover_models, speak=None, mint_speech_session=None):
        if not callable(current) or type(allowed_uid) is not int or allowed_uid < 0:
            raise ProviderDenied('Invalid model-selection registry configuration.')
        if tester_uid is not None and (type(tester_uid) is not int or tester_uid < 0):
            raise ProviderDenied('Invalid model-selection registry configuration.')
        if credential is not None and not callable(credential):
            raise ProviderDenied('Invalid model-selection registry configuration.')
        self.current, self.allowed_uid, self.tester_uid = current, allowed_uid, tester_uid
        self.probe = probe
        self.discover = discover
        # ADR 0076: `credential(tenant, key)` resolves a registered key's text
        # for a Test of an Anthropic endpoint; None when this world runs no
        # model-provider key store, and such a test is then `unsupported`.
        self.credential = credential
        from .speech_transcription import CONCURRENT_CLIPS, transcribe as send_clip
        self.transcribe = transcribe or send_clip
        from .speech_stream import mint_session as mint_stream
        self.mint_speech_session = mint_speech_session or mint_stream
        from .speech_output import speak as send_text
        self.speak = speak or send_text
        # A clip or a part of speech output holds a worker for up to the provider deadline; both share this bound,
        # so turns' lookups keep the rest of the pool.
        self.clips = threading.BoundedSemaphore(CONCURRENT_CLIPS)

    def peer_request_limit(self, uid):
        """ADR 0305: the tester's `transcribe` request holds one clip of at most 4 MiB as base64."""
        from .speech_transcription import MAX_CLIP_BYTES
        return 4 * MAX_CLIP_BYTES // 3 + 64 * 1024 if self.tester_uid is not None and uid == self.tester_uid else None

    def handle(self, request, uid):
        if type(request) is not dict:
            raise ProviderDenied('Model-selection registry caller denied.')
        action = request.get('action')
        if action in ('test', 'transcribe', 'transcribe_session', 'speak', 'list_models'):
            if self.tester_uid is None or uid != self.tester_uid:
                raise ProviderDenied('Model-selection registry caller denied.')
            if action == 'test':
                return self._test(request)
            if action == 'list_models':
                return self._list_models(request)
            if action == 'speak':
                return self._speak(request)
            if action == 'transcribe_session':
                return self._transcribe_session(request)
            return self._transcribe(request)
        if uid != self.allowed_uid:
            raise ProviderDenied('Model-selection registry caller denied.')
        # ADR 0083 amendment 2026-10-11: a run names its bot for that bot's pick.
        if action != 'current' or set(request) - {'bot'} != {'action', 'tenant', 'subject'}:
            raise ProviderDenied('Invalid model-selection registry request.')
        tenant = _tenant(request['tenant'])
        subject = _subject(request['subject'])
        if 'bot' in request:
            return selection_checked(self.current(tenant, subject, _subject(request['bot'])), tenant)
        return selection_checked(self.current(tenant, subject), tenant)

    def _with_speech_credential(self, tenant, endpoint, reason, call):
        """Resolve one company speech key under the shared clip concurrency bound and drop it on exit."""
        from .speech_transcription import failure
        if self.credential is None:
            return failure('key-unavailable')
        if not self.clips.acquire(blocking=False):
            return failure('busy')
        try:
            try:
                secret = self.credential(tenant, endpoint['key'], provider=endpoint['provider'], reason=reason)
            except (ProviderDenied, OSError):
                return failure('key-unavailable')
            try:
                return call(secret)
            finally:
                del secret
        finally:
            self.clips.release()

    def _transcribe(self, request):
        """One dictation clip (ADR 0305): resolve the company key for this clip only, send it, and answer the text
        or a failure class. A key that the key store does not resolve is `key-unavailable`; the reason never leaves."""
        from .speech_transcription import request_checked
        tenant = _tenant(request.get('tenant'))
        endpoint, clip, container, language = request_checked(request)
        return self._with_speech_credential(
            tenant, endpoint, SPEECH_KEY_REASON,
            lambda secret: self.transcribe(endpoint, clip, container, language, secret))

    def _transcribe_session(self, request):
        """One streaming dictation session (ADR 0305): resolve the company key for this handshake only, mint a
        short-lived ephemeral OpenAI Realtime transcription client secret, and drop the company key immediately."""
        from .speech_stream import session_request_checked
        tenant = _tenant(request.get('tenant'))
        endpoint, language = session_request_checked(request)
        return self._with_speech_credential(
            tenant, endpoint, SPEECH_KEY_REASON,
            lambda secret: self.mint_speech_session(endpoint, language, secret))

    def _speak(self, request):
        """One part of speech output (ADR 0305 slice 2), with the rules of a dictation clip: resolve the company key
        for this part only under `speech.speak`, send the text, and answer the audio or a failure class."""
        from .speech_output import request_checked
        tenant = _tenant(request.get('tenant'))
        endpoint, text, voice = request_checked(request)
        return self._with_speech_credential(
            tenant, endpoint, SPEECH_OUTPUT_KEY_REASON,
            lambda secret: self.speak(endpoint, text, voice, secret))

    def _test(self, request):
        """The probe against a registered endpoint's target: no prompt, no
        tokens, no gate, bounded by the probe's own timeout."""
        return result_checked(self._probe_request(request))

    def _probe_request(self, request):
        fields = set(request) - {'action', 'tenant'}
        tenant = _tenant(request.get('tenant'))
        if fields != {'endpoint'}:
            raise ProviderDenied('Invalid model-selection registry request.')
        target = probe_target_checked(request['endpoint'])
        key = target.get('key')
        if key is None:
            return result_checked(self.probe(target))
        # An Anthropic endpoint registered with a key: the key's text exists
        # here between the resolve and the probe's request header, and is not
        # part of the answer. A key that the key store no longer resolves (retired, or
        # not the tenant's current one) is reported as refused, with fixed
        # text; the reason never leaves.
        if self.credential is None:
            return result_checked({'outcome': 'unsupported', 'server_version': '', 'model_digest': '', 'model_path': ''})
        try:
            # The key provider follows the endpoint's kind and exact base URL:
            # an OpenAI API endpoint resolves only the `openai-api` key.
            provider = endpoint_key_provider(target['kind'], target['base_url'])
            secret = (self.credential(tenant, key) if provider == 'anthropic'
                      else self.credential(tenant, key, provider=provider))
        except (ProviderDenied, OSError):
            return result_checked({'outcome': 'key-refused', 'server_version': '', 'model_digest': '',
                                   'model_path': '', 'credential_unavailable': True})
        try:
            return result_checked(self.probe(target, credential=secret))
        finally:
            del secret

    def _list_models(self, request):
        """List a provider's available models without member content or a model gate."""
        fields = set(request) - {'action', 'tenant'}
        tenant = _tenant(request.get('tenant'))
        if fields != {'endpoint'}:
            raise ProviderDenied('Invalid model-selection registry request.')
        target = discover_target_checked(request['endpoint'])
        key = target.get('key')
        if key is None:
            return discover_result_checked(self.discover(target))
        if self.credential is None:
            return discover_result_checked({'outcome': 'unsupported', 'models': []})
        try:
            provider = endpoint_key_provider(target['kind'], target['base_url'])
            secret = (self.credential(tenant, key) if provider == 'anthropic'
                      else self.credential(tenant, key, provider=provider))
        except (ProviderDenied, OSError):
            return discover_result_checked({'outcome': 'key-refused', 'models': []})
        try:
            return discover_result_checked(self.discover(target, credential=secret))
        finally:
            del secret


def registry_client(socket_path, expected_uid):
    """`current(tenant, subject)` over the registry socket, validated on the way back."""
    if not isinstance(socket_path, str) or not socket_path:
        raise ProviderDenied('Invalid model-selection registry socket.')
    if type(expected_uid) is not int or expected_uid < 0:
        raise ProviderDenied('Invalid model-selection registry identity.')

    def current(tenant, subject, bot=None):
        tenant = _tenant(tenant)
        subject = _subject(subject)
        request = {'action': 'current', 'tenant': tenant, 'subject': subject}
        if bot is not None:
            request['bot'] = _subject(bot)
        return selection_checked(rpc(socket_path, request, expected_uid=expected_uid), tenant)
    return current


def django_current_model_selection():
    """The control plane's answer, imported lazily so runtime processes never load Django."""
    def current(tenant, subject=None, bot=None):
        from tenancy.model_selection import current_model_selection
        from tenancy.models import Membership, Organization
        organization = Organization.objects.filter(pk=UUID(tenant)).first()
        if organization is None:
            return None
        if subject is not None:
            from tenancy.group_model_policy import effective_group_model
            member = Membership.objects.filter(
                pk=UUID(subject), organization=organization, status=Membership.Status.ACTIVE
            ).first()
            if member is None:
                raise ProviderDenied('Effective group model is unavailable.')
            effective = effective_group_model(member)
            if not effective['available']:
                raise DiagnosticDenied('model-unavailable')
            if bot is not None:
                from tenancy.group_model_policy import bot_selections
                return bot_selections(member, effective).get(bot, effective['selection'])
            return effective['selection']
        record = current_model_selection(organization)
        if record is None or record.transport != 'endpoint':
            return None  # ADR 0200: a removed built-in selection is no selection.
        from tenancy.model_endpoints import endpoint_answer
        return {'tenant': tenant, 'revision': record.revision, 'transport': 'endpoint',
                'local_model': None, 'endpoint': endpoint_answer(record.endpoint)}
    return current


def launch_model(*, key_store=False):
    """What one launcher can serve (ADR 0200): no built-in model, only the
    endpoints companies register. The flag says that a key store of the model
    provider keys runs (ADR 0076), so a registered endpoint with a key is served."""
    return {'transport': None, 'local_model': None, 'served': frozenset(),
            'anthropic_endpoints': bool(key_store)}


def resolve_turn_model(launch, selection):
    """The registered endpoint one turn runs with.

    Without a selection the turn ends with the fixed `no-company-model`
    diagnostic before any worker starts (ADR 0200). An endpoint with a key on
    a launcher without a key store ends with `model-unavailable`, so the
    page can say the selection is unavailable.
    """
    if selection is None:
        raise DiagnosticDenied('no-company-model')
    if selection['transport'] != 'endpoint':
        raise DiagnosticDenied('model-unavailable')
    if selection['endpoint'].get('key') is not None and not launch.get('anthropic_endpoints'):
        raise DiagnosticDenied('model-unavailable')
    return {'transport': 'endpoint', 'local_model': None,
            'source': 'selected', 'revision': selection['revision'], 'endpoint': selection['endpoint']}
