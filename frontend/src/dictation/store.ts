/* Single authoritative voice-mode store (ADR 0305 / ADR 0312).
 * All voice-mode flags, UI phase, wake loading state, enrollment status, and ended notices
 * live in one immutable snapshot subscribed via `useSyncExternalStore`. */
import {useSyncExternalStore} from 'react';
import {offerCommand} from '../chat-commands';
import {pageCsrf} from '../client';
import {
  noiseFilterLevel, primeSpeech, readAloudOffered, sendsDictation, setModeReading, setSendsDictation,
  setWakeWordEnabled, wakePhrase, wakeWordEnabled, type NoiseFilterLevel,
} from '../read-aloud';
import {terminateVadWorker, warmLocalStt} from '../vad-worker-client';
import {type WakeEnrollSession, startWakeEnrollment, wakeWordSupported} from '../voice-wake';
import {WAKE_PHRASE} from '../wake-match';
import {REQUIRED_ENROLL_SAMPLES} from '../wake-templates';
import {closeVoiceCue, primeVoiceCue} from './cues';
import {transcribeClipLocally} from './local-stt';
import type {DictationEngine, VoiceModeKind, VoiceSnapshot, VoiceUiPhase, WakeLoadState} from './types';

export const MAX_SECONDS = 120;
export const MIN_SECONDS = 0.4;
// The recorder types in order of preference; the host takes WebM and MP4.
export const TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'];
// Voice mode: the pause that ends a recording, the wait for speech, and the level that counts as speech (RMS).
export const PAUSE_MS = 700, NO_SPEECH_MS = 30000;
// Send on release: 0 sends immediately once dictation finishes (configurable in Account > Voice).
export const SEND_DELAY_MS = 0;
export const SPEECH_LEVEL = 0.02;
export const NEAR_FIELD_SPEECH_LEVEL = 0.035;
export const SPEECH_SNR_RATIO = 2.6;
export const SPEECH_SNR_MARGIN = 0.015;
export const SUSTAIN_SNR_RATIO = 1.6;
export const SUSTAIN_SNR_MARGIN = 0.008;
export const MAX_NOISE_FLOOR = 0.12;
export const MIN_VOICED_POLLS = 2;

export const VOICE_GATE_TUNING: Record<NoiseFilterLevel, {
  speechLevel: number;
  nearFieldSpeechLevel: number;
  speechSnrRatio: number;
  speechSnrMargin: number;
  sustainSnrRatio: number;
  sustainSnrMargin: number;
  minVoicedPolls: number;
}> = {
  quiet: {
    speechLevel: 0.015,
    nearFieldSpeechLevel: 0.024,
    speechSnrRatio: 2.1,
    speechSnrMargin: 0.01,
    sustainSnrRatio: 1.4,
    sustainSnrMargin: 0.006,
    minVoicedPolls: 2,
  },
  normal: {
    speechLevel: SPEECH_LEVEL,
    nearFieldSpeechLevel: NEAR_FIELD_SPEECH_LEVEL,
    speechSnrRatio: SPEECH_SNR_RATIO,
    speechSnrMargin: SPEECH_SNR_MARGIN,
    sustainSnrRatio: SUSTAIN_SNR_RATIO,
    sustainSnrMargin: SUSTAIN_SNR_MARGIN,
    minVoicedPolls: MIN_VOICED_POLLS,
  },
  noisy: {
    speechLevel: 0.028,
    nearFieldSpeechLevel: 0.05,
    speechSnrRatio: 3.2,
    speechSnrMargin: 0.022,
    sustainSnrRatio: 1.9,
    sustainSnrMargin: 0.012,
    minVoicedPolls: 3,
  },
};

export function voiceGateTuning(level: NoiseFilterLevel = noiseFilterLevel()) {
  return VOICE_GATE_TUNING[level];
}

export function voiceGateOpenThreshold(floor: number, level: NoiseFilterLevel = noiseFilterLevel()): number {
  const t = voiceGateTuning(level);
  return Math.max(t.nearFieldSpeechLevel, floor * t.speechSnrRatio + t.speechSnrMargin);
}

const ENDED_DISMISS_MS = 8_000;

export const EMPTY_WAKE_LOAD: WakeLoadState = {loading: false, stage: '', progress: null, suspended: false};

let snapshot: VoiceSnapshot = {
  enabled: false,
  engine: 'off',
  wakeAllowed: true,
  mode: 'off',
  returnToWake: false,
  ui: {phase: 'idle'},
  wake: EMPTY_WAKE_LOAD,
  enrollStatus: '',
  ended: '',
  lastError: '',
};

let activeEnrollSession: WakeEnrollSession | null = null;
let enrollResumeWake = false;
let endedTimer = 0;
let transitionHook: ((prev: VoiceSnapshot, next: VoiceSnapshot) => void) | null = null;
const listeners = new Set<() => void>();

export function getVoiceSnapshot(): VoiceSnapshot { return snapshot; }
export const subscribeVoice = (listener: () => void) => {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
};
export function useVoiceSnapshot(): VoiceSnapshot {
  return useSyncExternalStore(subscribeVoice, getVoiceSnapshot);
}
export function registerTransitionHook(hook: ((prev: VoiceSnapshot, next: VoiceSnapshot) => void) | null) {
  transitionHook = hook;
}

export function updateVoiceSnapshot(updater: (prev: VoiceSnapshot) => VoiceSnapshot): VoiceSnapshot {
  const prev = snapshot;
  const next = updater(prev);
  if (next === prev) return prev;
  snapshot = next;
  if (prev.mode !== next.mode) {
    setModeReading(next.mode === 'handsfree' || next.mode === 'standby');
    if (next.mode === 'off') closeVoiceCue();
  }
  transitionHook?.(prev, next);
  listeners.forEach(listener => listener());
  return next;
}

export function setUiPhase(updater: VoiceUiPhase | ((current: VoiceUiPhase) => VoiceUiPhase)) {
  updateVoiceSnapshot(prev => {
    const nextUi = typeof updater === 'function' ? updater(prev.ui) : updater;
    return nextUi === prev.ui ? prev : {...prev, ui: nextUi};
  });
}

export function setWakeLoadState(patch: Partial<WakeLoadState>) {
  updateVoiceSnapshot(prev => ({...prev, wake: {...prev.wake, ...patch}}));
}

export function resetWakeLoadState() {
  updateVoiceSnapshot(prev => prev.wake === EMPTY_WAKE_LOAD ? prev : {...prev, wake: EMPTY_WAKE_LOAD});
}

export function setEnrollStatus(text: string) {
  updateVoiceSnapshot(prev => prev.enrollStatus === text ? prev : {...prev, enrollStatus: text});
}

const MAX_LAST_ERROR_CHARS = 200;

export function setLastVoiceError(message: string) {
  const clean = message.trim().slice(0, MAX_LAST_ERROR_CHARS);
  updateVoiceSnapshot(prev => prev.lastError === clean ? prev : {...prev, lastError: clean});
}

function clearEndedTimer() {
  if (endedTimer) { window.clearTimeout(endedTimer); endedTimer = 0; }
}

function scheduleEndedClear() {
  clearEndedTimer();
  if (!snapshot.ended || typeof window === 'undefined' || document.hidden) return;
  endedTimer = window.setTimeout(() => {
    endedTimer = 0;
    if (snapshot.ended) {
      updateVoiceSnapshot(prev => prev.ended ? {...prev, ended: ''} : prev);
    }
  }, ENDED_DISMISS_MS);
}

if (typeof document !== 'undefined') {
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearEndedTimer();
    else if (snapshot.ended) scheduleEndedClear();
  });
}

export function setEndedNotice(why: string) {
  updateVoiceSnapshot(prev => prev.ended === why ? prev : {...prev, ended: why});
  if (why) scheduleEndedClear();
  else clearEndedTimer();
}

export function clearDictationNotice() {
  clearEndedTimer();
  const clearEnded = Boolean(snapshot.ended);
  const clearUi = snapshot.ui.phase === 'notice' && !snapshot.ui.error;
  if (!clearEnded && !clearUi) return;
  updateVoiceSnapshot(prev => ({
    ...prev,
    ...(prev.ended ? {ended: ''} : {}),
    ...(prev.ui.phase === 'notice' && !prev.ui.error ? {ui: {phase: 'idle'}} : {}),
  }));
}

export function formatDuration(seconds: number): string {
  if (seconds >= 60 && seconds % 60 === 0) {
    const minutes = seconds / 60;
    return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
  }
  return `${seconds} ${seconds === 1 ? 'second' : 'seconds'}`;
}

/* Text that the host could read as a command: it starts with a slash. */
export function commandShaped(text: string) { return text.trimStart().startsWith('/'); }

/* Whether this browser can record a clip at all. */
export function dictationSupported() {
  return typeof window !== 'undefined' && typeof window.MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
    && TYPES.some(type => MediaRecorder.isTypeSupported(type));
}

/* Whether this browser can also measure the microphone level, which voice mode needs to hear a pause. */
export function voiceModeSupported() { return dictationSupported() && typeof window.AudioContext !== 'undefined'; }

export function updateVoiceCommand() {
  offerCommand('voice', (snapshot.enabled && voiceModeSupported()) || readAloudOffered());
}

export function voiceMode() { return snapshot.mode === 'handsfree' || snapshot.mode === 'standby'; }
export function useVoiceMode() { const s = useVoiceSnapshot(); return s.mode === 'handsfree' || s.mode === 'standby'; }
export function useVoiceListening() {
  const s = useVoiceSnapshot();
  const standbyListening = s.mode === 'standby' && !s.wake.loading && !s.wake.suspended
    && (s.ui.phase === 'idle' || (s.ui.phase === 'notice' && !s.ui.error));
  return s.ui.phase === 'recording' || standbyListening;
}
export function wakeStandby() { return snapshot.mode === 'standby'; }
export function handsFreeActive() { return snapshot.mode === 'handsfree'; }
export function clearReturnToWake() {
  if (!snapshot.returnToWake) return;
  updateVoiceSnapshot(prev => prev.returnToWake ? {...prev, returnToWake: false} : prev);
}

export function shouldReturnToWakeStandby(): boolean {
  return (snapshot.returnToWake || wakeWordEnabled())
    && snapshot.enabled && snapshot.wakeAllowed && wakeWordSupported();
}

export function returnToWakeStandby(): boolean {
  if (!shouldReturnToWakeStandby()) return false;
  setWakeStandby(true, '', false);
  return snapshot.mode === 'standby';
}

export function stopEnrollSession(resumeWake: boolean, nextStatus = '') {
  const session = activeEnrollSession;
  activeEnrollSession = null;
  const shouldResume = resumeWake && enrollResumeWake;
  enrollResumeWake = false;
  if (session) session.cancel();
  const canStandby = shouldResume && snapshot.enabled && snapshot.wakeAllowed && wakeWordSupported();
  const nextMode: VoiceModeKind = canStandby ? 'standby' : 'off';
  const nextEnded = nextStatus || snapshot.ended;
  updateVoiceSnapshot(prev => ({
    ...prev,
    mode: prev.mode === 'enrolling' ? nextMode : prev.mode,
    enrollStatus: nextStatus,
    ended: nextStatus ? nextStatus : prev.ended,
  }));
  if (nextEnded) scheduleEndedClear();
  else clearEndedTimer();
}

export function cancelWakeTraining() {
  if (!activeEnrollSession && snapshot.mode !== 'enrolling') return;
  stopEnrollSession(true, 'Wake-phrase training cancelled.');
}

export function beginWakeTraining(targetPhrase = wakePhrase()): {ok: true} | {ok: false; reason: string} {
  if (!snapshot.enabled) return {ok: false, reason: 'Dictation is off for your company. An administrator turns it on in Admin › Voice.'};
  if (!snapshot.wakeAllowed) return {ok: false, reason: 'Wake-word standby is off for your company. An administrator can allow it in Admin › Voice.'};
  if (!wakeWordSupported()) return {ok: false, reason: 'This browser cannot run local wake-phrase training.'};
  const clean = targetPhrase.trim();
  if (!clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase()) {
    return {ok: false, reason: `"${WAKE_PHRASE}" already uses the built-in neural wake model. Set a custom phrase first with /voice wake phrase <words>.`};
  }
  if (activeEnrollSession) {
    activeEnrollSession.cancel();
    activeEnrollSession = null;
  }
  const resume = snapshot.mode === 'standby';
  enrollResumeWake = resume;
  clearEndedTimer();
  updateVoiceSnapshot(prev => ({
    ...prev,
    mode: 'enrolling',
    returnToWake: false,
    enrollStatus: `Loading local model to train "${clean}"…`,
    ended: '',
  }));
  let session: WakeEnrollSession | null = null;
  session = startWakeEnrollment(clean, {
    onReady: () => {
      if (activeEnrollSession !== session) return;
      setEnrollStatus(`Say "${clean}" (1 of ${REQUIRED_ENROLL_SAMPLES})…`);
    },
    onSample: (count, total) => {
      if (activeEnrollSession !== session) return;
      if (count < total) setEnrollStatus(`Got ${count} of ${total} — say "${clean}" again…`);
    },
    onRetry: reason => {
      if (activeEnrollSession !== session) return;
      setEnrollStatus(`${reason} Say "${clean}" again…`);
    },
    onDone: (savedPhrase, count) => {
      if (activeEnrollSession !== session) return;
      activeEnrollSession = null;
      const shouldResume = enrollResumeWake;
      enrollResumeWake = false;
      const doneText = `Trained "${savedPhrase}" (${count} samples saved locally).`;
      const canStandby = shouldResume && snapshot.enabled && snapshot.wakeAllowed && wakeWordSupported();
      updateVoiceSnapshot(prev => ({
        ...prev,
        mode: canStandby ? 'standby' : 'off',
        enrollStatus: doneText,
        ended: canStandby ? '' : doneText,
      }));
      if (!canStandby) scheduleEndedClear();
      else clearEndedTimer();
    },
    onEnded: reason => {
      if (activeEnrollSession !== session) return;
      stopEnrollSession(false, reason || '');
    },
  });
  activeEnrollSession = session;
  return {ok: true};
}

/* Turn hands-free voice mode on or off; `why` is the notice that an automatic end shows. */
export function setVoiceMode(on: boolean, why = '') {
  if (on && activeEnrollSession) stopEnrollSession(false);
  const currentlyOn = snapshot.mode === 'handsfree';
  if (currentlyOn === on) {
    if (!on && why) setEndedNotice(why);
    return;
  }
  const returnToWake = on ? snapshot.mode === 'standby' : false;
  const ended = on ? '' : why;
  if (on && snapshot.engine === 'local') warmLocalStt();
  updateVoiceSnapshot(prev => ({
    ...prev,
    mode: on ? 'handsfree' : 'off',
    returnToWake,
    ended,
    ui: on && prev.ui.phase === 'notice' ? {phase: 'idle'} : prev.ui,
  }));
  if (ended) scheduleEndedClear();
  else clearEndedTimer();
}

/* Turn always-on local wake-word standby on or off (ADR 0312). `persist` saves the member's opt-in preference. */
export function setWakeStandby(on: boolean, why = '', persist = false) {
  if (on && (!snapshot.enabled || !snapshot.wakeAllowed || !wakeWordSupported())) return;
  if (on && activeEnrollSession) stopEnrollSession(false);
  if (persist) {
    setWakeWordEnabled(on);
    if (on && !sendsDictation()) setSendsDictation(true);
  }
  const currentlyStandby = snapshot.mode === 'standby';
  if (currentlyStandby === on) {
    if (!on && why) setEndedNotice(why);
    if (!on && snapshot.returnToWake) clearReturnToWake();
    return;
  }
  if (!on && snapshot.mode !== 'standby') {
    if (snapshot.returnToWake || why) {
      updateVoiceSnapshot(prev => ({
        ...prev,
        returnToWake: false,
        ended: why || prev.ended,
      }));
      if (why) scheduleEndedClear();
    }
    return;
  }
  const ended = on ? '' : why;
  if (on) { primeSpeech(); primeVoiceCue(); }
  updateVoiceSnapshot(prev => ({
    ...prev,
    mode: on ? 'standby' : 'off',
    returnToWake: false,
    ended,
    ui: on && prev.ui.phase === 'notice' ? {phase: 'idle'} : prev.ui,
  }));
  if (ended) scheduleEndedClear();
  else clearEndedTimer();
}

/* The company's switch and engine from the shell; server routes check again. */
export function setDictation(on: boolean | undefined, engine?: DictationEngine) {
  const nextEnabled = !!on;
  const nextEngine: DictationEngine = !nextEnabled ? 'off' : (engine === 'local' ? 'local' : 'provider');
  if (snapshot.enabled === nextEnabled && snapshot.engine === nextEngine) return;
  updateVoiceSnapshot(prev => ({...prev, enabled: nextEnabled, engine: nextEngine}));
  updateVoiceCommand();
  if (!nextEnabled) {
    clearReturnToWake();
    if (activeEnrollSession) stopEnrollSession(false);
    if (snapshot.mode === 'handsfree') setVoiceMode(false);
    if (snapshot.mode === 'standby') setWakeStandby(false, 'Wake-word standby is off: dictation was turned off for your company.');
  }
}

/* ADR 0312: the company's wake-word policy from the shell; turning it off stops any active standby session at once. */
export function setWakeWordPolicy(on: boolean | undefined) {
  const nextAllowed = on !== false;
  if (snapshot.wakeAllowed === nextAllowed) return;
  updateVoiceSnapshot(prev => ({...prev, wakeAllowed: nextAllowed}));
  if (!nextAllowed) {
    clearReturnToWake();
    if (activeEnrollSession) stopEnrollSession(false, 'Wake-word training stopped: disabled by your company.');
    if (snapshot.mode === 'standby') {
      setWakeStandby(false, 'Wake-word standby is off: disabled by your company.');
      terminateVadWorker();
    }
  }
}

export async function transcribe(blob: Blob, seconds: number): Promise<string> {
  if (snapshot.engine === 'local') {
    return await transcribeClipLocally(blob);
  }
  const response = await fetch('/api/speech/transcribe', {
    method: 'POST', credentials: 'same-origin', body: blob,
    headers: {
      'Content-Type': blob.type.split(';')[0],
      'X-Clip-Seconds': seconds.toFixed(1),
      'X-CSRFToken': pageCsrf(),
      Accept: 'application/json',
    },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok || typeof body.text !== 'string') throw new Error(body.error || 'Dictation did not work. Try again, or type your message.');
  return body.text;
}
