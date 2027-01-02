/* Speech transcription provider templates for Admin › Voice (ADR 0305).
 * Each named template pairs a fixed provider URL with transcription models that
 * accept the browser containers Dezk records (WebM and MP4) over POST .../audio/transcriptions.
 * The server checks every value again when the administrator saves. */
export type VoiceModelTemplate = {id: string; label: string};
export type VoiceProvider = {
  id: string;
  label: string;
  keyProvider: 'openai-api' | 'openai';
  url: string;
  help: string;
  models: VoiceModelTemplate[];
};

export const LOCAL_DICTATION_PROVIDER = {
  id: 'local',
  label: 'On-device in browser (TinyASR, English)',
  help: 'Runs TinyASR (English) locally in each member’s browser using WebAssembly. No API key is needed and recordings never leave the device. First use downloads about 35 MB from this server and caches it in the browser.',
} as const;

export const VOICE_PROVIDERS: VoiceProvider[] = [
  {
    id: 'openai',
    label: 'OpenAI',
    keyProvider: 'openai-api',
    url: 'https://api.openai.com',
    help: 'Uses your company’s OpenAI API key.',
    models: [
      {id: 'gpt-4o-mini-transcribe', label: 'GPT-4o Mini Transcribe (fast)'},
      {id: 'gpt-4o-transcribe', label: 'GPT-4o Transcribe (highest accuracy)'},
    ],
  },
  {
    id: 'dezk-managed-ai',
    label: 'Dezk Managed AI',
    keyProvider: 'openai',
    url: 'https://models.dezk.ai',
    help: 'Uses your company’s Dezk Managed AI API key.',
    models: [
      {id: 'gpt-4o-mini-transcribe', label: 'GPT-4o Mini Transcribe'},
      {id: 'gpt-4o-transcribe', label: 'GPT-4o Transcribe'},
    ],
  },
  {
    id: 'groq',
    label: 'Groq',
    keyProvider: 'openai',
    url: 'https://api.groq.com/openai/v1',
    help: 'Groq OpenAI-compatible audio endpoint. Choose a company OpenAI-compatible key with your Groq API key.',
    models: [
      {id: 'whisper-large-v3-turbo', label: 'Whisper Large v3 Turbo (fast)'},
      {id: 'whisper-large-v3', label: 'Whisper Large v3 (highest accuracy)'},
    ],
  },
  {
    id: 'deepgram',
    label: 'Deepgram',
    keyProvider: 'openai',
    url: 'https://api.deepgram.com',
    help: 'Deepgram Nova streaming and clip transcription. Choose an OpenAI-compatible key with your Deepgram API key.',
    models: [
      {id: 'nova-3', label: 'Nova-3 (streaming, highest accuracy)'},
      {id: 'nova-2', label: 'Nova-2 (streaming)'},
    ],
  },
  {
    id: 'elevenlabs',
    label: 'ElevenLabs',
    keyProvider: 'openai',
    url: 'https://api.elevenlabs.io',
    help: 'ElevenLabs Scribe transcription. Choose an OpenAI-compatible key with your ElevenLabs API key.',
    models: [
      {id: 'scribe_v2', label: 'Scribe v2 (highest accuracy)'},
      {id: 'scribe_v1', label: 'Scribe v1'},
    ],
  },
  {
    id: 'own',
    label: 'Self-hosted or other OpenAI-compatible server',
    keyProvider: 'openai',
    url: '',
    help: 'Any server implementing /v1/audio/transcriptions (for example Speaches, faster-whisper-server, or whisper.cpp).',
    models: [],
  },
];

/** The configured base URL for a voice provider template, honoring install gateway overrides. */
export function voiceProviderUrl(provider: {id: string; url: string}, providerUrls?: Record<string, string>): string {
  return (providerUrls?.[provider.id] || provider.url).trim().replace(/\/+$/, '');
}

function normalizeVoiceTemplateUrl(id: string, url: string): string {
  const clean = url.trim().replace(/\/+$/, '').toLowerCase();
  return id === 'dezk-managed-ai' ? clean.replace(/\/v1$/, '') : clean;
}

/** The speech provider a saved dictation setting matches, or 'own' when none does. */
export function voiceProviderOf(keyProvider: string | undefined, url: string, providerUrls?: Record<string, string>): string {
  if (keyProvider === 'openai-api') return 'openai';
  const raw = url.trim().replace(/\/+$/, '').toLowerCase();
  if (!raw) return keyProvider === 'openai' ? 'own' : 'openai';
  const found = VOICE_PROVIDERS.find(item => {
    const templateUrl = voiceProviderUrl(item, providerUrls);
    return Boolean(templateUrl) && normalizeVoiceTemplateUrl(item.id, templateUrl) === normalizeVoiceTemplateUrl(item.id, raw);
  });
  return found ? found.id : 'own';
}

/* ADR 0305 slice 2: speech output templates for the company voice of Admin › Voice. */
export const OPENAI_LEGACY_VOICES = ['alloy', 'ash', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer'];
export const OPENAI_MINI_TTS_VOICES = ['alloy', 'ash', 'ballad', 'cedar', 'coral', 'echo', 'fable',
  'marin', 'nova', 'onyx', 'sage', 'shimmer', 'verse'];

export const ELEVENLABS_VOICES: readonly {id: string; label: string}[] = [
  {id: 'EXAVITQu4vr4xnSDxMaL', label: 'Sarah'},
  {id: '21m00Tcm4TlvDq8ikWAM', label: 'Rachel'},
  {id: 'Xb7hH8MSUJpSbSDYk0k2', label: 'Alice'},
  {id: 'JBFqnCBsd6RMkjVDRZzb', label: 'George'},
  {id: 'TX3LPaxmHKxFdv7VOQHJ', label: 'Liam'},
  {id: 'nPczCjzI2devNBz1zQrb', label: 'Brian'},
  {id: 'pNInz6obpgDQGcFmaJgB', label: 'Adam'},
  {id: 'ErXwobaYiN019PkySvjV', label: 'Antoni'},
];

export const DEEPGRAM_AURA2_VOICES: readonly {id: string; label: string}[] = [
  {id: 'aura-2-thalia-en', label: 'Thalia'},
  {id: 'aura-2-apollo-en', label: 'Apollo'},
  {id: 'aura-2-andromeda-en', label: 'Andromeda'},
  {id: 'aura-2-arcas-en', label: 'Arcas'},
  {id: 'aura-2-aries-en', label: 'Aries'},
  {id: 'aura-2-asteria-en', label: 'Asteria'},
  {id: 'aura-2-athena-en', label: 'Athena'},
  {id: 'aura-2-draco-en', label: 'Draco'},
  {id: 'aura-2-helena-en', label: 'Helena'},
  {id: 'aura-2-hyperion-en', label: 'Hyperion'},
  {id: 'aura-2-luna-en', label: 'Luna'},
  {id: 'aura-2-orion-en', label: 'Orion'},
  {id: 'aura-2-zeus-en', label: 'Zeus'},
];

export const DEEPGRAM_AURA1_VOICES: readonly {id: string; label: string}[] = [
  {id: 'aura-asteria-en', label: 'Asteria'},
  {id: 'aura-luna-en', label: 'Luna'},
  {id: 'aura-stella-en', label: 'Stella'},
  {id: 'aura-athena-en', label: 'Athena'},
  {id: 'aura-hera-en', label: 'Hera'},
  {id: 'aura-orion-en', label: 'Orion'},
  {id: 'aura-arcas-en', label: 'Arcas'},
  {id: 'aura-perseus-en', label: 'Perseus'},
  {id: 'aura-angus-en', label: 'Angus'},
  {id: 'aura-orpheus-en', label: 'Orpheus'},
  {id: 'aura-helios-en', label: 'Helios'},
  {id: 'aura-zeus-en', label: 'Zeus'},
];

const VOICE_LABELS = new Map<string, string>(
  [...ELEVENLABS_VOICES, ...DEEPGRAM_AURA2_VOICES, ...DEEPGRAM_AURA1_VOICES].map(item => [item.id, item.label]),
);

export type VoiceOutputProvider = VoiceProvider & {voices: string[]};

export const VOICE_OUTPUT_PROVIDERS: VoiceOutputProvider[] = [
  {
    id: 'openai',
    label: 'OpenAI',
    keyProvider: 'openai-api',
    url: 'https://api.openai.com',
    help: 'Uses your company’s OpenAI API key.',
    models: [
      {id: 'gpt-4o-mini-tts', label: 'GPT-4o Mini TTS'},
      {id: 'tts-1', label: 'TTS-1 (fast)'},
      {id: 'tts-1-hd', label: 'TTS-1 HD (highest quality)'},
    ],
    voices: OPENAI_MINI_TTS_VOICES,
  },
  {
    id: 'dezk-managed-ai',
    label: 'Dezk Managed AI',
    keyProvider: 'openai',
    url: 'https://models.dezk.ai',
    help: 'Uses your company’s Dezk Managed AI API key.',
    models: [
      {id: 'gpt-4o-mini-tts', label: 'GPT-4o Mini TTS'},
      {id: 'tts-1', label: 'TTS-1 (fast)'},
    ],
    voices: OPENAI_MINI_TTS_VOICES,
  },
  {
    id: 'elevenlabs',
    label: 'ElevenLabs',
    keyProvider: 'openai',
    url: 'https://api.elevenlabs.io',
    help: 'ElevenLabs natural AI voices. Choose an OpenAI-compatible key with your ElevenLabs API key.',
    models: [
      {id: 'eleven_flash_v2_5', label: 'Flash v2.5 (fastest, ~75 ms)'},
      {id: 'eleven_turbo_v2_5', label: 'Turbo v2.5 (balanced)'},
      {id: 'eleven_multilingual_v2', label: 'Multilingual v2 (richest)'},
    ],
    voices: ELEVENLABS_VOICES.map(item => item.id),
  },
  {
    id: 'deepgram',
    label: 'Deepgram',
    keyProvider: 'openai',
    url: 'https://api.deepgram.com',
    help: 'Deepgram Aura low-latency AI voices. Choose an OpenAI-compatible key with your Deepgram API key.',
    models: [
      {id: 'aura-2', label: 'Aura-2 (latest)'},
      {id: 'aura-1', label: 'Aura-1'},
    ],
    voices: DEEPGRAM_AURA2_VOICES.map(item => item.id),
  },
  {
    id: 'own',
    label: 'Self-hosted or other OpenAI-compatible server',
    keyProvider: 'openai',
    url: '',
    help: 'Any server implementing /v1/audio/speech with MP3 audio (for example Kokoro-FastAPI or Speaches).',
    models: [],
    voices: [],
  },
];

/** The output provider a saved company-voice setting matches, or 'own' when none does. */
export function voiceOutputProviderOf(keyProvider: string | undefined, url: string, providerUrls?: Record<string, string>): string {
  if (keyProvider === 'openai-api') return 'openai';
  const raw = url.trim().replace(/\/+$/, '').toLowerCase();
  if (!raw) return keyProvider === 'openai' ? 'own' : 'openai';
  const found = VOICE_OUTPUT_PROVIDERS.find(item => {
    const templateUrl = voiceProviderUrl(item, providerUrls);
    return Boolean(templateUrl) && normalizeVoiceTemplateUrl(item.id, templateUrl) === normalizeVoiceTemplateUrl(item.id, raw);
  });
  return found ? found.id : 'own';
}

/** Built-in voices supported by a named output provider and model (empty for self-hosted servers). */
export function voicesForOutputModel(provider: VoiceOutputProvider, model: string): string[] {
  const clean = model.trim().toLowerCase();
  if (provider.id === 'openai' || provider.id === 'dezk-managed-ai') {
    return clean === 'tts-1' || clean === 'tts-1-hd' ? OPENAI_LEGACY_VOICES : OPENAI_MINI_TTS_VOICES;
  }
  if (provider.id === 'deepgram') {
    return (clean === 'aura-1' ? DEEPGRAM_AURA1_VOICES : DEEPGRAM_AURA2_VOICES).map(item => item.id);
  }
  return provider.voices;
}

/** Human-readable voice style label for member pickers (maps opaque IDs and Aura slugs to friendly names). */
export function voiceDisplayName(id: string): string {
  if (!id) return id;
  const known = VOICE_LABELS.get(id);
  if (known) return known;
  const aura = /^aura-(?:2-)?([a-z]+)-[a-z]{2}$/.exec(id);
  if (aura) return aura[1][0].toUpperCase() + aura[1].slice(1);
  return id[0].toUpperCase() + id.slice(1);
}
