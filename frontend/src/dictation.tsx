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
import {useEffect, useRef, useState} from 'react';
import {
  holdReading, onReplyRead, sendDelaySeconds, sendsDictation, stopReading,
  useInterruptsReading, useSendsDictation, useVoiceReadState, useWakePhrase, wakePhrase,
} from './read-aloud';
import {teardownAecOutput} from './voice-aec';
import {terminateVadWorker} from './voice-barge';
import {stripWakePrefix} from './wake-match';
import {registerVoiceCommand} from './dictation/commands';
import {useBargeMonitor, useDictationShortcuts, useMicRefs, useWakeMonitor} from './dictation/monitors';
import {startRecordingSession} from './dictation/recording';
import {
  MAX_SECONDS, commandShaped, dictationState, dictationSupported,
  notify, setVoiceMode, setWakeStandby, transcribe, useDictationStore, voiceModeSupported,
} from './dictation/state';
import {DictationStatusBar} from './dictation/status';
import type {DictationUiState, RecordingActions} from './dictation/types';

export {playVoiceSendCue, playVoiceWakeCue} from './dictation/cues';
export {DictationSettings, mountDictationSettings} from './dictation/settings';
export {
  MAX_SECONDS,
  NO_SPEECH_MS,
  PAUSE_MS,
  SEND_DELAY_MS,
  beginWakeTraining,
  cancelWakeTraining,
  dictationSupported,
  setDictation,
  setVoiceMode,
  setWakeStandby,
  setWakeWordPolicy,
  voiceMode,
  voiceModeSupported,
  wakeStandby,
} from './dictation/state';

registerVoiceCommand();

/* The microphone button beside Send. `onText` adds the transcript to the composer. `draft` names the draft that
 * the composer shows: when it changes (another conversation), a recording stops and its text is dropped. `text` is
 * the message box text, `attached` its files, and `onSend` sends it: with send on release, words that went into an
 * empty box are sent after SEND_DELAY_MS, unless the member changes the text or the files, selects Edit, turns the
 * choice off, or dictation goes away first. */
export function MicButton({disabled, draft, onText, text, attached, onSend, turnRunning = false, onInterrupt, onWarmup}: {
  disabled: boolean; draft: number; onText: (text: string) => void; text: string; attached: unknown;
  onSend: () => void; turnRunning?: boolean; onInterrupt?: () => void; onWarmup?: () => void;
}) {
  useDictationStore();
  const [state, setState] = useState<DictationUiState>({phase: 'idle'});
  const refs = useMicRefs(draft, text, {onSend, disabled, onInterrupt, onWarmup});

  const sends = useSendsDictation(), interrupt = useInterruptsReading();
  const voiceRead = useVoiceReadState(), activePhrase = useWakePhrase();
  const available = dictationState.enabled && dictationSupported();
  const cancelWakeRef = useRef<(terminate?: boolean) => void>(() => {});

  const closeMeter = () => {
    if (!refs.meter.current) return;
    refs.meter.current.cleanup?.();
    clearInterval(refs.meter.current.poll);
    void refs.meter.current.context.close().catch(() => {});
    refs.meter.current = null;
  };
  const cancelBarge = () => {
    if (!refs.barge.current) return;
    // cancel() calls neither onClip nor onEnded: an open barge-in capture resets its own state here.
    const wasCapturing = refs.barge.current.isCapturing();
    refs.barge.current.cancel();
    refs.barge.current = null;
    if (!wasCapturing) return;
    refs.listening.current = false; refs.drop.current = false;
    holdReading(false);
    setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  };
  const stopWaiting = () => {
    if (!refs.waiting.current) return;
    clearInterval(refs.waiting.current); refs.waiting.current = 0;
    setState(current => current.phase === 'pending' ? {phase: 'idle'} : current);
  };
  const wait = (words: string) => {
    const delayMs = sendDelaySeconds() * 1000, until = Date.now() + delayMs;
    setState({phase: 'pending', text: words, seconds: Math.ceil(delayMs / 1000)});
    clearInterval(refs.waiting.current);
    refs.waiting.current = window.setInterval(() => {
      const left = until - Date.now();
      if (left > 0) { setState(current => current.phase === 'pending' ? {...current, seconds: Math.ceil(left / 1000)} : current); return; }
      clearInterval(refs.waiting.current); refs.waiting.current = 0;
      setState({phase: 'idle'});
      // The same checks again at the end, synchronously: the words unchanged, the choice on, dictation available.
      if (refs.box.current !== words || refs.latest.current.disabled || !sendsDictation() || !dictationState.enabled || !dictationSupported()) return;
      refs.latest.current.onSend();
    }, 100);
  };
  const deliverTranscript = (raw: string, auto: boolean, stripWake = false, fromWake = false) => {
    // A transcript belongs to the draft it was spoken in; after a switch it is dropped.
    if (refs.origin.current !== refs.shown.current) { setState({phase: 'idle'}); return; }
    const transcript = stripWake ? stripWakePrefix(raw, wakePhrase()) : raw.trim();
    if (transcript) {
      const empty = !refs.box.current.trim();
      const autoSend = empty && sendsDictation() && !commandShaped(transcript);
      onText(transcript);
      if (fromWake && autoSend && dictationState.wakeActive && !dictationState.mode && voiceModeSupported()) {
        refs.skipInitialArm.current = true;
        setVoiceMode(true);
      }
      if (autoSend) wait(transcript); else setState({phase: 'idle'});
    } else if (stripWake) {
      setState({phase: 'idle'});
    } else {
      setState({phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'});
      if (auto) refs.armed.current = true;
    }
  };
  const submitClip = (blob: Blob, seconds: number, auto: boolean, stripWake = false, fromWake = false) => {
    setState({phase: 'sending'});
    transcribe(blob, Math.min(seconds, MAX_SECONDS))
      .then(raw => deliverTranscript(raw, auto, stripWake, fromWake))
      .catch(error => setState(refs.origin.current !== refs.shown.current ? {phase: 'idle'}
        : {phase: 'notice', error: true, text: error instanceof Error ? error.message : String(error)}));
  };
  const stop = () => {
    refs.held.current = false; closeMeter(); clearInterval(refs.timer.current);
    if (refs.recorder.current?.state === 'recording') refs.recorder.current.stop();
    if (refs.barge.current) {
      if (refs.barge.current.isCapturing() && !refs.drop.current) refs.barge.current.finishCapture();
      else cancelBarge();
    }
    if (refs.wake.current) {
      if (refs.wake.current.isCapturing() && !refs.drop.current) refs.wake.current.finishCapture();
      else cancelWakeRef.current(false);
    }
  };
  const actions: RecordingActions = {
    setState, cancelBarge, cancelWake: (terminate = false) => cancelWakeRef.current(terminate),
    stopWaiting, closeMeter, stop, deliverTranscript, submitClip,
  };
  const start = (auto = false) => startRecordingSession(auto, disabled, state.phase, refs, actions);

  const {wakeLoading, wakeSuspended, cancelWake} = useWakeMonitor({
    available, disabled, voiceSpeaking: voiceRead.speaking, turnRunning, phase: state.phase, refs, actions,
  });
  cancelWakeRef.current = cancelWake;
  useBargeMonitor({
    available, disabled, interrupt, voiceSpeaking: voiceRead.speaking, turnRunning, phase: state.phase, refs, actions,
  });
  useDictationShortcuts({available, refs, start: () => { void start(); }, stop, cancelWake});

  useEffect(() => { if (state.phase === 'pending' && text !== state.text) stopWaiting(); }, [text]);
  useEffect(() => { stopWaiting(); }, [attached]);
  useEffect(() => { if (disabled || !sends || !available) stopWaiting(); }, [disabled, sends, available]);
  useEffect(() => () => clearInterval(refs.waiting.current), []);
  useEffect(() => {
    if (refs.listening.current || refs.barge.current?.isCapturing() || refs.wake.current?.isCapturing()) refs.drop.current = true;
    stop(); stopWaiting(); stopReading(); setVoiceMode(false);
    setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
  }, [draft]);
  useEffect(() => () => {
    refs.drop.current = true; stop(); cancelWakeRef.current(true); setVoiceMode(false);
    setWakeStandby(false); holdReading(false); terminateVadWorker(); teardownAecOutput();
  }, []);
  useEffect(() => onReplyRead(() => { if (dictationState.mode) { refs.armed.current = true; notify(); } }), []);
  useEffect(() => {
    if (dictationState.mode && refs.skipInitialArm.current) { refs.skipInitialArm.current = false; refs.armed.current = false; }
    else refs.armed.current = dictationState.mode;
    if (dictationState.mode) setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
    if (!dictationState.mode) {
      if (refs.listening.current) { refs.drop.current = true; stop(); } else cancelBarge();
      if (!dictationState.wakeActive) terminateVadWorker();
    }
  }, [dictationState.mode]);
  useEffect(() => {
    if (!dictationState.mode || !available || !refs.armed.current || document.hidden || disabled || state.phase === 'sending'
      || state.phase === 'recording' || state.phase === 'pending' || voiceRead.speaking || turnRunning
      || refs.recorder.current || refs.barge.current?.isCapturing() || refs.wake.current?.isCapturing()) return;
    refs.armed.current = false;
    void start(true);
  });

  if (!available && !voiceRead.speaking) return null;
  const recording = state.phase === 'recording', handsFree = dictationState.mode || dictationState.wakeActive;
  return <>
    {available && <button type="button" id="dictate" className={'icon promptbar-btn composer-mic' + (recording ? ' recording' : '') + (handsFree ? ' voice-on' : '')}
      aria-pressed={recording} aria-label={recording ? 'Recording. Click to stop' : 'Start dictation'}
      title={recording ? 'Click to stop dictating.' : 'Click to dictate, or hold Space. The text goes into the message box for you to check.'}
      disabled={disabled || state.phase === 'sending'}
      onClick={() => { if (recording || refs.held.current) stop(); else void start(); }}>
      {recording
        ? <span className="promptbar-eq" aria-hidden="true"><span/><span/><span/></span>
        : <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>}</button>}
    <DictationStatusBar state={state} listening={refs.listening.current} handsFree={handsFree}
      voiceRead={voiceRead} interrupt={interrupt} turnRunning={turnRunning}
      wakeLoading={wakeLoading} wakeSuspended={wakeSuspended} activePhrase={activePhrase}
      onStopWaiting={stopWaiting}/>
  </>;
}
