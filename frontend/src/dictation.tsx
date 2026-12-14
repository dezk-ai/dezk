/* ADR 0305 sections 1, 3 and 6: push-to-talk dictation in the composer.
 *
 * The member holds the microphone button (or holds Space on a desktop when no text field has focus), speaks for up to
 * 120 seconds, and releases. The browser records with MediaRecorder (WebM/Opus, or MP4/AAC where WebM is missing)
 * and sends the clip to the host route, which turns it into text with the company's own key. The text goes into the
 * composer for the member to read and edit; nothing is sent until the member presses Send.
 * A refused microphone or a failed transcription shows a plain message and keeps the typed text.
 * The button stops read-aloud before it records, so a spoken reply is never recorded into a dictation.
 *
 * Voice mode (`/voice`, owner 2026-12-06): the microphone listens without a press. A recording ends after a pause in
 * speech, its text goes into the composer for the member to check and send, the reply is read aloud, and then the
 * microphone listens again. A recording with no speech is never sent, and 30 seconds without speech end voice mode,
 * so the microphone does not stay open unattended. */
import {useEffect, useRef, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {CommandRefused, done, offerCommand, setCommandHandler} from './chat-commands';
import {pageCsrf} from './client';
import {NO_SPEECH_SECONDS, PAUSE_SECONDS, RATES, SEND_DELAYS, autoRead, chosenProviderVoice, chosenVoice, defaultProviderVoice, holdReading,
  interruptsReading, noSpeechSeconds, onReplyRead, pauseSeconds, primeSpeech, providerVoice, providerVoiceChoices, readAloudOffered, readRate,
  replayLastReply, sendDelaySeconds, sendsDictation, setAutoRead, setInterruptsReading, setModeReading,
  setNoSpeechSeconds, setPauseSeconds, setProviderVoiceChoice, setReadRate, setSendDelaySeconds, setSendsDictation, setWakePhrase, setWakeWordEnabled,
  stopReading, subscribeReadAloud, useInterruptsReading, useNoSpeechSeconds, usePauseSeconds, useSendDelaySeconds,
  useSendsDictation, useVoiceReadState, useWakePhrase, wakePhrase, wakeWordEnabled} from './read-aloud';
import {EARLY_PAUSE_MS, PREVIEW_INTERVAL_MS, formatLivePreview, looksCompleteUtterance} from './speech-endpoint';
import {type SpeechStreamSession, startSpeechStream, streamingDictationEnabled} from './speech-stream';
import {teardownAecOutput} from './voice-aec';
import {type BargeSession, type WorkerHandle, type WorkerOut, bargeInSupported, ensureVadWorker, ensureWakeModelLoaded,
  nextVadSessionId, startBargeMonitor, terminateVadWorker, vadWorkletUrl} from './voice-barge';
import {type WakeEnrollSession, type WakeSession, startWakeEnrollment, startWakeMonitor, wakeWordSupported} from './voice-wake';
import {MAX_WAKE_PHRASE_CHARS, WAKE_PHRASE, isValidWakePhrase, stripWakePrefix} from './wake-match';
import {REQUIRED_ENROLL_SAMPLES, clearWakeTemplates, hasWakeTemplates, subscribeWakeTemplates, wakeTemplateCount} from './wake-templates';

export const MAX_SECONDS = 120;
const MIN_SECONDS = 0.4;
// The recorder types in order of preference; the host takes WebM and MP4.
const TYPES = ['audio/webm;codecs=opus', 'audio/mp4', 'audio/webm'];

let enabled = false, wakeAllowed = true, version = 0;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const notify = () => { version++; listeners.forEach(listener => listener()); };
// Voice mode: the pause that ends a recording, the wait for speech, and the level that counts as speech (RMS).
export const PAUSE_MS = 1500, NO_SPEECH_MS = 30000;
// Send on release: the time to read the words, and to stop the send, before they go.
export const SEND_DELAY_MS = 2000;
const SPEECH_LEVEL = 0.02;
let mode = false, wakeActive = false, ended = '';
let activeWakeSession: WakeSession | null = null;
let activeEnrollSession: WakeEnrollSession | null = null;
let enrollStatus = '';
let enrollResumeWake = false;

function stopEnrollSession(resumeWake: boolean, nextStatus = '') {
  const session = activeEnrollSession;
  activeEnrollSession = null;
  const shouldResume = resumeWake && enrollResumeWake;
  enrollResumeWake = false;
  enrollStatus = nextStatus;
  if (session) session.cancel();
  if (shouldResume && enabled && wakeAllowed && wakeWordSupported()) {
    wakeActive = true;
    ended = nextStatus;
    setModeReading(true);
  } else if (nextStatus) {
    ended = nextStatus;
  }
  notify();
}

export function cancelWakeTraining() {
  if (!activeEnrollSession) return;
  stopEnrollSession(true, 'Wake-phrase training cancelled.');
}

export function beginWakeTraining(targetPhrase = wakePhrase()): {ok: true} | {ok: false; reason: string} {
  if (!enabled) return {ok: false, reason: 'Dictation is off for your company. An administrator turns it on in Admin › Voice.'};
  if (!wakeAllowed) return {ok: false, reason: 'Wake-word standby is off for your company. An administrator can allow it in Admin › Voice.'};
  if (!wakeWordSupported()) return {ok: false, reason: 'This browser cannot run local wake-phrase training.'};
  const clean = targetPhrase.trim();
  if (!clean || clean.toLowerCase() === WAKE_PHRASE.toLowerCase()) {
    return {ok: false, reason: `"${WAKE_PHRASE}" already uses the built-in neural wake model. Set a custom phrase first with /voice wake phrase <words>.`};
  }
  if (activeEnrollSession) {
    activeEnrollSession.cancel();
    activeEnrollSession = null;
  }
  const resume = wakeActive;
  // Tear down any active voice mode or wake monitor synchronously before starting enrollment so
  // the shared VAD worker is never owned by two sessions at once.
  if (activeWakeSession) {
    activeWakeSession.cancel(false);
    activeWakeSession = null;
  }
  if (mode) setVoiceMode(false);
  if (wakeActive) setWakeStandby(false);
  enrollResumeWake = resume;
  enrollStatus = `Loading local model to train "${clean}"…`;
  ended = '';
  notify();
  let session: WakeEnrollSession | null = null;
  session = startWakeEnrollment(clean, {
    onReady: () => {
      if (activeEnrollSession !== session) return;
      enrollStatus = `Say "${clean}" (1 of ${REQUIRED_ENROLL_SAMPLES})…`;
      notify();
    },
    onSample: (count, total) => {
      if (activeEnrollSession !== session) return;
      if (count < total) {
        enrollStatus = `Got ${count} of ${total} — say "${clean}" again…`;
        notify();
      }
    },
    onRetry: reason => {
      if (activeEnrollSession !== session) return;
      enrollStatus = `${reason} Say "${clean}" again…`;
      notify();
    },
    onDone: (savedPhrase, count) => {
      if (activeEnrollSession !== session) return;
      activeEnrollSession = null;
      const shouldResume = enrollResumeWake;
      enrollResumeWake = false;
      const doneText = `Trained "${savedPhrase}" (${count} samples saved locally).`;
      enrollStatus = doneText;
      if (shouldResume && enabled && wakeAllowed && wakeWordSupported()) {
        wakeActive = true;
        ended = '';
        setModeReading(true);
      } else {
        ended = doneText;
      }
      notify();
    },
    onEnded: reason => {
      if (activeEnrollSession !== session) return;
      stopEnrollSession(false, reason || '');
    },
  });
  activeEnrollSession = session;
  return {ok: true};
}
export function voiceMode() { return mode || wakeActive; }
export function wakeStandby() { return wakeActive; }
/* The cue's audio context. Safari (and every browser on iOS) starts or resumes a context only during a tap or key
 * press, and an automatic send has none. So the gesture that turns voice mode on unlocks one context, each cue reuses
 * it, and voice mode off closes it: no audio resources stay open while voice mode is off. */
let cueContext: AudioContext | null = null;
function cueAudio(): AudioContext | null {
  if (cueContext) return cueContext;
  if (typeof window === 'undefined' || typeof window.AudioContext === 'undefined') return null;
  try { cueContext = new window.AudioContext(); } catch { return null; }
  return cueContext;
}
/* Call in the gesture that turns voice mode on. */
function primeVoiceCue() {
  const context = cueAudio();
  if (context?.state === 'suspended' && typeof context.resume === 'function') void context.resume().catch(() => undefined);
}
function closeVoiceCue() {
  const context = cueContext;
  cueContext = null;
  void context?.close?.().catch(() => undefined);
}
/* Play a short, soft synthesized "dink" to acknowledge that a prompt was sent while voice mode is active.
 * It never throws if audio is unavailable. */
export function playVoiceSendCue() {
  const context = cueAudio();
  if (!context) return;
  if (typeof context.createOscillator !== 'function' || typeof context.createGain !== 'function' || !context.destination) return;
  let closed = false, guard = 0;
  let fundamental: OscillatorNode | null = null, harmonic: OscillatorNode | null = null;
  let fundamentalGain: GainNode | null = null, harmonicGain: GainNode | null = null;
  const finish = () => {
    if (closed) return;
    closed = true;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try { fundamental?.disconnect(); harmonic?.disconnect(); fundamentalGain?.disconnect(); harmonicGain?.disconnect(); }
    catch { /* ignore */ }
  };
  const schedule = () => {
    if (closed) return;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try {
      const now = context.currentTime || 0;
      // Crisp percussive B5 fundamental with a quiet, fast-decaying octave shimmer.
      fundamental = context.createOscillator();
      fundamentalGain = context.createGain();
      fundamental.type = 'sine';
      fundamental.frequency.setValueAtTime(987.77, now);
      fundamentalGain.gain.setValueAtTime(0.0001, now);
      fundamentalGain.gain.linearRampToValueAtTime(0.14, now + 0.006);
      fundamentalGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.14);
      fundamental.connect(fundamentalGain);
      fundamentalGain.connect(context.destination);

      harmonic = context.createOscillator();
      harmonicGain = context.createGain();
      harmonic.type = 'sine';
      harmonic.frequency.setValueAtTime(1975.53, now);
      harmonicGain.gain.setValueAtTime(0.0001, now);
      harmonicGain.gain.linearRampToValueAtTime(0.03, now + 0.004);
      harmonicGain.gain.exponentialRampToValueAtTime(0.0001, now + 0.065);
      harmonic.connect(harmonicGain);
      harmonicGain.connect(context.destination);

      fundamental.onended = finish;
      fundamental.start(now);
      fundamental.stop(now + 0.15);
      harmonic.start(now);
      harmonic.stop(now + 0.075);
      guard = window.setTimeout(finish, 350);
    } catch {
      finish();
    }
  };
  if (context.state === 'suspended' && typeof context.resume === 'function') {
    guard = window.setTimeout(finish, 350);
    void context.resume().then(schedule, finish);
  } else {
    schedule();
  }
}
/* Play a short rising two-tone wake acknowledgment cue when the wake phrase confirms (ADR 0312). */
export function playVoiceWakeCue() {
  const context = cueAudio();
  if (!context) return;
  if (typeof context.createOscillator !== 'function' || typeof context.createGain !== 'function' || !context.destination) return;
  let closed = false, guard = 0;
  let osc1: OscillatorNode | null = null, osc2: OscillatorNode | null = null;
  let gain1: GainNode | null = null, gain2: GainNode | null = null;
  const finish = () => {
    if (closed) return;
    closed = true;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try { osc1?.disconnect(); osc2?.disconnect(); gain1?.disconnect(); gain2?.disconnect(); } catch { /* ignore */ }
  };
  const schedule = () => {
    if (closed) return;
    if (guard) { window.clearTimeout(guard); guard = 0; }
    try {
      const now = context.currentTime || 0;
      osc1 = context.createOscillator(); gain1 = context.createGain();
      osc1.type = 'sine'; osc1.frequency.setValueAtTime(587.33, now); // D5
      gain1.gain.setValueAtTime(0.0001, now);
      gain1.gain.linearRampToValueAtTime(0.12, now + 0.008);
      gain1.gain.exponentialRampToValueAtTime(0.0001, now + 0.11);
      osc1.connect(gain1); gain1.connect(context.destination);

      osc2 = context.createOscillator(); gain2 = context.createGain();
      osc2.type = 'sine'; osc2.frequency.setValueAtTime(880.0, now + 0.075); // A5
      gain2.gain.setValueAtTime(0.0001, now + 0.075);
      gain2.gain.linearRampToValueAtTime(0.14, now + 0.085);
      gain2.gain.exponentialRampToValueAtTime(0.0001, now + 0.21);
      osc2.connect(gain2); gain2.connect(context.destination);

      osc2.onended = finish;
      osc1.start(now); osc1.stop(now + 0.12);
      osc2.start(now + 0.075); osc2.stop(now + 0.22);
      guard = window.setTimeout(finish, 400);
    } catch { finish(); }
  };
  if (context.state === 'suspended' && typeof context.resume === 'function') {
    guard = window.setTimeout(finish, 400);
    void context.resume().then(schedule, finish);
  } else {
    schedule();
  }
}
/* Turn voice mode on or off; `why` is the notice that an automatic end shows. */
export function setVoiceMode(on: boolean, why = '') {
  if (on && activeEnrollSession) stopEnrollSession(false);
  if (mode === on) return;
  mode = on;
  if (on && wakeActive) wakeActive = false;
  ended = on ? '' : why;
  if (!mode && !wakeActive) closeVoiceCue();
  setModeReading(mode || wakeActive);
  notify();
}
/* Turn always-on local wake-word standby on or off (ADR 0312). `persist` saves the member's opt-in preference. */
export function setWakeStandby(on: boolean, why = '', persist = false) {
  if (on && (!enabled || !wakeAllowed || !wakeWordSupported())) return;
  if (on && activeEnrollSession) stopEnrollSession(false);
  if (persist) setWakeWordEnabled(on);
  if (wakeActive === on) {
    if (!on && why) { ended = why; notify(); }
    return;
  }
  wakeActive = on;
  if (on && mode) mode = false;
  ended = on ? '' : why;
  if (on) { primeSpeech(); primeVoiceCue(); }
  else if (!mode) closeVoiceCue();
  setModeReading(mode || wakeActive);
  notify();
}
function formatDuration(seconds: number): string {
  if (seconds >= 60 && seconds % 60 === 0) {
    const minutes = seconds / 60;
    return `${minutes} ${minutes === 1 ? 'minute' : 'minutes'}`;
  }
  return `${seconds} ${seconds === 1 ? 'second' : 'seconds'}`;
}
function parseDuration(raw: string): number {
  const clean = raw.trim().toLowerCase();
  if (/^\d+(?:\.\d+)?m$/.test(clean)) return Number(clean.slice(0, -1)) * 60;
  if (/^\d+(?:\.\d+)?s?$/.test(clean)) return Number(clean.replace(/s$/, ''));
  return Number.NaN;
}
function parseToggle(raw: string | undefined, current: boolean, usage: string): boolean {
  if (raw === undefined) return !current;
  if (raw === 'on') return true;
  if (raw === 'off') return false;
  throw new CommandRefused(usage);
}
function updateVoiceCommand() {
  offerCommand('voice', (enabled && voiceModeSupported()) || readAloudOffered());
}
subscribeReadAloud(updateVoiceCommand);
updateVoiceCommand();

setCommandHandler('voice', async (argument = '') => {
  const rawParts = argument.trim().split(/\s+/).filter(Boolean);
  const parts = rawParts.map(item => item.toLowerCase());
  const sub = parts[0] || '';
  if (!sub) {
    if (mode) { setVoiceMode(false); return 'Voice mode is off.'; }
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!voiceModeSupported()) throw new CommandRefused('This browser cannot listen for a pause. Hold Talk to dictate instead.');
    setVoiceMode(true);
    // A phone speaks only after a tap; the command's Enter is one.
    primeSpeech(); primeVoiceCue();
    return 'Voice mode is on. Speak, then pause: your words go into the message box. Type /voice to turn it off.';
  }
  if (sub === 'on') {
    if (mode) return 'Voice mode is already on.';
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!voiceModeSupported()) throw new CommandRefused('This browser cannot listen for a pause. Hold Talk to dictate instead.');
    setVoiceMode(true);
    primeSpeech(); primeVoiceCue();
    return done('Voice mode is on. Speak, then pause: your words go into the message box. Type /voice off to turn it off.');
  }
  if (sub === 'off') {
    if (!mode && !wakeActive) return 'Voice mode is already off.';
    if (mode) setVoiceMode(false);
    if (wakeActive) setWakeStandby(false, '', true);
    return done('Voice mode is off.');
  }
  if (sub === 'wake' || sub === 'wake-word' || sub === 'standby') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!wakeAllowed) throw new CommandRefused('Wake-word standby is off for your company. An administrator can allow it in Admin › Voice.');
    if (!wakeWordSupported()) throw new CommandRefused('This browser cannot run local wake-word standby. Hold Talk to dictate instead.');
    if (parts[1] === 'phrase' || parts[1] === 'word') {
      const phraseArg = rawParts.slice(2).join(' ').trim();
      if (!phraseArg) {
        return `Wake phrase is "${wakePhrase()}". Type /voice wake phrase <words> to change it, or /voice wake phrase reset.`;
      }
      if (phraseArg.toLowerCase() === 'reset' || phraseArg.toLowerCase() === 'default') {
        setWakePhrase('');
        return done(`Wake phrase reset to "${WAKE_PHRASE}".`);
      }
      if (!isValidWakePhrase(phraseArg)) {
        throw new CommandRefused('Choose a wake phrase of 3 to 40 letters or numbers (for example, "Hey Computer").');
      }
      const saved = setWakePhrase(phraseArg);
      return done(`Wake phrase set to "${saved}".`);
    }
    if (parts[1] === 'train' || parts[1] === 'enroll') {
      const action = parts[2] || '';
      if (action === 'cancel' || action === 'stop') {
        if (!activeEnrollSession) return 'Wake-phrase training is not running.';
        cancelWakeTraining();
        return done('Wake-phrase training cancelled.');
      }
      if (action === 'clear' || action === 'reset') {
        const phraseNow = wakePhrase();
        clearWakeTemplates(phraseNow);
        return done(`Cleared local wake-phrase training for "${phraseNow}".`);
      }
      if (parts.length > 2) throw new CommandRefused('Use /voice wake train, /voice wake train clear, or /voice wake train cancel.');
      const phraseNow = wakePhrase();
      const started = beginWakeTraining(phraseNow);
      if (!started.ok) throw new CommandRefused(started.reason);
      return `Say "${phraseNow}" ${REQUIRED_ENROLL_SAMPLES} times to train local wake detection. Type /voice wake train cancel to stop.`;
    }
    if (parts.length > 2) throw new CommandRefused('Use /voice wake on, /voice wake off, /voice wake phrase <words>, or /voice wake train.');
    const next = parseToggle(parts[1], wakeActive, 'Use /voice wake on, /voice wake off, /voice wake phrase <words>, or /voice wake train.');
    setWakeStandby(next, '', true);
    return done(next
      ? `Wake-word standby is on. Say "${wakePhrase()}" to speak a message. Type /voice wake off to turn it off.`
      : 'Wake-word standby is off.');
  }
  if (sub === 'read' || sub === 'readback' || sub === 'read-back' || sub === 'auto') {
    if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
    if (parts.length > 2) throw new CommandRefused('Use /voice read on or /voice read off.');
    const next = parseToggle(parts[1], autoRead(), 'Use /voice read on or /voice read off.');
    setAutoRead(next);
    if (next && (mode || wakeActive)) setModeReading(true);
    return done(next ? 'Read-back is on. Replies will be read aloud.' : 'Read-back is off. Replies will not be read aloud.');
  }
  if (sub === 'interrupt' || sub === 'barge' || sub === 'barge-in') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (parts.length > 2) throw new CommandRefused('Use /voice interrupt on or /voice interrupt off.');
    const next = parseToggle(parts[1], interruptsReading(), 'Use /voice interrupt on or /voice interrupt off.');
    setInterruptsReading(next);
    return done(next
      ? 'Talk-back interruption is on. Speaking in voice mode stops the active reply and records your message.'
      : 'Talk-back interruption is off. Voice mode waits until the reply finishes.');
  }
  if (sub === 'stop' || sub === 'mute' || sub === 'quiet') {
    stopReading(true);
    return done('Stopped reading aloud.');
  }
  if (sub === 'replay' || sub === 'repeat') {
    if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
    if (!replayLastReply()) throw new CommandRefused('There is no completed reply in this conversation to read aloud.');
    return 'Reading the latest reply aloud.';
  }
  if (sub === 'send' || sub === 'autosend' || sub === 'auto-send') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (parts.length > 2) throw new CommandRefused('Use /voice send on or /voice send off.');
    const next = parseToggle(parts[1], sendsDictation(), 'Use /voice send on or /voice send off.');
    setSendsDictation(next);
    return done(next
      ? `Auto-send is on (sends after ${sendDelaySeconds()} s).`
      : 'Auto-send is off. Dictated text stays in the message box.');
  }
  if (sub === 'speed' || sub === 'rate') {
    if (!readAloudOffered()) throw new CommandRefused('Read-aloud is off for your company or browser.');
    if (!parts[1]) {
      const current = readRate();
      return `Read-back speed is ${current === 1 ? 'Normal (1×)' : `${current}×`}. Choices: ${RATES.join(', ')}.`;
    }
    const current = readRate();
    let next: number;
    if (parts.length > 2) next = Number.NaN;
    else if (parts[1] === 'normal') next = 1;
    else if (parts[1] === 'faster') next = RATES[Math.min(RATES.length - 1, Math.max(0, RATES.indexOf(current)) + 1)];
    else if (parts[1] === 'slower') next = RATES[Math.max(0, RATES.indexOf(current) - 1)];
    else next = Number(parts[1].replace(/[x×]$/, ''));
    if (!RATES.includes(next)) throw new CommandRefused(`Choose a speed from ${RATES.join(', ')}, or faster / slower.`);
    setReadRate(next);
    return done(`Read-back speed set to ${next === 1 ? 'Normal (1×)' : `${next}×`}.`);
  }
  if (sub === 'timeout' || sub === 'cancel' || sub === 'idle') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!parts[1]) return `Voice mode idle timeout is ${formatDuration(noSpeechSeconds())}. Choices: ${NO_SPEECH_SECONDS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!NO_SPEECH_SECONDS.includes(next)) throw new CommandRefused(`Choose an idle timeout from ${NO_SPEECH_SECONDS.join(', ')} seconds.`);
    setNoSpeechSeconds(next);
    return done(`Voice mode idle timeout set to ${formatDuration(next)}.`);
  }
  if (sub === 'delay' || sub === 'send-delay') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!parts[1]) return `Auto-send delay is ${formatDuration(sendDelaySeconds())}. Choices: ${SEND_DELAYS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!SEND_DELAYS.includes(next)) throw new CommandRefused(`Choose an auto-send delay from ${SEND_DELAYS.join(', ')} seconds.`);
    setSendDelaySeconds(next);
    return done(`Auto-send delay set to ${formatDuration(next)}.`);
  }
  if (sub === 'pause') {
    if (!enabled) throw new CommandRefused('Dictation is off for your company. An administrator turns it on in Admin › Voice.');
    if (!parts[1]) return `End-of-speech pause is ${formatDuration(pauseSeconds())}. Choices: ${PAUSE_SECONDS.join(', ')} seconds.`;
    const next = parts.length > 2 ? Number.NaN : parseDuration(parts[1]);
    if (!PAUSE_SECONDS.includes(next)) throw new CommandRefused(`Choose a pause from ${PAUSE_SECONDS.join(', ')} seconds.`);
    setPauseSeconds(next);
    return done(`End-of-speech pause set to ${formatDuration(next)}.`);
  }
  if (sub === 'style') {
    if (!providerVoice()) throw new CommandRefused('Voice styles are available when Company voice is enabled. For browser voices, choose a voice in Account › Read aloud.');
    const choices = providerVoiceChoices();
    const def = defaultProviderVoice();
    const raw = (parts[1] || '').trim().toLowerCase();
    if (choices.length <= 1) {
      if (raw) throw new CommandRefused(`Your company's voice service only offers "${chosenProviderVoice() || def || 'the configured voice'}".`);
      return `Company voice is ${chosenProviderVoice() || def || 'configured by your company'}.`;
    }
    if (!raw) {
      return `Voice style is ${chosenProviderVoice()} (default: ${def}). Choices: ${choices.join(', ')}. Type /voice style <name> or /voice style default.`;
    }
    if (parts.length > 2) throw new CommandRefused(`Use /voice style <name> or /voice style default. Choices: ${choices.join(', ')}.`);
    if (raw === 'default' || raw === 'reset') {
      setProviderVoiceChoice('');
      return done(`Voice style reset to company default (${def || choices[0]}).`);
    }
    const match = choices.find(item => item.toLowerCase() === raw);
    if (!match) throw new CommandRefused(`Unknown voice style "${parts[1]}". Choices: ${choices.join(', ')}, or default.`);
    setProviderVoiceChoice(match);
    return done(`Voice style set to ${match}.`);
  }
  if (sub === 'status') {
    const items: string[] = [];
    if (enabled) items.push(`Voice mode: ${mode ? 'on' : 'off'}`);
    if (readAloudOffered()) {
      const rate = readRate();
      const activeStyle = chosenProviderVoice();
      const source = providerVoice() ? (activeStyle ? `company voice: ${activeStyle}` : 'company voice') : (chosenVoice()?.name || 'browser voice');
      items.push(`Read-back: ${autoRead() ? 'on' : 'off'} (${rate === 1 ? '1×' : `${rate}×`}, ${source})`);
    } else {
      items.push('Read-back: unavailable');
    }
    if (enabled) {
      const phraseNow = wakePhrase();
      const trained = hasWakeTemplates(phraseNow);
      let wakeSummary = wakeAllowed ? (wakeActive ? `on ("${phraseNow}")` : `off ("${phraseNow}")`) : 'disabled by company';
      if (wakeActive && activeWakeSession) {
        const d = activeWakeSession.diagnostics();
        const engineLabel = d.engine === 'hey_dezk' ? 'neural' : d.engine === 'custom' ? `trained (${wakeTemplateCount(phraseNow)} samples)` : 'local ASR';
        const detail = [engineLabel, `audio ${d.audioState}`, `${d.frames} frames`, `VAD ${d.maxProb.toFixed(2)}`];
        if (d.lastScore > 0) detail.push(`score ${d.lastScore.toFixed(2)}`);
        if (d.lastHeard) detail.push(`last heard "${d.lastHeard}"`);
        if (d.lastError) detail.push(`error: ${d.lastError}`);
        wakeSummary = `on ("${phraseNow}", ${detail.join(', ')})`;
      } else if (wakeAllowed && trained) {
        wakeSummary = `off ("${phraseNow}", trained ${wakeTemplateCount(phraseNow)} samples)`;
      }
      items.push(`Wake word: ${wakeSummary}`);
      items.push(`Interrupt: ${interruptsReading() ? 'on' : 'off'}`);
      items.push(`Auto-send: ${sendsDictation() ? `on (${sendDelaySeconds()} s)` : 'off'}`);
      items.push(`Pause: ${pauseSeconds()} s · Idle timeout: ${formatDuration(noSpeechSeconds())}`);
    }
    return items.join(' · ');
  }
  if (sub === 'help') {
    return 'Voice commands: /voice [on|off], /voice style [<name>|default], /voice wake [on|off|phrase <words>|train [clear|cancel]], /voice read [on|off], /voice interrupt [on|off], /voice stop, /voice replay, /voice send [on|off], /voice speed <rate|faster|slower>, /voice pause <sec>, /voice delay <sec>, /voice timeout <sec>, /voice status.';
  }
  throw new CommandRefused('Unknown /voice option. Try: on, off, style, wake on|off, read on|off, interrupt on|off, stop, replay, send on|off, speed, pause, delay, timeout, or status.');
});

/* Whether this browser can record a clip at all. */
export function dictationSupported() {
  return typeof window !== 'undefined' && typeof window.MediaRecorder !== 'undefined' && !!navigator.mediaDevices?.getUserMedia
    && TYPES.some(type => MediaRecorder.isTypeSupported(type));
}

/* Whether this browser can also measure the microphone level, which voice mode needs to hear a pause. */
export function voiceModeSupported() { return dictationSupported() && typeof window.AudioContext !== 'undefined'; }

/* The company's switch from the shell; the route checks it again. */
export function setDictation(on: boolean | undefined) {
  if (enabled === !!on) return;
  enabled = !!on;
  updateVoiceCommand();
  if (!enabled) {
    if (activeEnrollSession) stopEnrollSession(false);
    setVoiceMode(false);
    if (wakeActive) setWakeStandby(false, 'Wake-word standby is off: dictation was turned off for your company.');
  }
  notify();
}
/* ADR 0312: the company's wake-word policy from the shell; turning it off stops any active standby session at once. */
export function setWakeWordPolicy(on: boolean | undefined) {
  const next = on !== false;
  if (wakeAllowed === next) return;
  wakeAllowed = next;
  if (!wakeAllowed) {
    if (activeEnrollSession) stopEnrollSession(false, 'Wake-word training stopped: disabled by your company.');
    if (wakeActive) {
      setWakeStandby(false, 'Wake-word standby is off: disabled by your company.');
      terminateVadWorker();
    }
  }
  notify();
}

type State = {phase: 'idle'} | {phase: 'recording'; seconds: number; preview?: string; live?: boolean} | {phase: 'sending'}
  | {phase: 'notice'; text: string; error: boolean} | {phase: 'pending'; text: string; seconds: number};

async function transcribe(blob: Blob, seconds: number): Promise<string> {
  const response = await fetch('/api/speech/transcribe', {method: 'POST', credentials: 'same-origin', body: blob,
    headers: {'Content-Type': blob.type.split(';')[0], 'X-Clip-Seconds': seconds.toFixed(1), 'X-CSRFToken': pageCsrf(),
      Accept: 'application/json'}});
  const body = await response.json().catch(() => ({}));
  if (!response.ok || typeof body.text !== 'string') throw new Error(body.error || 'Dictation did not work. Try again, or type your message.');
  return body.text;
}

/* The microphone button beside Send. `onText` adds the transcript to the composer. `draft` names the draft that
 * the composer shows: when it changes (another conversation), a recording stops and its text is dropped. `text` is
 * the message box text, `attached` its files, and `onSend` sends it: with send on release, words that went into an
 * empty box are sent after SEND_DELAY_MS, unless the member changes the text or the files, selects Edit, turns the
 * choice off, or dictation goes away first. */
export function MicButton({disabled, draft, onText, text, attached, onSend, turnRunning = false, onInterrupt, onWarmup}: {
  disabled: boolean; draft: number; onText: (text: string) => void; text: string; attached: unknown;
  onSend: () => void; turnRunning?: boolean; onInterrupt?: () => void; onWarmup?: () => void;
}) {
  useSyncExternalStore(subscribe, () => version);
  const [state, setState] = useState<State>({phase: 'idle'});
  const recorder = useRef<MediaRecorder | null>(null), started = useRef(0), timer = useRef(0), held = useRef(false);
  // Voice mode: whether the microphone may listen now, the level meter of the open recording, and barge-in monitor.
  const armed = useRef(false), skipInitialArm = useRef(false);
  const meter = useRef<{context: AudioContext; poll: number; cleanup?: () => void} | null>(null);
  const barge = useRef<BargeSession | null>(null);
  const wake = useRef<WakeSession | null>(null);
  const [wakeLoading, setWakeLoading] = useState(false);
  const [wakeSuspended, setWakeSuspended] = useState(false);
  // Whether the open recording is voice mode's own, and whether its audio is dropped (voice mode turned off).
  const listening = useRef(false), drop = useRef(false);
  const shown = useRef(draft), origin = useRef(draft);
  // Each press has its own number; only the newest press may open a recorder or end the hold on read-aloud.
  const press = useRef(0);
  // The send on release that waits: its timer, and the box text now.
  const waiting = useRef(0), box = useRef(text);
  box.current = text;
  const sends = useSendsDictation();
  const interrupt = useInterruptsReading();
  const voiceRead = useVoiceReadState();
  const activePhrase = useWakePhrase();
  // The newest render's send, interrupt, warmup and box: callbacks act on the latest state, never an older copy.
  const latest = useRef({onSend, disabled, onInterrupt, onWarmup});
  latest.current = {onSend, disabled, onInterrupt, onWarmup};
  shown.current = draft;
  const available = enabled && dictationSupported();

  function cancelBarge() {
    if (!barge.current) return;
    // cancel() calls neither onClip nor onEnded: an open barge-in capture resets its own state here.
    const wasCapturing = barge.current.isCapturing();
    barge.current.cancel();
    barge.current = null;
    if (!wasCapturing) return;
    listening.current = false; drop.current = false;
    holdReading(false);
    setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  }

  function cancelWake(terminate = false) {
    if (!wake.current) { if (terminate && !mode) terminateVadWorker(); return; }
    const wasCapturing = wake.current.isCapturing();
    const session = wake.current;
    wake.current = null;
    if (activeWakeSession === session) activeWakeSession = null;
    session.cancel(terminate);
    setWakeLoading(false);
    setWakeSuspended(false);
    if (!wasCapturing) return;
    listening.current = false; drop.current = false;
    holdReading(false);
    setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  }

  function deliverTranscript(raw: string, auto: boolean, stripWake = false, fromWake = false) {
    // A transcript belongs to the draft it was spoken in; after a switch it is dropped.
    if (origin.current !== shown.current) { setState({phase: 'idle'}); return; }
    const transcript = stripWake ? stripWakePrefix(raw, wakePhrase()) : raw.trim();
    if (transcript) {
      const empty = !box.current.trim();
      const autoSend = empty && sendsDictation() && !commandShaped(transcript);
      onText(transcript);
      // Only enter active follow-up voice mode when the wake prompt will auto-send; otherwise keep standby
      // active so a manual-send or command-shaped transcript never leaves voice mode waiting without a timer.
      if (fromWake && autoSend && wakeActive && !mode && voiceModeSupported()) {
        skipInitialArm.current = true;
        setVoiceMode(true);
      }
      // Only words that went into an empty box send themselves; added to typed text, they wait for Send.
      // Words that read as a command wait for Send: the host reads a command in an ordinary message too.
      if (autoSend) wait(transcript); else setState({phase: 'idle'});
    } else if (stripWake) {
      setState({phase: 'idle'});
    } else {
      setState({phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'});
      // Voice mode listens again for the words it did not hear.
      if (auto) armed.current = true;
    }
  }

  function submitClip(blob: Blob, seconds: number, auto: boolean, stripWake = false, fromWake = false) {
    setState({phase: 'sending'});
    transcribe(blob, Math.min(seconds, MAX_SECONDS))
      .then(raw => deliverTranscript(raw, auto, stripWake, fromWake))
      .catch(error => setState(origin.current !== shown.current ? {phase: 'idle'}
        : {phase: 'notice', error: true, text: error instanceof Error ? error.message : String(error)}));
  }

  async function start(auto = false) {
    if (recorder.current || barge.current?.isCapturing() || wake.current?.isCapturing() || disabled || state.phase === 'sending') return;
    cancelBarge();
    cancelWake(false);
    // A new recording stops a send that waits: its words stay in the box, and the new words join them for Send.
    stopWaiting();
    const mine = ++press.current;
    held.current = true;
    listening.current = auto; drop.current = false; ended = '';
    origin.current = shown.current;
    stopReading();
    holdReading(true);
    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true}}); }
    catch {
      if (press.current !== mine) return;
      held.current = false;
      holdReading(false);
      setState({phase: 'notice', error: true, text: 'The microphone is blocked. Allow it in your browser settings, or type your message.'});
      if (auto) setVoiceMode(false);
      return;
    }
    // A newer press took over, or this press ended before the microphone opened, or voice mode ended or the page went
    // to the background while the browser asked: its stream closes at once.
    if (press.current !== mine || !held.current || recorder.current || (auto && (!mode || document.hidden))) {
      stream.getTracks().forEach(track => track.stop());
      if (press.current === mine && !recorder.current) holdReading(false);
      return;
    }
    // Voice mode measures the level before it records; without a meter it closes the microphone and ends.
    // Manual dictation only opens an AudioContext when streaming dictation is offered by the company.
    let context: AudioContext | null = null, analyser: AnalyserNode | null = null, mediaSource: MediaStreamAudioSourceNode | null = null;
    if (auto) {
      try {
        context = new AudioContext(); analyser = context.createAnalyser();
        if (context.state === 'suspended') void context.resume().catch(() => {});
        mediaSource = context.createMediaStreamSource(stream);
        mediaSource.connect(analyser);
      } catch {
        stream.getTracks().forEach(track => track.stop());
        void context?.close().catch(() => {});
        if (press.current === mine) holdReading(false);
        held.current = false; listening.current = false;
        setVoiceMode(false, 'Voice mode is off: this browser could not measure the microphone. Hold Talk to dictate.');
        return;
      }
    } else if (streamingDictationEnabled() && bargeInSupported()) {
      try {
        context = new AudioContext();
        if (context.state === 'suspended') void context.resume().catch(() => {});
        mediaSource = context.createMediaStreamSource(stream);
      } catch {
        void context?.close().catch(() => {});
        context = null; mediaSource = null;
      }
    }
    // A recorder that cannot be made or started closes the microphone and its meter, and says so.
    const failed = () => {
      stream.getTracks().forEach(track => track.stop());
      void context?.close().catch(() => {});
      recorder.current = null; held.current = false; listening.current = false;
      if (press.current === mine) holdReading(false);
      const text = 'The microphone could not start recording. Try again, or type your message.';
      if (auto) setVoiceMode(false, 'Voice mode is off: ' + text.charAt(0).toLowerCase() + text.slice(1));
      else setState({phase: 'notice', error: true, text});
    };
    const type = TYPES.find(item => MediaRecorder.isTypeSupported(item))!;
    let media: MediaRecorder;
    try { media = new MediaRecorder(stream, {mimeType: type}); }
    catch { failed(); return; }
    const parts: Blob[] = [];
    media.ondataavailable = event => { if (event.data.size) parts.push(event.data); };
    let heard = !auto;
    let loud = 0;
    let speechStream: SpeechStreamSession | null = null;
    let streamHasText = false;
    let captureWorklet: AudioWorkletNode | null = null;
    let captureGain: GainNode | null = null;
    let previewWorker: WorkerHandle | null = null;
    let streamPreRoll: Float32Array[] = [];
    let streamClosed = false;
    const cleanupStream = () => {
      streamClosed = true;
      streamPreRoll = [];
      if (captureWorklet) {
        try { captureWorklet.port.postMessage({type: 'stop'}); captureWorklet.port.onmessage = null; captureWorklet.disconnect(); } catch { /* ignore */ }
        captureWorklet = null;
      }
      if (captureGain) {
        try { captureGain.disconnect(); } catch { /* ignore */ }
        captureGain = null;
      }
      if (!auto && context) {
        const ctx = context; context = null;
        void ctx.close().catch(() => {});
      }
    };
    const openLiveStream = () => {
      if (streamClosed || speechStream || !streamingDictationEnabled()) return;
      const session = startSpeechStream({
        onReady: () => {
          if (streamClosed || recorder.current !== media) return;
          setState(current => current.phase === 'recording' ? {...current, live: true} : current);
        },
        onText: preview => {
          if (streamClosed || recorder.current !== media) return;
          streamHasText = true;
          setState(current => current.phase === 'recording' ? {...current, preview, live: true} : current);
        },
        onSegmentComplete: fullText => {
          if (streamClosed || recorder.current !== media) return;
          streamHasText = true;
          if (auto && heard && Date.now() - loud >= EARLY_PAUSE_MS && looksCompleteUtterance(fullText)) stop();
        },
        onError: () => {
          if (streamClosed || recorder.current !== media) return;
          streamHasText = false;
          setState(current => current.phase === 'recording' ? {...current, live: false} : current);
        },
      });
      if (!session) return;
      speechStream = session;
      for (const frame of streamPreRoll) session.sendAudio(frame);
      streamPreRoll = [];
    };
    media.onstop = () => {
      const activeStream = speechStream;
      speechStream = null;
      cleanupStream();
      stream.getTracks().forEach(track => track.stop());
      closeMeter();
      if (press.current === mine) holdReading(false);
      const seconds = (Date.now() - started.current) / 1000;
      recorder.current = null;
      // The member moved to another draft while recording, or turned voice mode off: nothing is sent.
      listening.current = false;
      if (origin.current !== shown.current || drop.current) {
        activeStream?.close();
        drop.current = false; setState({phase: 'idle'}); return;
      }
      // Voice mode sends no recording without speech; the configured idle timeout ends voice mode.
      if (!heard) {
        activeStream?.close();
        setState({phase: 'idle'});
        const timeoutSeconds = noSpeechSeconds();
        if (mode && seconds * 1000 >= timeoutSeconds * 1000 - 250) {
          if (wakeWordEnabled() && wakeAllowed && wakeWordSupported()) {
            setVoiceMode(false);
            setWakeStandby(true, '', false);
          } else {
            setVoiceMode(false, `Voice mode is off: no speech for ${formatDuration(timeoutSeconds)}.`);
          }
        }
        return;
      }
      if (seconds < MIN_SECONDS) {
        activeStream?.close();
        setState({phase: 'notice', error: false, text: 'Recording was too short. Click the microphone, speak, and click again to stop.'});
        return;
      }
      const blob = new Blob(parts, {type: media.mimeType || type});
      if (activeStream && activeStream.isHealthy()) {
        setState({phase: 'sending'});
        void activeStream.commit().then(streamText => {
          if (origin.current !== shown.current) { setState({phase: 'idle'}); return; }
          if (streamText && streamText.trim()) deliverTranscript(streamText, auto);
          else submitClip(blob, seconds, auto);
        });
        return;
      }
      activeStream?.close();
      submitClip(blob, seconds, auto);
    };
    try { media.start(); }
    catch { failed(); return; }
    recorder.current = media;
    started.current = Date.now();
    if (!auto) latest.current.onWarmup?.();
    setState({phase: 'recording', seconds: 0});
    // Shared 16 kHz capture worklet fans each frame out to both the Realtime WebSocket stream (if enabled)
    // and local Moonshine preview (when loaded) so words appear immediately even mid-sentence.
    const wantCaptureWorklet = Boolean(context && mediaSource && bargeInSupported()
      && (streamingDictationEnabled() || (analyser && wakeAllowed)));
    if (wantCaptureWorklet && context && mediaSource) {
      const ctx = context, src = mediaSource;
      if (!auto && streamingDictationEnabled()) openLiveStream();
      void (async () => {
        try {
          await ctx.audioWorklet.addModule(vadWorkletUrl());
          if (streamClosed || recorder.current !== media) return;
          const node = new AudioWorkletNode(ctx, 'dezk-vad-capture', {numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1]});
          src.connect(node);
          if (typeof node.connect === 'function' && typeof ctx.createGain === 'function' && ctx.destination) {
            const gain = ctx.createGain();
            if (gain.gain) gain.gain.value = 0;
            node.connect(gain);
            gain.connect(ctx.destination);
            captureGain = gain;
          }
          captureWorklet = node;
          node.port.onmessage = (event: MessageEvent<Float32Array>) => {
            if (streamClosed || recorder.current !== media) return;
            const frame = event.data;
            if (!(frame instanceof Float32Array) || frame.length === 0) return;
            if (speechStream && speechStream.isHealthy()) {
              speechStream.sendAudio(frame);
            } else if (auto && !heard && streamingDictationEnabled()) {
              streamPreRoll.push(frame);
              if (streamPreRoll.length > 20) streamPreRoll.shift();
            }
            if (previewWorker && !(streamHasText && speechStream?.isHealthy())) {
              const copy = new Float32Array(frame);
              previewWorker.worker.postMessage({type: 'frame', samples: copy}, [copy.buffer]);
            }
          };
        } catch {
          cleanupStream();
        }
      })();
    }
    if (context && analyser) {
      // The recording ends after a pause that follows speech, or after the wait for speech.
      // Local Moonshine runs live preview every 500 ms while speaking continuously (even alongside
      // Realtime streaming, until server deltas arrive) so words always appear right away.
      const level = analyser, samples = new Float32Array(level.fftSize);
      let speechStartedAt = 0;
      let previewHandler: ((msg: WorkerOut) => void) | null = null;
      let previewSessionId = 0, previewSeq = 0, pendingPreviewId = 0;
      let previewInFlight = false, previewForPause = false, previewPauseCheckedAt = 0, previewRequestSpeechAt = 0, lastPreviewAt = 0;
      let previewClosed = false;
      const cleanupPreview = () => {
        if (previewClosed) return;
        previewClosed = true;
        if (previewWorker) {
          if (previewWorker.onMessage === previewHandler) {
            previewWorker.onMessage = null;
            previewWorker.worker.postMessage({type: 'capture-cancel'});
          }
          previewWorker = null;
          previewHandler = null;
        }
      };
      const requestPreview = (forPause: boolean, now: number) => {
        if (previewClosed || !previewWorker || previewInFlight || (streamHasText && speechStream?.isHealthy())) return;
        previewInFlight = true;
        previewForPause = forPause;
        previewRequestSpeechAt = loud;
        lastPreviewAt = now;
        if (forPause) previewPauseCheckedAt = loud;
        pendingPreviewId = ++previewSeq;
        previewWorker.worker.postMessage({type: 'capture-preview', sessionId: previewSessionId, requestId: pendingPreviewId, forPause});
      };
      if (mediaSource && bargeInSupported() && wakeAllowed) {
        void (async () => {
          try {
            const loaded = await ensureWakeModelLoaded();
            if (!loaded || previewClosed || recorder.current !== media || barge.current || wake.current) return;
            const handle = ensureVadWorker();
            if (!handle || !handle.wakeReady || handle.onMessage) return;
            previewWorker = handle;
            previewSessionId = nextVadSessionId();
            handle.worker.postMessage({type: 'reset', sessionId: previewSessionId});
            handle.worker.postMessage({type: 'capture-start', includePreRoll: false});
            const onMsg = (msg: WorkerOut) => {
              if (previewClosed || recorder.current !== media || msg.type !== 'capture-preview-result') return;
              if (msg.sessionId !== undefined && msg.sessionId !== previewSessionId) return;
              if (msg.requestId !== undefined && msg.requestId !== pendingPreviewId) return;
              const wasPauseCheck = previewForPause;
              const speechAtRequest = previewRequestSpeechAt;
              previewInFlight = false;
              previewForPause = false;
              const preview = (msg.text || '').trim();
              if (preview && !(streamHasText && speechStream?.isHealthy())) {
                setState(current => current.phase === 'recording' ? {...current, preview} : current);
              }
              if (wasPauseCheck && !msg.resumed && heard && loud === speechAtRequest
                  && Date.now() - loud >= EARLY_PAUSE_MS && looksCompleteUtterance(preview)) {
                stop();
              }
            };
            previewHandler = onMsg;
            handle.onMessage = onMsg;
          } catch {
            cleanupPreview();
          }
        })();
      }
      meter.current = {context, cleanup: cleanupPreview, poll: window.setInterval(() => {
        level.getFloatTimeDomainData(samples);
        let sum = 0;
        for (const value of samples) sum += value * value;
        const now = Date.now();
        if (Math.sqrt(sum / samples.length) >= SPEECH_LEVEL) {
          if (!heard) {
            heard = true;
            speechStartedAt = now;
            latest.current.onWarmup?.();
            openLiveStream();
          }
          loud = now;
        }
        if (speechStream && speechStream.isHealthy() && streamHasText) {
          if (heard && now - loud >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS
              && looksCompleteUtterance(speechStream.currentText())) {
            stop();
          }
        } else if (heard && now - loud < EARLY_PAUSE_MS && now - lastPreviewAt >= PREVIEW_INTERVAL_MS && now - speechStartedAt >= 400) {
          requestPreview(false, now);
        } else if (heard && now - loud >= EARLY_PAUSE_MS && pauseSeconds() * 1000 > EARLY_PAUSE_MS && previewPauseCheckedAt !== loud) {
          requestPreview(true, now);
        }
        if (heard ? now - loud >= pauseSeconds() * 1000 : now - started.current >= noSpeechSeconds() * 1000) stop();
      }, 100)};
    }
    timer.current = window.setInterval(() => {
      const seconds = (Date.now() - started.current) / 1000;
      if (seconds >= MAX_SECONDS) stop(); else setState(current => current.phase === 'recording' ? {...current, seconds: Math.floor(seconds)} : current);
    }, 250);
  }
  function wait(words: string) {
    const delayMs = sendDelaySeconds() * 1000;
    const until = Date.now() + delayMs;
    setState({phase: 'pending', text: words, seconds: Math.ceil(delayMs / 1000)});
    clearInterval(waiting.current);
    waiting.current = window.setInterval(() => {
      const left = until - Date.now();
      if (left > 0) { setState(current => current.phase === 'pending' ? {...current, seconds: Math.ceil(left / 1000)} : current); return; }
      clearInterval(waiting.current); waiting.current = 0;
      setState({phase: 'idle'});
      // The same checks again at the end, synchronously: the words unchanged, the choice on, dictation available.
      if (box.current !== words || latest.current.disabled || !sendsDictation() || !enabled || !dictationSupported()) return;
      latest.current.onSend();
    }, 100);
  }
  function stopWaiting() {
    if (!waiting.current) return;
    clearInterval(waiting.current); waiting.current = 0;
    setState(current => current.phase === 'pending' ? {phase: 'idle'} : current);
  }
  function closeMeter() {
    if (!meter.current) return;
    meter.current.cleanup?.();
    clearInterval(meter.current.poll);
    void meter.current.context.close().catch(() => {});
    meter.current = null;
  }
  function stop() {
    held.current = false;
    closeMeter();
    clearInterval(timer.current);
    if (recorder.current?.state === 'recording') recorder.current.stop();
    if (barge.current) {
      if (barge.current.isCapturing() && !drop.current) barge.current.finishCapture();
      else cancelBarge();
    }
    if (wake.current) {
      if (wake.current.isCapturing() && !drop.current) wake.current.finishCapture();
      else cancelWake(false);
    }
  }
  // Hold Space on a desktop, when no text field, button or menu has focus; a hidden page ends the recording.
  useEffect(() => {
    if (!available) return;
    const typing = (target: EventTarget | null) => target instanceof HTMLElement
      && (target.isContentEditable || !!target.closest('input, textarea, select, button, a, [role="menu"], [role="dialog"], iframe'));
    const down = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
      event.preventDefault(); void start();
    };
    const up = (event: KeyboardEvent) => { if (event.code === 'Space' && held.current) { event.preventDefault(); stop(); } };
    // A hidden page ends a recording; voice mode and wake standby end too, so a background tab never listens.
    const hide = () => {
      if (!document.hidden) return;
      if (listening.current || wake.current?.isCapturing()) drop.current = true;
      stop();
      cancelWake(true);
      terminateVadWorker();
      if (mode) setVoiceMode(false, 'Voice mode is off: Dezk went to the background. Type /voice to start it again.');
      if (wakeActive) setWakeStandby(false, 'Wake-word standby is off: Dezk went to the background. Type /voice wake on to start it again.');
    };
    document.addEventListener('keydown', down); document.addEventListener('keyup', up);
    document.addEventListener('visibilitychange', hide);
    return () => { document.removeEventListener('keydown', down); document.removeEventListener('keyup', up);
      document.removeEventListener('visibilitychange', hide); };
  });
  // Another draft is shown: a recording stops, a notice of the old draft goes, and voice mode ends.
  // A change to the words or a disabled box stops the send that waits; another conversation does below.
  useEffect(() => { if (state.phase === 'pending' && text !== state.text) stopWaiting(); }, [text]);
  useEffect(() => { stopWaiting(); }, [attached]);
  useEffect(() => { if (disabled || !sends || !available) stopWaiting(); }, [disabled, sends, available]);
  useEffect(() => () => clearInterval(waiting.current), []);
  useEffect(() => {
    if (listening.current || barge.current?.isCapturing() || wake.current?.isCapturing()) drop.current = true;
    stop(); stopWaiting(); stopReading(); setVoiceMode(false);
    setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
  }, [draft]);
  useEffect(() => () => { drop.current = true; stop(); cancelWake(true); setVoiceMode(false); setWakeStandby(false); holdReading(false); terminateVadWorker(); teardownAecOutput(); }, []);
  // Voice mode listens when it turns on, and again after each reply was read.
  useEffect(() => onReplyRead(() => { if (mode) { armed.current = true; notify(); } }), []);
  useEffect(() => {
    if (mode && skipInitialArm.current) {
      skipInitialArm.current = false;
      armed.current = false;
    } else {
      armed.current = mode;
    }
    if (mode) setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
    if (!mode) {
      if (listening.current) { drop.current = true; stop(); } else cancelBarge();
      if (!wakeActive) terminateVadWorker();
    }
  }, [mode]);
  const restoredWake = useRef(false);
  useEffect(() => {
    if (restoredWake.current || !available || !wakeAllowed || !wakeWordSupported()) return;
    restoredWake.current = true;
    if (!mode && !wakeActive && !document.hidden && wakeWordEnabled()) setWakeStandby(true, '', false);
  }, [available, wakeAllowed]);
  useEffect(() => {
    if (wakeActive) setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
    else {
      if (wake.current?.isCapturing()) drop.current = true;
      cancelWake(!mode);
    }
  }, [wakeActive]);
  // ADR 0312: local always-on wake-word standby when explicitly enabled and neither reading nor running a turn.
  useEffect(() => {
    const wantWake = wakeActive && wakeAllowed && available && !mode && !voiceRead.speaking && !turnRunning
      && !document.hidden && !disabled && state.phase === 'idle' && !recorder.current && !barge.current?.isCapturing() && wakeWordSupported();
    if (!wantWake) {
      if (wake.current && !wake.current.isCapturing()) cancelWake((!wakeActive && !mode) || !wakeAllowed || !available);
      return;
    }
    if (barge.current) cancelBarge();
    if (wake.current) return;
    setWakeLoading(true);
    setWakeSuspended(false);
    const session = startWakeMonitor({
      maxSeconds: MAX_SECONDS,
      onReady: ok => { if (wake.current === session) setWakeLoading(!ok); },
      onAudioState: suspended => { if (wake.current === session) setWakeSuspended(suspended); },
      onWake: () => {
        if (wake.current !== session) return;
        armed.current = false;
        stopWaiting();
        origin.current = shown.current;
        listening.current = true;
        drop.current = false;
        ended = '';
        playVoiceWakeCue();
        stopReading(false, true);
        holdReading(true);
        latest.current.onInterrupt?.();
        latest.current.onWarmup?.();
        setState({phase: 'recording', seconds: 0});
      },
      onTick: seconds => setState(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setState(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onCommandTimeout: () => {
        if (wake.current !== session) return;
        listening.current = false;
        holdReading(false);
        setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
      },
      onClip: (blob, seconds, singleBreath) => {
        wake.current = null;
        if (activeWakeSession === session) activeWakeSession = null;
        setWakeLoading(false);
        setWakeSuspended(false);
        listening.current = false;
        holdReading(false);
        if (origin.current !== shown.current || drop.current) { drop.current = false; setState({phase: 'idle'}); return; }
        submitClip(blob, seconds, false, singleBreath, true);
      },
      onTranscript: (raw, singleBreath) => {
        wake.current = null;
        if (activeWakeSession === session) activeWakeSession = null;
        setWakeLoading(false);
        setWakeSuspended(false);
        listening.current = false;
        holdReading(false);
        if (origin.current !== shown.current || drop.current) { drop.current = false; setState({phase: 'idle'}); return; }
        deliverTranscript(raw, false, singleBreath, true);
      },
      onEnded: reason => {
        if (wake.current !== session) return;
        wake.current = null;
        if (activeWakeSession === session) activeWakeSession = null;
        setWakeLoading(false);
        setWakeSuspended(false);
        listening.current = false;
        holdReading(false);
        setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
        if (reason) setWakeStandby(false, reason);
      },
    });
    wake.current = session;
    activeWakeSession = session;
  }, [wakeActive, wakeAllowed, available, mode, voiceRead.speaking, turnRunning, disabled, state.phase]);
  // Voice barge-in: monitor with local Silero VAD during read-aloud or an in-flight turn when voice mode or wake standby and interrupt are on.
  useEffect(() => {
    const wantBarge = (mode || wakeActive) && available && interrupt && (voiceRead.speaking || turnRunning) && !document.hidden && !disabled
      && state.phase === 'idle' && !recorder.current && !wake.current && bargeInSupported();
    if (!wantBarge) {
      if (barge.current && !barge.current.isCapturing()) cancelBarge();
      return;
    }
    if (barge.current) return;
    const session = startBargeMonitor({
      maxSeconds: MAX_SECONDS,
      onInterrupt: () => {
        armed.current = false;
        stopWaiting();
        origin.current = shown.current;
        listening.current = true;
        drop.current = false;
        ended = '';
        stopReading(false, true);
        holdReading(true);
        latest.current.onInterrupt?.();
        latest.current.onWarmup?.();
        setState({phase: 'recording', seconds: 0});
      },
      onTick: seconds => setState(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => setState(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onClip: (blob, seconds) => {
        barge.current = null;
        listening.current = false;
        holdReading(false);
        if (origin.current !== shown.current || drop.current) { drop.current = false; setState({phase: 'idle'}); return; }
        submitClip(blob, seconds, mode);
      },
      onTranscript: raw => {
        barge.current = null;
        listening.current = false;
        holdReading(false);
        if (origin.current !== shown.current || drop.current) { drop.current = false; setState({phase: 'idle'}); return; }
        deliverTranscript(raw, mode);
      },
      onEnded: () => {
        // A session that was cancelled or replaced leaves the newer recording's state alone.
        if (barge.current !== session) return;
        barge.current = null;
        listening.current = false;
        holdReading(false);
        setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
      },
    });
    barge.current = session;
  }, [mode, wakeActive, available, interrupt, voiceRead.speaking, turnRunning, disabled, state.phase]);
  useEffect(() => {
    if (!mode || !available || !armed.current || document.hidden || disabled || state.phase === 'sending' || state.phase === 'recording'
      || state.phase === 'pending' || voiceRead.speaking || turnRunning
      || recorder.current || barge.current?.isCapturing() || wake.current?.isCapturing()) return;
    armed.current = false;
    void start(true);
  });
  if (!available && !voiceRead.speaking) return null;
  const recording = state.phase === 'recording';
  const handsFree = mode || wakeActive;
  const previewText = state.phase === 'recording' && state.preview ? formatLivePreview(state.preview) : '';
  const listenLabel = state.phase === 'recording' && state.live ? 'Listening (live)' : 'Listening';
  const status = activeEnrollSession ? enrollStatus
    : state.phase === 'recording'
    ? (previewText ? `${listenLabel} · “${previewText}”`
      : listening.current ? `${listenLabel} · pause when you are done` : `Recording · ${state.seconds} s of ${MAX_SECONDS}`)
    : state.phase === 'sending' ? 'Turning speech into text…' : state.phase === 'notice' ? state.text
    : state.phase === 'pending' ? `Sending in ${state.seconds} s`
    : handsFree ? (voiceRead.speaking && interrupt && bargeInSupported() ? 'Reading · speak to interrupt'
      : turnRunning && interrupt && bargeInSupported() ? 'Working · speak to interrupt'
      : wakeActive ? (wakeLoading ? 'Loading wake word…'
        : wakeSuspended ? `Click anywhere to activate "${activePhrase}"`
        : `Listening for "${activePhrase}"`)
      : voiceRead.auto ? 'Voice mode · the microphone listens again after the reply' : 'Voice mode · read-back is off')
    : voiceRead.speaking ? 'Reading reply aloud' : ended;
  return <>
    {available && <button type="button" id="dictate" className={'icon promptbar-btn composer-mic' + (recording ? ' recording' : '') + (handsFree ? ' voice-on' : '')}
      aria-pressed={recording} aria-label={recording ? 'Recording. Click to stop' : 'Start dictation'}
      title={recording ? 'Click to stop dictating.' : 'Click to dictate, or hold Space. The text goes into the message box for you to check.'}
      disabled={disabled || state.phase === 'sending'}
      onClick={() => { if (recording || held.current) stop(); else void start(); }}>
      {recording
        ? <span className="promptbar-eq" aria-hidden="true"><span/><span/><span/></span>
        : <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>}</button>}
    <p id="dictation-status" className={'chat-command-notice composer-dictation' + (state.phase === 'notice' && state.error ? ' refused' : '')}
      role="status" aria-live="polite" hidden={!status}>
      {status}{activeEnrollSession && <> <button type="button" id="voice-wake-train-cancel-bar" className="secondary small-button"
        onClick={cancelWakeTraining}>Cancel</button></>}
      {!activeEnrollSession && state.phase === 'pending' && <> <button type="button" id="dictation-edit" className="secondary small-button"
        onClick={stopWaiting}>Edit</button></>}
      {!activeEnrollSession && handsFree && state.phase !== 'pending' && voiceRead.offered && <> <button type="button" id="voice-read-toggle"
        className="secondary small-button" aria-pressed={voiceRead.auto}
        onClick={() => { const next = !voiceRead.auto; setAutoRead(next); if (next) setModeReading(true); }}>
        {voiceRead.auto ? 'Read-back: On' : 'Read-back: Off'}</button></>}
      {!activeEnrollSession && voiceRead.speaking && state.phase === 'idle' && <> <button type="button" id="voice-stop-reading"
        className="secondary small-button" onClick={() => stopReading(true)}>Stop audio</button></>}
      {!activeEnrollSession && mode && state.phase !== 'pending' && <> <button type="button" id="voice-mode-off" className="secondary small-button"
        onClick={() => setVoiceMode(false)}>Turn off voice mode</button></>}
      {!activeEnrollSession && wakeActive && state.phase !== 'pending' && <> <button type="button" id="voice-wake-off" className="secondary small-button"
        onClick={() => setWakeStandby(false, '', true)}>Turn off</button></>}</p>
  </>;
}

/* Text that the host could read as a command: it starts with a slash. */
function commandShaped(text: string) { return text.trimStart().startsWith('/'); }

/* The Account page choices for dictation and voice mode, for a member whose company has dictation on. */
export function DictationSettings() {
  useSyncExternalStore(subscribe, () => version);
  const send = useSendsDictation();
  const interrupt = useInterruptsReading();
  const sendDelay = useSendDelaySeconds();
  const pause = usePauseSeconds();
  const idleTimeout = useNoSpeechSeconds();
  const phrase = useWakePhrase();
  const trainedCount = useSyncExternalStore(subscribeWakeTemplates, () => wakeTemplateCount(phrase));
  const isDefaultPhrase = phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
  const isTrained = trainedCount >= REQUIRED_ENROLL_SAMPLES;
  const enrolling = activeEnrollSession !== null;
  const [phraseDraft, setPhraseDraft] = useState(phrase);
  useEffect(() => { setPhraseDraft(phrase); }, [phrase]);
  const commitPhrase = () => {
    const trimmed = phraseDraft.trim();
    if (!trimmed) { setPhraseDraft(setWakePhrase('')); return; }
    if (!isValidWakePhrase(trimmed)) { setPhraseDraft(phrase); return; }
    setPhraseDraft(setWakePhrase(trimmed));
  };
  const wakeChecked = wakeActive || (mode && wakeWordEnabled());
  return <section className="account-section dictation-settings" aria-labelledby="dictation-settings-title">
    <h4 id="dictation-settings-title">Dictation</h4>
    {enabled && wakeAllowed && wakeWordSupported() && <>
      <label className="check"><input type="checkbox" id="voice-wake-word" checked={wakeChecked}
        onChange={event => setWakeStandby(event.target.checked, '', true)}/>
        <span>Always-on wake word (&ldquo;{phrase}&rdquo;)<small className="muted"> · listens locally in your browser with no audio sent until you say &ldquo;{phrase}&rdquo;</small></span></label>
      <label className="read-aloud-row"><span>Wake phrase</span>
        <span style={{display: 'inline-flex', gap: '6px', alignItems: 'center'}}>
          <input type="text" id="voice-wake-phrase" value={phraseDraft} maxLength={MAX_WAKE_PHRASE_CHARS}
            placeholder={WAKE_PHRASE} aria-label="Wake phrase"
            onChange={event => setPhraseDraft(event.target.value)}
            onBlur={commitPhrase}
            onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); commitPhrase(); } }}/>
          {phrase !== WAKE_PHRASE && <button type="button" className="secondary small-button" id="voice-wake-phrase-reset"
            onClick={() => setPhraseDraft(setWakePhrase(''))}>Reset</button>}
        </span></label>
      <div className="read-aloud-row"><span>Wake training</span>
        <span style={{display: 'inline-flex', gap: '6px', alignItems: 'center', flexWrap: 'wrap'}}>
          {enrolling
            ? <>
                <span id="voice-wake-train-status" className="muted small">{enrollStatus}</span>
                <button type="button" className="secondary small-button" id="voice-wake-train-cancel"
                  onClick={cancelWakeTraining}>Cancel</button>
              </>
            : isDefaultPhrase
              ? <span id="voice-wake-train-status" className="muted small">Built-in neural model</span>
              : <>
                  <span id="voice-wake-train-status" className="muted small">
                    {isTrained ? `Trained (${trainedCount} samples)` : 'Not trained (uses local ASR)'}
                  </span>
                  <button type="button" className="secondary small-button" id="voice-wake-train"
                    onClick={() => {
                      commitPhrase();
                      const res = beginWakeTraining(wakePhrase());
                      if (!res.ok) { enrollStatus = res.reason; notify(); }
                    }}>
                    {isTrained ? 'Retrain' : `Train (${REQUIRED_ENROLL_SAMPLES} samples)`}
                  </button>
                  {isTrained && <button type="button" className="secondary small-button" id="voice-wake-train-clear"
                    onClick={() => clearWakeTemplates(phrase)}>Clear</button>}
                </>}
        </span></div>
      {!enrolling && enrollStatus && <p className="muted small" role="status">{enrollStatus}</p>}
    </>}
    <label className="check"><input type="checkbox" id="voice-interrupt" checked={interrupt}
      onChange={event => setInterruptsReading(event.target.checked)}/>
      <span>Interrupt talk-back by speaking<small className="muted"> · in voice mode, speaking stops the active reply and read-aloud and records your message (works best with company voice or headphones)</small></span></label>
    <label className="check"><input type="checkbox" id="dictation-send" checked={send}
      onChange={event => setSendsDictation(event.target.checked)}/>
      <span>Send dictation when I release<small className="muted"> · words that go into an empty message box send after {formatDuration(sendDelay)}; Edit or typing stops the send</small></span></label>
    <label className="read-aloud-row"><span>Auto-send delay</span>
      <select id="dictation-send-delay" value={String(sendDelay)}
        onChange={event => setSendDelaySeconds(Number(event.target.value))}>
        {SEND_DELAYS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
      </select></label>
    <label className="read-aloud-row"><span>Pause to finish</span>
      <select id="voice-pause" value={String(pause)}
        onChange={event => setPauseSeconds(Number(event.target.value))}>
        {PAUSE_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
      </select></label>
    <label className="read-aloud-row"><span>Idle timeout</span>
      <select id="voice-timeout" value={String(idleTimeout)}
        onChange={event => setNoSpeechSeconds(Number(event.target.value))}>
        {NO_SPEECH_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
      </select></label>
  </section>;
}

/* The Account page choice on its own, for the browser tests. */
export function mountDictationSettings(root: HTMLElement) {
  const view = createRoot(root);
  view.render(<DictationSettings/>);
  return {clear: () => view.unmount()};
}
