/* Read-aloud shared state, per-member browser preferences, voice selection, and React hooks. */
import {useSyncExternalStore} from 'react';
import {showToast} from '../toast';
import {WAKE_PHRASE, isValidWakePhrase, normalizeWakePhrase} from '../wake-match';
import type {Reply, StreamReply} from './text';

export type BrowserVoices = 'local_and_online' | 'local_only' | 'off';
export type NoiseFilterLevel = 'quiet' | 'normal' | 'noisy';
export type Preferences = {
  voice?: string; providerVoice?: string; rate?: number; auto?: boolean; send?: boolean;
  sendDelay?: number; pause?: number; noSpeech?: number; interrupt?: boolean; wake?: boolean; wakePhrase?: string;
  noiseFilter?: NoiseFilterLevel;
};

export const synth: SpeechSynthesis | null = typeof window !== 'undefined' && 'speechSynthesis' in window
  && typeof SpeechSynthesisUtterance !== 'undefined' ? window.speechSynthesis : null;

export const RATES = [0.8, 0.9, 1, 1.1, 1.25, 1.5];
export const SEND_DELAYS = [0, 0.5, 1, 2, 3];
export const PAUSE_SECONDS = [0.5, 0.7, 1, 1.5, 2, 3];
export const NO_SPEECH_SECONDS = [10, 15, 30, 60, 120];
export const NOISE_FILTER_LEVELS: readonly NoiseFilterLevel[] = ['quiet', 'normal', 'noisy'];
export const DEFAULT_SEND_DELAY = 0, DEFAULT_PAUSE = 0.7, DEFAULT_NO_SPEECH = 30;
export const DEFAULT_NOISE_FILTER: NoiseFilterLevel = 'normal';

export const readAloudState = {
  policy: 'off' as BrowserVoices,
  owner: '',
  generation: 0,
  speaking: null as string | null,
  loading: null as string | null,
  startedAt: 0,
  // Slice 2: the company's provider voice reads replies in place of a browser voice.
  provider: false,
  companyVoiceName: '',
  companyVoiceChoices: [] as string[],
  // The plain sentence of the last reading that failed, shown beside its Listen control (and as a toast for provider TTS errors).
  problem: null as {key: string; text: string; id: number; provider?: boolean} | null,
  // The automatic replies of the open conversation, in the order they completed, and the one that is spoken now.
  queue: [] as Reply[],
  automatic: null as Reply | null,
  activeStream: null as StreamReply | null,
  wakeStream: null as (() => void) | null,
  latestReply: null as Reply | null,
  /* Voice mode (dictation.tsx) reads each reply too, whatever the member's saved Auto-read choice, until the member
   * turns read-back off in it. `voiceOn` is whether voice mode is on; `modeReads` is whether it reads the replies. */
  voiceOn: false,
  modeReads: false,
  /* While the user is actively speaking/capturing, automatic replies wait in the queue.
   * `manualBlocked` is true only during push-to-talk recording; hands-free listening yields to manual Listen. */
  held: false,
  manualBlocked: false,
  /* The replies seen running in the open conversation. */
  running: new Set<string>(),
  suppressedRuns: new Set<string>(),
  steeringCounts: new Map<string, number>(),
  streams: new Map<string, StreamReply>(),
  followed: '',
};

let version = 0;
let problemSeq = 0;
const listeners = new Set<() => void>();

export function reportReadAloudProblem(key: string, text: string, provider = false) {
  readAloudState.problem = {key, text, id: ++problemSeq, provider};
  if (provider) showToast(text, {tone: 'error', dedupeKey: 'tts'});
  changed();
}

export function clearReadAloudProblem() {
  if (!readAloudState.problem) return;
  readAloudState.problem = null;
  changed();
}
let cachedPrefsKey = '';
let cachedPrefsRaw: string | null = null;
let cachedPrefs: Preferences | null = null;
let cachedOfferedPolicy: string | null = null;
let cachedOfferedVoices: SpeechSynthesisVoice[] | null = null;
let cachedVoiceKey = '';
let cachedChosenVoice: SpeechSynthesisVoice | null = null;

function invalidateVoiceCaches() {
  cachedOfferedPolicy = null;
  cachedOfferedVoices = null;
  cachedVoiceKey = '';
  cachedChosenVoice = null;
}

export function changed() {
  invalidateVoiceCaches();
  version++;
  listeners.forEach(listener => listener());
}
export function subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener); }; }
export function subscribeReadAloud(listener: () => void) { return subscribe(listener); }

/* After a reply completed and was read (or could not be read), voice mode listens again. */
const readListeners = new Set<() => void>();
export function onReplyRead(listener: () => void) { readListeners.add(listener); return () => { readListeners.delete(listener); }; }
export function replyRead() { readListeners.forEach(listener => listener()); }

/* Hook registered by the mic controller so playback (manual Listen, /voice replay, or Auto-read) can cleanly yield
 * an idle hands-free listener (or active hands-free capture on explicit manual Listen) without circular imports. */
let yieldListeningHook: ((includeCapturing: boolean) => void) | null = null;
export function registerYieldListening(hook: ((includeCapturing: boolean) => void) | null) { yieldListeningHook = hook; }
export function yieldHandsFreeListener(includeCapturing = false) { yieldListeningHook?.(includeCapturing); }

function storageKey() { return 'dezk.read-aloud.' + (readAloudState.owner || 'member'); }
export function preferences(): Preferences {
  const key = storageKey();
  let raw = '{}';
  try { raw = localStorage.getItem(key) || '{}'; } catch { raw = '{}'; }
  if (cachedPrefs !== null && cachedPrefsKey === key && cachedPrefsRaw === raw) return cachedPrefs;
  let parsed: Preferences;
  try {
    const value = JSON.parse(raw);
    parsed = value && typeof value === 'object' ? value : {};
  } catch { parsed = {}; }
  cachedPrefs = parsed;
  cachedPrefsKey = key;
  cachedPrefsRaw = raw;
  return parsed;
}
export function savePreferences(change: Preferences) {
  const next = {...preferences(), ...change};
  const serialized = JSON.stringify(next);
  cachedPrefsKey = storageKey();
  cachedPrefsRaw = serialized;
  cachedPrefs = next;
  try { localStorage.setItem(cachedPrefsKey, serialized); } catch { /* this page only */ }
  changed();
}

export function numericChoice(value: unknown, allowed: readonly number[], fallback: number): number {
  return typeof value === 'number' && allowed.includes(value) ? value : fallback;
}

/* Whether this member's dictation sends itself when the microphone is released (owner 2026-12-06). It is kept with
 * the read-aloud choices, per member on this device, and is off until the member turns it on. */
export function sendsDictation() { return preferences().send === true; }
export function setSendsDictation(on: boolean) { savePreferences({send: on}); }
export function useSendsDictation() { useSyncExternalStore(subscribe, () => version); return sendsDictation(); }

/* ADR 0312: always-on local wake-word standby preference, per member on this device; off until explicitly enabled. */
export function wakeWordEnabled() { return preferences().wake === true; }
export function setWakeWordEnabled(on: boolean) { savePreferences({wake: on}); }
export function useWakeWordEnabled() { useSyncExternalStore(subscribe, () => version); return wakeWordEnabled(); }
export function wakePhrase(): string {
  const saved = preferences().wakePhrase;
  return typeof saved === 'string' && isValidWakePhrase(saved) ? normalizeWakePhrase(saved) : WAKE_PHRASE;
}
export function setWakePhrase(raw: string): string {
  const clean = normalizeWakePhrase(raw);
  const next = !clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase() || !isValidWakePhrase(clean) ? '' : clean;
  savePreferences({wakePhrase: next || undefined});
  return next || WAKE_PHRASE;
}
export function useWakePhrase() { useSyncExternalStore(subscribe, () => version); return wakePhrase(); }

export function readRate() { return numericChoice(preferences().rate, RATES, 1); }
export function sendDelaySeconds() { return numericChoice(preferences().sendDelay, SEND_DELAYS, DEFAULT_SEND_DELAY); }
export function setSendDelaySeconds(seconds: number) { savePreferences({sendDelay: numericChoice(seconds, SEND_DELAYS, DEFAULT_SEND_DELAY)}); }
export function useSendDelaySeconds() { useSyncExternalStore(subscribe, () => version); return sendDelaySeconds(); }
export function pauseSeconds() { return numericChoice(preferences().pause, PAUSE_SECONDS, DEFAULT_PAUSE); }
export function setPauseSeconds(seconds: number) { savePreferences({pause: numericChoice(seconds, PAUSE_SECONDS, DEFAULT_PAUSE)}); }
export function usePauseSeconds() { useSyncExternalStore(subscribe, () => version); return pauseSeconds(); }
export function noSpeechSeconds() { return numericChoice(preferences().noSpeech, NO_SPEECH_SECONDS, DEFAULT_NO_SPEECH); }
export function setNoSpeechSeconds(seconds: number) { savePreferences({noSpeech: numericChoice(seconds, NO_SPEECH_SECONDS, DEFAULT_NO_SPEECH)}); }
export function useNoSpeechSeconds() { useSyncExternalStore(subscribe, () => version); return noSpeechSeconds(); }
export function interruptsReading() { return preferences().interrupt !== false; }
export function setInterruptsReading(on: boolean) { savePreferences({interrupt: on}); }
export function useInterruptsReading() { useSyncExternalStore(subscribe, () => version); return interruptsReading(); }
export function noiseFilterLevel(): NoiseFilterLevel {
  const saved = preferences().noiseFilter;
  return typeof saved === 'string' && NOISE_FILTER_LEVELS.includes(saved as NoiseFilterLevel)
    ? (saved as NoiseFilterLevel)
    : DEFAULT_NOISE_FILTER;
}
export function setNoiseFilterLevel(level: NoiseFilterLevel) {
  savePreferences({noiseFilter: NOISE_FILTER_LEVELS.includes(level) ? level : DEFAULT_NOISE_FILTER});
}
export function useNoiseFilterLevel() { useSyncExternalStore(subscribe, () => version); return noiseFilterLevel(); }
export function readingStartedAt() { return readAloudState.startedAt; }

/* The voices that the company setting lets this page offer, in the browser's order. */
export function offeredVoices(): SpeechSynthesisVoice[] {
  if (!synth || readAloudState.policy === 'off') return [];
  if (cachedOfferedVoices !== null && cachedOfferedPolicy === readAloudState.policy) return cachedOfferedVoices;
  const all = synth.getVoices();
  if (!all.length) return [];
  cachedOfferedPolicy = readAloudState.policy;
  cachedOfferedVoices = readAloudState.policy === 'local_only' ? all.filter(voice => voice.localService) : all;
  return cachedOfferedVoices;
}

/* The voices in the order of the Account list: those of the browser language first, then those of the same language
 * in another region, then the rest; each group keeps the browser's order. */
export function listedVoices(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase().replace('_', '-'), primary = lang.split('-')[0];
  const rank = (voice: SpeechSynthesisVoice) => {
    const tag = (voice.lang || '').toLowerCase().replace('_', '-');
    return tag === lang ? 0 : tag.split('-')[0] === primary ? 1 : 2;
  };
  return voices.map((voice, index) => ({voice, index})).sort((a, b) => rank(a.voice) - rank(b.voice) || a.index - b.index)
    .map(item => item.voice);
}

/* The default voice: a local voice in the browser language (exact locale, then same primary language); else an online
 * voice in the browser language (exact locale first, preferring the browser default when it matches that language);
 * else the browser default voice; else the first voice offered. */
export function defaultVoice(voices: SpeechSynthesisVoice[], language = typeof navigator !== 'undefined' ? navigator.language : 'en') {
  const lang = (language || 'en').toLowerCase().replace('_', '-'), primary = lang.split('-')[0];
  const speaks = (voice: SpeechSynthesisVoice, exact: boolean) => {
    const tag = (voice.lang || '').toLowerCase().replace('_', '-');
    return exact ? tag === lang : tag.split('-')[0] === primary;
  };
  return voices.find(voice => voice.localService && voice.default && speaks(voice, true))
    || voices.find(voice => voice.localService && speaks(voice, true))
    || voices.find(voice => voice.localService && voice.default && speaks(voice, false))
    || voices.find(voice => voice.localService && speaks(voice, false))
    || voices.find(voice => voice.default && speaks(voice, true))
    || voices.find(voice => speaks(voice, true))
    || voices.find(voice => voice.default && speaks(voice, false))
    || voices.find(voice => speaks(voice, false))
    || voices.find(voice => voice.default)
    || voices[0] || null;
}

export function chosenVoice(): SpeechSynthesisVoice | null {
  const voices = offeredVoices(), saved = preferences().voice || '';
  const key = `${readAloudState.policy}\0${saved}\0${voices.length}`;
  if (cachedVoiceKey === key) return cachedChosenVoice;
  cachedVoiceKey = key;
  cachedChosenVoice = voices.find(voice => voice.voiceURI === saved) || defaultVoice(voices);
  return cachedChosenVoice;
}

export function providerVoiceChoices(): string[] { return readAloudState.companyVoiceChoices; }
export function defaultProviderVoice(): string { return readAloudState.companyVoiceName; }
export function providerVoiceOverride(): string {
  const saved = preferences().providerVoice;
  return typeof saved === 'string' && readAloudState.companyVoiceChoices.includes(saved) ? saved : '';
}
export function chosenProviderVoice(): string { return providerVoiceOverride() || readAloudState.companyVoiceName; }
export function setProviderVoiceChoice(voice: string) {
  const clean = voice.trim();
  const next = clean && readAloudState.companyVoiceChoices.includes(clean) ? clean : undefined;
  savePreferences({providerVoice: next});
}

/* Whether this browser has speech synthesis at all. */
export function readAloudSupported() { return synth !== null || readAloudState.provider; }
/* Whether this page offers read-aloud: the browser has speech synthesis, the company allows browser voices, and at
 * least one allowed voice exists. */
export function readAloudOffered() { return readAloudState.provider || offeredVoices().length > 0; }
export function providerVoice() { return readAloudState.provider; }
export function autoRead() {
  if (!readAloudOffered()) return false;
  return readAloudState.voiceOn ? readAloudState.modeReads : preferences().auto === true;
}

export function useReadAloud() {
  useSyncExternalStore(subscribe, () => version);
  return {
    offered: readAloudOffered(),
    speaking: readAloudState.speaking,
    loading: readAloudState.loading,
    auto: readAloudOffered() && preferences().auto === true,
    problem: readAloudState.problem,
  };
}

export function useVoiceReadState() {
  useSyncExternalStore(subscribe, () => version);
  return {offered: readAloudOffered(), speaking: readAloudState.speaking !== null, auto: autoRead()};
}
