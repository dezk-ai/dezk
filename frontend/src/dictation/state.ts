/* Shared dictation/voice-mode state, policy toggles, wake enrollment lifecycle, and transcription helper. */
import {useSyncExternalStore} from 'react';
import {offerCommand} from '../chat-commands';
import {pageCsrf} from '../client';
import {
  noiseFilterLevel, primeSpeech, readAloudOffered, sendsDictation, setModeReading, setSendsDictation,
  setWakeWordEnabled, wakePhrase, wakeWordEnabled, type NoiseFilterLevel,
} from '../read-aloud';
import {terminateVadWorker} from '../vad-worker-client';
import {type WakeEnrollSession, type WakeSession, startWakeEnrollment, wakeWordSupported} from '../voice-wake';
import {WAKE_PHRASE} from '../wake-match';
import {REQUIRED_ENROLL_SAMPLES} from '../wake-templates';
import {closeVoiceCue, primeVoiceCue} from './cues';
import type {MicProcessingSettings} from './mic-level';

export const MAX_SECONDS = 120;
export const MIN_SECONDS = 0.4;
// The recorder types in order of preference; the host takes WebM and MP4.
export const TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'];
// Voice mode: the pause that ends a recording, the wait for speech, and the level that counts as speech (RMS).
export const PAUSE_MS = 1000, NO_SPEECH_MS = 30000;
// Send on release: the time to read the words, and to stop the send, before they go.
export const SEND_DELAY_MS = 1000;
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

export const dictationState = {
  enabled: false,
  wakeAllowed: true,
  mode: false,
  wakeActive: false,
  returnToWake: false,
  ended: '',
  ambientFloor: 0,
  noiseGateThreshold: 0,
  lastClipFloor: 0,
  micProcessing: null as MicProcessingSettings | null,
  activeWakeSession: null as WakeSession | null,
  activeEnrollSession: null as WakeEnrollSession | null,
  enrollStatus: '',
  enrollResumeWake: false,
};

let version = 0;
const listeners = new Set<() => void>();
export const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
export const notify = () => { version++; listeners.forEach(listener => listener()); };
export function useDictationStore() { return useSyncExternalStore(subscribe, () => version); }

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
  offerCommand('voice', (dictationState.enabled && voiceModeSupported()) || readAloudOffered());
}

export function stopEnrollSession(resumeWake: boolean, nextStatus = '') {
  const session = dictationState.activeEnrollSession;
  dictationState.activeEnrollSession = null;
  const shouldResume = resumeWake && dictationState.enrollResumeWake;
  dictationState.enrollResumeWake = false;
  dictationState.enrollStatus = nextStatus;
  if (session) session.cancel();
  if (shouldResume && dictationState.enabled && dictationState.wakeAllowed && wakeWordSupported()) {
    dictationState.wakeActive = true;
    dictationState.ended = nextStatus;
    setModeReading(true);
  } else if (nextStatus) {
    dictationState.ended = nextStatus;
  }
  notify();
}

export function cancelWakeTraining() {
  if (!dictationState.activeEnrollSession) return;
  stopEnrollSession(true, 'Wake-phrase training cancelled.');
}

export function beginWakeTraining(targetPhrase = wakePhrase()): {ok: true} | {ok: false; reason: string} {
  if (!dictationState.enabled) return {ok: false, reason: 'Dictation is off for your company. An administrator turns it on in Admin › Voice.'};
  if (!dictationState.wakeAllowed) return {ok: false, reason: 'Wake-word standby is off for your company. An administrator can allow it in Admin › Voice.'};
  if (!wakeWordSupported()) return {ok: false, reason: 'This browser cannot run local wake-phrase training.'};
  const clean = targetPhrase.trim();
  if (!clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase()) {
    return {ok: false, reason: `"${WAKE_PHRASE}" already uses the built-in neural wake model. Set a custom phrase first with /voice wake phrase <words>.`};
  }
  if (dictationState.activeEnrollSession) {
    dictationState.activeEnrollSession.cancel();
    dictationState.activeEnrollSession = null;
  }
  const resume = dictationState.wakeActive;
  // Tear down any active voice mode or wake monitor synchronously before starting enrollment so
  // the shared VAD worker is never owned by two sessions at once.
  if (dictationState.activeWakeSession) {
    dictationState.activeWakeSession.cancel(false);
    dictationState.activeWakeSession = null;
  }
  if (dictationState.mode) setVoiceMode(false);
  if (dictationState.wakeActive) setWakeStandby(false);
  dictationState.enrollResumeWake = resume;
  dictationState.enrollStatus = `Loading local model to train "${clean}"…`;
  dictationState.ended = '';
  notify();
  let session: WakeEnrollSession | null = null;
  session = startWakeEnrollment(clean, {
    onReady: () => {
      if (dictationState.activeEnrollSession !== session) return;
      dictationState.enrollStatus = `Say "${clean}" (1 of ${REQUIRED_ENROLL_SAMPLES})…`;
      notify();
    },
    onSample: (count, total) => {
      if (dictationState.activeEnrollSession !== session) return;
      if (count < total) {
        dictationState.enrollStatus = `Got ${count} of ${total} — say "${clean}" again…`;
        notify();
      }
    },
    onRetry: reason => {
      if (dictationState.activeEnrollSession !== session) return;
      dictationState.enrollStatus = `${reason} Say "${clean}" again…`;
      notify();
    },
    onDone: (savedPhrase, count) => {
      if (dictationState.activeEnrollSession !== session) return;
      dictationState.activeEnrollSession = null;
      const shouldResume = dictationState.enrollResumeWake;
      dictationState.enrollResumeWake = false;
      const doneText = `Trained "${savedPhrase}" (${count} samples saved locally).`;
      dictationState.enrollStatus = doneText;
      if (shouldResume && dictationState.enabled && dictationState.wakeAllowed && wakeWordSupported()) {
        dictationState.wakeActive = true;
        dictationState.ended = '';
        setModeReading(true);
      } else {
        dictationState.ended = doneText;
      }
      notify();
    },
    onEnded: reason => {
      if (dictationState.activeEnrollSession !== session) return;
      stopEnrollSession(false, reason || '');
    },
  });
  dictationState.activeEnrollSession = session;
  return {ok: true};
}

export function voiceMode() { return dictationState.mode || dictationState.wakeActive; }
export function wakeStandby() { return dictationState.wakeActive; }

export function shouldReturnToWakeStandby(): boolean {
  return (dictationState.returnToWake || wakeWordEnabled())
    && dictationState.enabled && dictationState.wakeAllowed && wakeWordSupported();
}

export function returnToWakeStandby(): boolean {
  if (!shouldReturnToWakeStandby()) return false;
  setWakeStandby(true, '', false);
  return dictationState.wakeActive;
}

/* Turn voice mode on or off; `why` is the notice that an automatic end shows. */
export function setVoiceMode(on: boolean, why = '') {
  if (on && dictationState.activeEnrollSession) stopEnrollSession(false);
  if (dictationState.mode === on) return;
  dictationState.mode = on;
  if (on) {
    dictationState.returnToWake = dictationState.wakeActive;
    if (dictationState.wakeActive) dictationState.wakeActive = false;
  } else {
    dictationState.returnToWake = false;
  }
  dictationState.ended = on ? '' : why;
  if (!on) {
    dictationState.ambientFloor = 0;
    dictationState.noiseGateThreshold = 0;
    dictationState.lastClipFloor = 0;
    dictationState.micProcessing = null;
  }
  if (!dictationState.mode && !dictationState.wakeActive) closeVoiceCue();
  setModeReading(dictationState.mode || dictationState.wakeActive);
  notify();
}

/* Turn always-on local wake-word standby on or off (ADR 0312). `persist` saves the member's opt-in preference. */
export function setWakeStandby(on: boolean, why = '', persist = false) {
  if (on && (!dictationState.enabled || !dictationState.wakeAllowed || !wakeWordSupported())) return;
  if (on && dictationState.activeEnrollSession) stopEnrollSession(false);
  if (persist) {
    setWakeWordEnabled(on);
    if (on && !sendsDictation()) setSendsDictation(true);
  }
  if (!on) dictationState.returnToWake = false;
  if (dictationState.wakeActive === on) {
    if (!on && why) { dictationState.ended = why; notify(); }
    return;
  }
  dictationState.wakeActive = on;
  if (on && dictationState.mode) {
    dictationState.mode = false;
    dictationState.returnToWake = false;
    dictationState.ambientFloor = 0;
    dictationState.noiseGateThreshold = 0;
    dictationState.lastClipFloor = 0;
  }
  dictationState.ended = on ? '' : why;
  if (on) { primeSpeech(); primeVoiceCue(); }
  else if (!dictationState.mode) closeVoiceCue();
  setModeReading(dictationState.mode || dictationState.wakeActive);
  notify();
}

/* The company's switch from the shell; the route checks it again. */
export function setDictation(on: boolean | undefined) {
  if (dictationState.enabled === !!on) return;
  dictationState.enabled = !!on;
  updateVoiceCommand();
  if (!dictationState.enabled) {
    dictationState.returnToWake = false;
    if (dictationState.activeEnrollSession) stopEnrollSession(false);
    setVoiceMode(false);
    if (dictationState.wakeActive) setWakeStandby(false, 'Wake-word standby is off: dictation was turned off for your company.');
  }
  notify();
}

/* ADR 0312: the company's wake-word policy from the shell; turning it off stops any active standby session at once. */
export function setWakeWordPolicy(on: boolean | undefined) {
  const next = on !== false;
  if (dictationState.wakeAllowed === next) return;
  dictationState.wakeAllowed = next;
  if (!dictationState.wakeAllowed) {
    dictationState.returnToWake = false;
    if (dictationState.activeEnrollSession) stopEnrollSession(false, 'Wake-word training stopped: disabled by your company.');
    if (dictationState.wakeActive) {
      setWakeStandby(false, 'Wake-word standby is off: disabled by your company.');
      terminateVadWorker();
    }
  }
  notify();
}

export async function transcribe(blob: Blob, seconds: number): Promise<string> {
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
