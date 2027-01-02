"""Read-only host diagnostic tool for the member's live browser voice status (ADR 0305).

The member's page attaches an optional, strictly validated ephemeral snapshot to interactive
``/chat/api/submit`` requests. The content service keeps only the latest snapshot per
``(tenant, subject)`` in bounded in-memory state — never persisted to SQLite/PostgreSQL, never
injected into normal prompt tokens, and never containing audio, transcripts, ``lastHeard``,
wake phrase text, API keys, or URLs.

Why host code instead of a skill: a guest skill has no access to the member's browser
microphone, AudioContext, VAD worker, TinyASR engine, wake-word diagnostics, or read-aloud state.
This is an application guard, not an operating-system boundary.
"""
import json
import math

from .errors import ProviderDenied


TOOL_NAME = 'voice.status'
STATUS_LIMIT = 2048
RESULT_LIMIT = 4096
ARGUMENT_REFUSAL = {
    'ran': False,
    'refused': 'tool-arguments-invalid',
    'guidance': f'{TOOL_NAME} takes no arguments. Call it with {{}}.',
}

_TOP_KEYS = frozenset({
    'dictation', 'mode', 'phase', 'browser', 'read_aloud', 'wake', 'noise', 'preferences', 'last_error',
})
_DICTATION_KEYS = frozenset({'enabled', 'engine', 'streaming'})
_BROWSER_KEYS = frozenset({
    'dictation_supported', 'voice_mode_supported', 'barge_in_supported',
    'wake_supported', 'wasm_relaxed_simd', 'worker_active', 'local_stt_ready',
})
_READ_ALOUD_KEYS = frozenset({'offered', 'source', 'auto_read', 'rate', 'browser_voice_count'})
_WAKE_KEYS = frozenset({
    'allowed', 'active', 'engine', 'trained_samples', 'audio_state',
    'frames', 'max_prob', 'last_score', 'loading', 'suspended',
})
_NOISE_KEYS = frozenset({
    'filter', 'ambient_floor', 'trigger', 'mic_state',
    'echo_cancellation', 'noise_suppression', 'auto_gain',
})
_PREFERENCE_KEYS = frozenset({'interrupt', 'auto_send', 'send_delay_s', 'pause_s', 'idle_timeout_s'})

_ENGINES = frozenset({'off', 'local', 'provider'})
_MODES = frozenset({'off', 'handsfree', 'standby', 'enrolling'})
_PHASES = frozenset({'idle', 'opening', 'recording', 'sending', 'pending', 'notice'})
_READ_SOURCES = frozenset({'off', 'browser', 'company'})
_WAKE_ENGINES = frozenset({'none', 'hey_dezk', 'custom', 'asr'})
_AUDIO_STATES = frozenset({'none', 'running', 'suspended', 'closed'})
_NOISE_FILTERS = frozenset({'quiet', 'normal', 'noisy'})
_MIC_STATES = frozenset({'quiet', 'noise', 'speech'})
_ERROR_CODES = frozenset({
    '',
    'mic_blocked',
    'mic_failed',
    'dictation_disabled',
    'dictation_local_reload',
    'provider_auth',
    'provider_unreachable',
    'provider_timeout',
    'provider_error',
    'local_stt_unsupported',
    'local_stt_timeout',
    'local_stt_load_failed',
    'local_stt_failed',
    'wake_error',
    'unknown',
})

DECLARATIONS = {
    TOOL_NAME: {
        'type': 'function',
        'function': {
            'name': TOOL_NAME,
            'description': (
                'Read the member\'s current browser voice, dictation, wake-word, microphone, '
                'and read-aloud diagnostic snapshot (equivalent to /voice status). Read-only; '
                'contains no audio, transcripts, wake phrase text, keys, or URLs. Call this '
                'when the member asks to diagnose voice, dictation, microphone, wake-word, '
                'or read-aloud problems.'
            ),
            'parameters': {
                'type': 'object',
                'properties': {},
                'additionalProperties': False,
            },
        },
    },
}


def _bool(value):
    if type(value) is not bool:
        raise ProviderDenied('Invalid voice status.')
    return value


def _nullable_bool(value):
    if value is not None and type(value) is not bool:
        raise ProviderDenied('Invalid voice status.')
    return value


def _int_range(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ProviderDenied('Invalid voice status.')
    return value


def _float_range(value, low, high):
    if type(value) not in (int, float) or type(value) is bool:
        raise ProviderDenied('Invalid voice status.')
    num = float(value)
    if not math.isfinite(num) or not low <= num <= high:
        raise ProviderDenied('Invalid voice status.')
    return round(num, 4)


def _enum(value, allowed):
    if type(value) is not str or value not in allowed:
        raise ProviderDenied('Invalid voice status.')
    return value


def _section(raw, keys):
    if type(raw) is not dict or set(raw) != keys:
        raise ProviderDenied('Invalid voice status.')
    return raw


def validate_voice_status(raw):
    """Validate and return a clean copy of the closed browser voice diagnostic snapshot."""
    if type(raw) is not dict or set(raw) != _TOP_KEYS:
        raise ProviderDenied('Invalid voice status.')
    try:
        encoded = json.dumps(raw, sort_keys=True, separators=(',', ':'), allow_nan=False,
                             ensure_ascii=False).encode('utf-8')
    except (TypeError, ValueError):
        raise ProviderDenied('Invalid voice status.') from None
    if len(encoded) > STATUS_LIMIT:
        raise ProviderDenied('Invalid voice status.')

    dictation = _section(raw['dictation'], _DICTATION_KEYS)
    browser = _section(raw['browser'], _BROWSER_KEYS)
    read_aloud = _section(raw['read_aloud'], _READ_ALOUD_KEYS)
    wake = _section(raw['wake'], _WAKE_KEYS)
    noise = _section(raw['noise'], _NOISE_KEYS)
    prefs = _section(raw['preferences'], _PREFERENCE_KEYS)
    last_error = _enum(raw['last_error'], _ERROR_CODES)

    cleaned = {
        'dictation': {
            'enabled': _bool(dictation['enabled']),
            'engine': _enum(dictation['engine'], _ENGINES),
            'streaming': _bool(dictation['streaming']),
        },
        'mode': _enum(raw['mode'], _MODES),
        'phase': _enum(raw['phase'], _PHASES),
        'browser': {key: _bool(browser[key]) for key in sorted(_BROWSER_KEYS)},
        'read_aloud': {
            'offered': _bool(read_aloud['offered']),
            'source': _enum(read_aloud['source'], _READ_SOURCES),
            'auto_read': _bool(read_aloud['auto_read']),
            'rate': _float_range(read_aloud['rate'], 0.25, 4.0),
            'browser_voice_count': _int_range(read_aloud['browser_voice_count'], 0, 500),
        },
        'wake': {
            'allowed': _bool(wake['allowed']),
            'active': _bool(wake['active']),
            'engine': _enum(wake['engine'], _WAKE_ENGINES),
            'trained_samples': _int_range(wake['trained_samples'], 0, 100),
            'audio_state': _enum(wake['audio_state'], _AUDIO_STATES),
            'frames': _int_range(wake['frames'], 0, 100_000_000),
            'max_prob': _float_range(wake['max_prob'], 0.0, 1.0),
            'last_score': _float_range(wake['last_score'], 0.0, 1.0),
            'loading': _bool(wake['loading']),
            'suspended': _bool(wake['suspended']),
        },
        'noise': {
            'filter': _enum(noise['filter'], _NOISE_FILTERS),
            'ambient_floor': _float_range(noise['ambient_floor'], 0.0, 1.0),
            'trigger': _float_range(noise['trigger'], 0.0, 1.0),
            'mic_state': _enum(noise['mic_state'], _MIC_STATES),
            'echo_cancellation': _nullable_bool(noise['echo_cancellation']),
            'noise_suppression': _nullable_bool(noise['noise_suppression']),
            'auto_gain': _nullable_bool(noise['auto_gain']),
        },
        'preferences': {
            'interrupt': _bool(prefs['interrupt']),
            'auto_send': _bool(prefs['auto_send']),
            'send_delay_s': _int_range(prefs['send_delay_s'], 0, 300),
            'pause_s': _float_range(prefs['pause_s'], 0.1, 60.0),
            'idle_timeout_s': _int_range(prefs['idle_timeout_s'], 1, 3600),
        },
        'last_error': last_error,
    }
    return cleaned


def optional_voice_status(raw):
    """Validate an optional submit snapshot, returning None instead of failing the member's message."""
    try:
        return validate_voice_status(raw)
    except ProviderDenied:
        return None


class VoiceStatusToolExecutor:
    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Voice status unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Voice status tool binding denied.') from exc
        if name != TOOL_NAME:
            raise ProviderDenied('Invalid voice status tool call.')
        if not isinstance(arguments, dict) or arguments:
            return self.encoded(ARGUMENT_REFUSAL)
        result = self.content(grant, 'voice.status')
        return self.encoded(result)

    @staticmethod
    def encoded(result):
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if len(encoded.encode('utf-8')) > RESULT_LIMIT:
            raise ProviderDenied('Voice status result too large.')
        return encoded


def voice_status_host_tools(executor):
    if not isinstance(executor, VoiceStatusToolExecutor):
        raise ProviderDenied('Voice status tool executor unavailable.')
    return {name: {
        'declaration': declaration,
        'execute': executor.execute,
        'action_class': 'connector',
        'execution': 'guest-called',
        'programmatic_read': True,
        'concurrent_read': True,
    } for name, declaration in DECLARATIONS.items()}
