/* Slice 2 provider-voice audio playback (completed replies and streaming turns). */
import {ensureAecOutput, resumeAecOutput} from '../voice-aec';
import {
  autoRead,
  changed,
  interruptsReading,
  preferences,
  providerVoiceOverride,
  readAloudState,
  reportReadAloudProblem,
} from './store';
import {streamParts, type Reply, type StreamReply} from './text';

/* Slice 2: one audio element plays every part, so the tap that unlocked it on a phone serves the replies after it. */
let player: HTMLAudioElement | null = null;
let fetching: AbortController | null = null;
const greetingCache = new Map<string, Blob>();

export function clearProviderGreetingCache() {
  greetingCache.clear();
}
// A short silent sound that a tap plays to unlock the audio element (iOS plays audio only after a tap).
// Uses a blob: URL (not data:) so it complies with CSP media-src 'self' blob:.
const SILENCE_B64 = 'UklGRiwAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YQgAAACAgICAgICAgA==';
let silenceUrl: string | null = null;
function silenceBlobUrl(): string {
  if (!silenceUrl) {
    const raw = atob(SILENCE_B64), bytes = new Uint8Array(raw.length);
    for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
    silenceUrl = URL.createObjectURL(new Blob([bytes], {type: 'audio/wav'}));
  }
  return silenceUrl;
}
function revokeBlobSrc(element: HTMLAudioElement) {
  if (element.src.startsWith('blob:') && element.src !== silenceUrl) URL.revokeObjectURL(element.src);
}

export function audioElement() {
  if (!player && typeof Audio !== 'undefined') player = new Audio();
  return player;
}

export function setProviderPlaybackRate(rate: number) {
  if (player && readAloudState.speaking !== null) player.playbackRate = rate;
}

export function primeProviderAudio() {
  // Slice 2: the same rule for the provider voice: a silent sound in the tap unlocks the audio element.
  const element = audioElement();
  if (element && autoRead() && readAloudState.speaking === null) {
    if (readAloudState.voiceOn && interruptsReading()) void ensureAecOutput(element);
    element.src = silenceBlobUrl();
    element.play().catch(() => undefined);
  }
}

export function stopAudio() {
  fetching?.abort(); fetching = null;
  if (player) {
    player.onended = player.onerror = null;
    player.pause();
    revokeBlobSrc(player);
    player.removeAttribute('src');
  }
}

function playElementWithAec(element: HTMLAudioElement, mine: number, onFail: (message: string) => void) {
  const startPlayback = () => {
    if (readAloudState.generation !== mine) return;
    readAloudState.startedAt = Date.now();
    element.play().catch(() => onFail('Tap Listen to hear the reply.'));
  };
  if (readAloudState.voiceOn && interruptsReading()) {
    void ensureAecOutput(element).then(startPlayback, startPlayback);
  } else {
    resumeAecOutput(element);
    startPlayback();
  }
}

/* The parts of a reply in the provider voice, one after another; the next part is asked for while one plays. */
export function playProvider(
  reply: Reply,
  auto: boolean,
  mine: number,
  onDone: (auto: boolean) => void,
) {
  const read = window.platformSpeechRead, element = audioElement();
  const controller = new AbortController();
  fetching = controller;
  const voiceOverride = providerVoiceOverride();
  if (element && readAloudState.voiceOn && interruptsReading()) void ensureAecOutput(element).catch(() => {});
  const ask = (part: number) => read
    ? read(voiceOverride
      ? {conversation: reply.conversation, message: reply.key, part, voice: voiceOverride}
      : {conversation: reply.conversation, message: reply.key, part}, controller.signal)
    : Promise.reject(new Error('Listen is unavailable. Reload this page.'));
  const finish = (failure?: string) => {
    if (readAloudState.generation !== mine) return;
    if (failure) reportReadAloudProblem(reply.key, failure, true);
    fetching = null; readAloudState.speaking = null; readAloudState.loading = null; readAloudState.automatic = null; changed();
    onDone(auto);
  };
  const playPart = (part: number, pending: ReturnType<typeof ask>) => {
    pending.then(({audio, parts}) => {
      if (readAloudState.generation !== mine || !element) return;
      if (readAloudState.loading !== null) { readAloudState.loading = null; changed(); }
      const following = part + 1 < parts ? ask(part + 1) : null;
      // The next part is asked for now; a failure of it shows only when its turn comes.
      following?.catch(() => undefined);
      revokeBlobSrc(element);
      element.src = URL.createObjectURL(audio);
      element.playbackRate = preferences().rate || 1;
      element.onended = () => { if (readAloudState.generation === mine) { if (following) playPart(part + 1, following); else finish(); } };
      element.onerror = () => finish('The reply could not be played. Try again.');
      playElementWithAec(element, mine, finish);
    }).catch((error: Error) => {
      if (readAloudState.generation === mine && error?.name !== 'AbortError')
        finish(error?.message || 'The reply could not be read aloud. Try again.');
    });
  };
  playPart(0, ask(0));
}

/* Speak the fixed wake greeting ("How can I help you today?") in the company's provider voice, caching the clip. */
export function playProviderGreeting(
  mine: number,
  onDone: (auto: boolean) => void,
) {
  const read = window.platformSpeechRead, element = audioElement();
  const voiceOverride = providerVoiceOverride();
  const cacheKey = voiceOverride || readAloudState.companyVoiceName || 'default';
  let finished = false;
  const finish = (failure?: string) => {
    if (finished || readAloudState.generation !== mine) return;
    finished = true;
    if (element) {
      element.onended = null;
      element.onerror = null;
    }
    if (failure) reportReadAloudProblem('wake-greeting', failure, true);
    fetching = null; readAloudState.speaking = null; readAloudState.loading = null; readAloudState.automatic = null; changed();
    onDone(true);
  };
  if (!element) { finish(); return; }
  const cached = greetingCache.get(cacheKey);
  if (cached) {
    revokeBlobSrc(element);
    element.src = URL.createObjectURL(cached);
    element.playbackRate = preferences().rate || 1;
    element.onended = () => finish();
    element.onerror = () => { greetingCache.delete(cacheKey); finish(); };
    playElementWithAec(element, mine, () => finish());
    return;
  }
  if (!read) { finish(); return; }
  const controller = new AbortController();
  fetching = controller;
  if (readAloudState.voiceOn && interruptsReading()) void ensureAecOutput(element).catch(() => {});
  read(voiceOverride ? {greeting: true, voice: voiceOverride} : {greeting: true}, controller.signal)
    .then(({audio}) => {
      if (readAloudState.generation !== mine) return;
      greetingCache.set(cacheKey, audio);
      revokeBlobSrc(element);
      element.src = URL.createObjectURL(audio);
      element.playbackRate = preferences().rate || 1;
      element.onended = () => finish();
      element.onerror = () => { greetingCache.delete(cacheKey); finish(); };
      playElementWithAec(element, mine, () => finish());
    })
    .catch(() => {
      if (readAloudState.generation !== mine || controller.signal.aborted) return;
      finish();
    });
}

/* Stream settled parts of a running reply in the provider voice, prefetching the next part as soon as it settles. */
export function playProviderStream(
  entry: StreamReply,
  mine: number,
  onDone: (auto: boolean) => void,
) {
  const read = window.platformSpeechRead, element = audioElement();
  const controller = new AbortController();
  fetching = controller;
  const voiceOverride = providerVoiceOverride();
  if (element && readAloudState.voiceOn && interruptsReading()) void ensureAecOutput(element).catch(() => {});
  const ask = (part: number) => read
    ? read(voiceOverride
      ? {conversation: entry.conversation, message: entry.key, part, stream: true, voice: voiceOverride}
      : {conversation: entry.conversation, message: entry.key, part, stream: true}, controller.signal)
    : Promise.reject(new Error('Listen is unavailable. Reload this page.'));
  let inFlight: {part: number; promise: ReturnType<typeof ask>; streaming: boolean; settled: boolean} | null = null;
  let playing = false;
  let retriedFinalPart = -1;
  let serverKnownParts = 0;
  let serverFinalParts: number | null = null;
  const availableCount = () => {
    if (entry.final && !entry.markdown) return 0;
    return serverFinalParts !== null
      ? serverFinalParts
      : Math.max(serverKnownParts, streamParts(entry).length);
  };
  const prefetch = (part: number) => {
    if (inFlight || availableCount() <= part) return;
    const streaming = !entry.final;
    const promise = ask(part);
    const slot = {part, promise, streaming, settled: false};
    // Clear a transient streaming 404 so later updates can re-prefetch; other failures show when this part plays.
    promise.then(
      () => { slot.settled = true; },
      (error: Error & {status?: number}) => {
        slot.settled = true;
        if (inFlight?.promise === promise && streaming && error?.status === 404) inFlight = null;
      },
    );
    inFlight = slot;
  };
  const finish = (failure?: string) => {
    if (readAloudState.generation !== mine) return;
    readAloudState.wakeStream = null;
    if (failure || inFlight) {
      inFlight = null;
      controller.abort();
    }
    if (failure) reportReadAloudProblem(entry.key, failure, true);
    if (entry.final) readAloudState.streams.delete(entry.key);
    else entry.suppressed = true;
    fetching = null; readAloudState.speaking = null; readAloudState.loading = null; readAloudState.activeStream = null; changed();
    onDone(true);
  };
  const advance = () => {
    if (readAloudState.generation !== mine || !element) return;
    if (playing) { prefetch(entry.nextPart + 1); return; }
    if (entry.nextPart >= availableCount()) {
      if (entry.final || serverFinalParts !== null) finish();
      return;
    }
    playing = true;
    const part = entry.nextPart;
    const reused = inFlight && inFlight.part === part ? inFlight : null;
    if (reused) inFlight = null;
    const sentWhileStreaming = reused ? reused.streaming : !entry.final;
    const pending = reused ? reused.promise : ask(part);
    if (!reused?.settled && readAloudState.loading !== entry.key) {
      readAloudState.loading = entry.key;
      changed();
    }
    pending.then(({audio, parts, final}) => {
      if (readAloudState.generation !== mine || !element) return;
      if (readAloudState.loading !== null) { readAloudState.loading = null; changed(); }
      if (parts > serverKnownParts) serverKnownParts = parts;
      if (final === true) serverFinalParts = parts;
      if (availableCount() > part + 1) prefetch(part + 1);
      revokeBlobSrc(element);
      element.src = URL.createObjectURL(audio);
      element.playbackRate = preferences().rate || 1;
      element.onended = () => {
        if (readAloudState.generation !== mine) return;
        playing = false;
        entry.nextPart = part + 1;
        advance();
      };
      element.onerror = () => finish('The reply could not be played. Try again.');
      playElementWithAec(element, mine, finish);
    }).catch((error: Error & {status?: number}) => {
      if (readAloudState.generation !== mine || error?.name === 'AbortError') return;
      // While the turn was still running when sent, a 404 means the edge had not observed this part yet;
      // wait for the next update, or retry once if the turn completed while this request was in flight.
      if (sentWhileStreaming && error?.status === 404) {
        playing = false;
        if (entry.final && retriedFinalPart !== part) {
          retriedFinalPart = part;
          advance();
        }
        return;
      }
      finish(error?.message || 'The reply could not be read aloud. Try again.');
    });
  };
  readAloudState.wakeStream = advance;
  advance();
}
