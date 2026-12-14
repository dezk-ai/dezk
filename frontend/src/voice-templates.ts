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
      {id: 'whisper-1', label: 'Whisper v1'},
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
    id: 'own',
    label: 'Self-hosted or other OpenAI-compatible server',
    keyProvider: 'openai',
    url: '',
    help: 'Any server implementing /v1/audio/transcriptions (for example Speaches, faster-whisper-server, or whisper.cpp).',
    models: [],
  },
];

/** The speech provider a saved dictation setting matches, or 'own' when none does. */
export function voiceProviderOf(keyProvider: string | undefined, url: string): string {
  if (keyProvider === 'openai-api') return 'openai';
  const normalized = url.trim().replace(/\/+$/, '').toLowerCase();
  if (!normalized) return keyProvider === 'openai' ? 'own' : 'openai';
  const found = VOICE_PROVIDERS.find(item => item.url && item.url.toLowerCase() === normalized);
  return found ? found.id : 'own';
}

/* ADR 0305 slice 2: speech output templates for the company voice of Admin › Voice. Each named template keeps its
 * provider URL fixed and suggests the models and voices of POST .../audio/speech with MP3 output. */
export const OPENAI_LEGACY_VOICES = ['alloy', 'ash', 'coral', 'echo', 'fable', 'nova', 'onyx', 'sage', 'shimmer'];
export const OPENAI_MINI_TTS_VOICES = ['alloy', 'ash', 'ballad', 'cedar', 'coral', 'echo', 'fable',
  'marin', 'nova', 'onyx', 'sage', 'shimmer', 'verse'];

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
    id: 'own',
    label: 'Self-hosted or other OpenAI-compatible server',
    keyProvider: 'openai',
    url: '',
    help: 'Any server implementing /v1/audio/speech with MP3 audio (for example Kokoro-FastAPI or Speaches).',
    models: [],
    voices: [],
  },
];

/** Built-in voices supported by a named output provider and model (empty for self-hosted servers). */
export function voicesForOutputModel(provider: VoiceOutputProvider, model: string): string[] {
  if (provider.id === 'openai') {
    const clean = model.trim().toLowerCase();
    return clean === 'tts-1' || clean === 'tts-1-hd' ? OPENAI_LEGACY_VOICES : OPENAI_MINI_TTS_VOICES;
  }
  return provider.voices;
}
