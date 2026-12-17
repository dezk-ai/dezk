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
import {memo, type MutableRefObject, useEffect, useRef, useState} from 'react';
import {
  autoRead, holdReading, onReplyRead, readAloudOffered, replayLastReply, sendDelaySeconds, sendsDictation,
  setAutoRead, setModeReading, speakWakeGreeting, stopReading, useInterruptsReading, useSendsDictation,
  useVoiceReadState, useWakePhrase, useWakeWordEnabled, wakePhrase,
} from './read-aloud';
import {teardownAecOutput} from './voice-aec';
import {terminateVadWorker} from './vad-worker-client';
import {wakeWordSupported} from './voice-wake';
import {stripWakeByMode, type WakeStripMode} from './wake-match';
import {registerVoiceCommand} from './dictation/commands';
import {registerMicLevelTarget, registerWakePulseTarget, resetMicLevel} from './dictation/mic-level';
import {useBargeMonitor, useDictationShortcuts, useMicRefs, useWakeMonitor} from './dictation/monitors';
import {startRecordingSession} from './dictation/recording';
import {
  MAX_NOISE_FLOOR, MAX_SECONDS, commandShaped, dictationState, dictationSupported,
  notify, returnToWakeStandby, setVoiceMode, setWakeStandby, shouldReturnToWakeStandby,
  transcribe, useDictationStore, voiceModeSupported,
} from './dictation/state';
import {DictationStatusBar} from './dictation/status';
import {isAmbientNoiseTranscript, isVoiceBackchannel, matchVoiceCommand} from './dictation/voice-commands';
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
export const MicButton = memo(function MicButton({disabled, draft, onText, text, draftRef, subscribeDraft, attached, onSend, turnRunning = false, onInterrupt, onWarmup}: {
  disabled: boolean; draft: number; onText: (text: string) => void; text?: string; draftRef?: MutableRefObject<string>;
  subscribeDraft?: (listener: () => void) => () => void; attached: unknown;
  onSend: () => void; turnRunning?: boolean; onInterrupt?: () => void; onWarmup?: () => void;
}) {
  const dictationVersion = useDictationStore();
  const [state, setState] = useState<DictationUiState>({phase: 'idle'});
  const currentDraft = draftRef ? draftRef.current : (text ?? '');
  const refs = useMicRefs(draft, currentDraft, {onSend, disabled, turnRunning, onInterrupt, onWarmup});

  const sends = useSendsDictation(), interrupt = useInterruptsReading();
  const voiceRead = useVoiceReadState(), activePhrase = useWakePhrase(), wakeEnabled = useWakeWordEnabled();
  const available = dictationState.enabled && dictationSupported();
  const wakeOffered = available && dictationState.wakeAllowed && wakeWordSupported();
  const wakeOn = dictationState.wakeActive || (dictationState.mode && (dictationState.returnToWake || wakeEnabled));
  const cancelWakeRef = useRef<(terminate?: boolean) => void>(() => {});
  const prevActiveRef = useRef(false);
  useEffect(() => {
    const active = turnRunning || voiceRead.speaking;
    if (active && !prevActiveRef.current) {
      setState(current => current.phase === 'notice' && !current.error ? {phase: 'idle'} : current);
    }
    prevActiveRef.current = active;
  }, [turnRunning, voiceRead.speaking]);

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
    resetMicLevel();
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
    const delayMs = sendDelaySeconds() * 1000;
    clearInterval(refs.waiting.current); refs.waiting.current = 0;
    if (delayMs <= 0) {
      setState({phase: 'idle'});
      if (!refs.latest.current.disabled && sendsDictation() && dictationState.enabled && dictationSupported()) {
        refs.latest.current.onSend();
      }
      return;
    }
    const until = Date.now() + delayMs;
    setState({phase: 'pending', text: words, seconds: Math.ceil(delayMs / 1000)});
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
  const runLocalVoiceCommand = (transcript: string, fromBarge = false): boolean => {
    const command = matchVoiceCommand(transcript, {
      turnRunning: refs.latest.current.turnRunning,
      reading: fromBarge || voiceRead.speaking,
      inVoiceMode: dictationState.mode,
      wakePhrase: wakePhrase(),
      canReturnStandby: dictationState.mode && !refs.latest.current.turnRunning && shouldReturnToWakeStandby(),
    });
    if (!command) return false;
    stopWaiting();
    if (command === 'return-standby') {
      stopReading(false, true);
      returnToWakeStandby();
      setState({phase: 'idle'});
      return true;
    }
    if (command === 'voice-off') {
      stopReading(false, true);
      if (dictationState.mode) {
        setVoiceMode(false, 'Voice mode is off. Type /voice to start it again.');
        setState({phase: 'idle'});
      } else if (dictationState.wakeActive) {
        setWakeStandby(false, 'Wake-word standby is off. Type /voice wake on to start it again.', true);
        setState({phase: 'idle'});
      } else {
        setState({phase: 'notice', error: false, text: 'Voice mode is already off.'});
      }
      return true;
    }
    if (command === 'wake-off') {
      stopReading(false, true);
      const hadMode = dictationState.mode, hadWake = dictationState.wakeActive;
      const msg = hadMode && hadWake
        ? 'Voice mode and wake-word standby are off.'
        : hadWake
          ? 'Wake-word standby is off. Type /voice wake on to start it again.'
          : hadMode
            ? 'Voice mode is off. Type /voice to start it again.'
            : 'Voice mode and wake-word standby are already off.';
      setVoiceMode(false);
      setWakeStandby(false, msg, true);
      setState({phase: 'idle'});
      return true;
    }
    if (command === 'cancel-turn') {
      stopReading(false, true);
      if (refs.latest.current.turnRunning) {
        refs.latest.current.onInterrupt?.();
        setState({phase: 'notice', error: false, text: 'Stopped the running turn.'});
      } else {
        stopReading(true);
        setState({phase: 'notice', error: false, text: 'Stopped reading.'});
      }
      return true;
    }
    if (command === 'stop-reading') {
      stopReading(true);
      setState({phase: 'notice', error: false, text: 'Stopped reading.'});
      return true;
    }
    if (command === 'read-back-off') {
      setAutoRead(false);
      stopReading(true);
      setState({phase: 'notice', error: false, text: 'Read-back is off.'});
      return true;
    }
    if (command === 'read-back-on') {
      setAutoRead(true);
      setModeReading(true);
      setState({phase: 'notice', error: false, text: 'Read-back is on.'});
      return true;
    }
    if (replayLastReply()) setState({phase: 'idle'});
    else setState({phase: 'notice', error: false, text: 'There is no completed reply to read aloud.'});
    return true;
  };
  const enterVoiceModeAfterBareWake = () => {
    if (!dictationState.wakeActive || dictationState.mode || !voiceModeSupported()
        || !autoRead() || !readAloudOffered()) return false;
    setState({phase: 'idle'});
    refs.skipInitialArm.current = true;
    setVoiceMode(true);
    if (!speakWakeGreeting()) refs.skipInitialArm.current = false;
    return true;
  };
  const deliverTranscript = (raw: string, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) => {
    // A transcript belongs to the draft it was spoken in; after a switch it is dropped.
    if (refs.origin.current !== refs.shown.current) { setState({phase: 'idle'}); return; }
    const learnEmptyClipFloor = () => {
      if (auto && dictationState.mode && dictationState.lastClipFloor > dictationState.ambientFloor) {
        dictationState.ambientFloor = Math.min(dictationState.lastClipFloor, MAX_NOISE_FLOOR);
      }
      dictationState.lastClipFloor = 0;
    };
    const stripRequested = Boolean(stripWake && stripWake !== 'none');
    const transcript = stripWakeByMode(raw, stripWake, wakePhrase());
    const handsFreeCapture = auto || fromBarge || fromWake || stripRequested || dictationState.mode || dictationState.wakeActive;
    if (transcript) {
      if ((auto || fromBarge || fromWake) && isAmbientNoiseTranscript(transcript)) {
        if (fromBarge) holdReading(false);
        if (fromWake && enterVoiceModeAfterBareWake()) { dictationState.lastClipFloor = 0; return; }
        learnEmptyClipFloor();
        if (auto && dictationState.mode && !refs.latest.current.turnRunning) refs.armed.current = true;
        setState({phase: 'idle'});
        return;
      }
      dictationState.lastClipFloor = 0;
      if (handsFreeCapture && runLocalVoiceCommand(transcript, fromBarge)) return;
      if (fromBarge && isVoiceBackchannel(transcript)) {
        if (auto && dictationState.mode && !refs.latest.current.turnRunning) refs.armed.current = true;
        setState({phase: 'idle'});
        return;
      }
      const empty = !(draftRef ? draftRef.current : refs.box.current).trim();
      const autoSend = empty && sendsDictation() && !commandShaped(transcript);
      onText(transcript);
      if (fromWake && autoSend && dictationState.wakeActive && !dictationState.mode && voiceModeSupported()) {
        refs.skipInitialArm.current = true;
        setVoiceMode(true);
      }
      if (autoSend) wait(transcript); else setState({phase: 'idle'});
    } else if (fromWake) {
      dictationState.lastClipFloor = 0;
      if (!enterVoiceModeAfterBareWake()) setState({phase: 'idle'});
    } else if (stripRequested || fromBarge) {
      dictationState.lastClipFloor = 0;
      setState({phase: 'idle'});
    } else {
      learnEmptyClipFloor();
      setState({phase: 'notice', error: false, text: 'No speech was heard. Try again closer to the microphone.'});
      if (auto) refs.armed.current = true;
    }
  };
  const submitClip = (blob: Blob, seconds: number, auto: boolean, stripWake: boolean | WakeStripMode = false, fromWake = false, fromBarge = false) => {
    setState({phase: 'sending'});
    transcribe(blob, Math.min(seconds, MAX_SECONDS))
      .then(raw => deliverTranscript(raw, auto, stripWake, fromWake, fromBarge))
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

  const {wakeLoading, wakeStage, wakeProgress, wakeSuspended, cancelWake} = useWakeMonitor({
    available, disabled, voiceSpeaking: voiceRead.speaking, turnRunning,
    phase: state.phase, noticeError: state.phase === 'notice' && state.error, refs, actions,
  });
  cancelWakeRef.current = cancelWake;
  useBargeMonitor({
    available, disabled, interrupt, voiceSpeaking: voiceRead.speaking, turnRunning,
    phase: state.phase, noticeError: state.phase === 'notice' && state.error, refs, actions,
  });
  useDictationShortcuts({available, refs, start: () => { void start(); }, stop, cancelWake});

  useEffect(() => {
    if (state.phase !== 'pending') return;
    const check = () => {
      const latest = draftRef ? draftRef.current : refs.box.current;
      if (latest !== state.text) stopWaiting();
    };
    check();
    return subscribeDraft ? subscribeDraft(check) : undefined;
  }, [state.phase, state.phase === 'pending' ? state.text : '', subscribeDraft ? '' : text, draftRef, subscribeDraft]);
  useEffect(() => { stopWaiting(); }, [attached]);
  useEffect(() => { if (disabled || !sends || !available) stopWaiting(); }, [disabled, sends, available]);
  useEffect(() => () => clearInterval(refs.waiting.current), []);
  useEffect(() => {
    if (refs.listening.current || refs.barge.current?.isCapturing() || refs.wake.current?.isCapturing()) refs.drop.current = true;
    stop(); stopWaiting(); stopReading();
    if (!(dictationState.mode && returnToWakeStandby())) setVoiceMode(false);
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
  }, [dictationVersion, dictationState.mode, available, disabled, state.phase, voiceRead.speaking, turnRunning]);

  const wakeBtnRef = useRef<HTMLButtonElement | null>(null);
  const micEqRef = useRef<HTMLSpanElement | null>(null);
  const recording = state.phase === 'recording', handsFree = dictationState.mode || dictationState.wakeActive;
  const liveMicEq = available && recording && (handsFree || refs.listening.current);
  useEffect(() => wakeOffered ? registerWakePulseTarget(wakeBtnRef.current) : undefined, [wakeOffered]);
  useEffect(() => liveMicEq ? registerMicLevelTarget(micEqRef.current) : undefined, [liveMicEq]);

  if (!available && !voiceRead.speaking) return null;
  return <>
    {available && <span className="composer-voice-controls">
      {wakeOffered && <button ref={wakeBtnRef} type="button" id="wake-toggle"
        className={'icon promptbar-btn composer-wake' + (wakeOn ? ' wake-on' : '')}
        aria-pressed={wakeOn}
        aria-label="Wake word"
        title={wakeOn ? `Wake word "${activePhrase}" is on. Click to turn off.` : `Turn on wake word ("${activePhrase}").`}
        disabled={disabled || state.phase === 'sending' || Boolean(dictationState.activeEnrollSession)}
        onClick={() => {
          if (wakeOn) {
            if (dictationState.mode) setVoiceMode(false);
            setWakeStandby(false, '', true);
          } else {
            setWakeStandby(true, '', true);
          }
        }}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
          <circle cx="12" cy="12" r="2"/>
          <path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.82a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14"/>
        </svg>
      </button>}
      <button type="button" id="dictate" className={'icon promptbar-btn composer-mic' + (recording ? ' recording' : '') + (handsFree ? ' voice-on' : '')}
        aria-pressed={recording} aria-label={recording ? 'Recording. Click to stop' : 'Start dictation'}
        title={recording ? 'Click to stop dictating.' : 'Click to dictate, or hold Space. The text goes into the message box for you to check.'}
        disabled={disabled || state.phase === 'sending'}
        onClick={() => { if (recording || refs.held.current) stop(); else void start(); }}>
        {recording
          ? <span ref={liveMicEq ? micEqRef : null} className="promptbar-eq" aria-hidden="true"><span/><span/><span/></span>
          : <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>}</button>
    </span>}
    <DictationStatusBar state={state} listening={refs.listening.current} handsFree={handsFree}
      voiceRead={voiceRead} interrupt={interrupt} turnRunning={turnRunning}
      wakeLoading={wakeLoading} wakeStage={wakeStage} wakeProgress={wakeProgress} wakeSuspended={wakeSuspended} activePhrase={activePhrase}
      onStopWaiting={stopWaiting}/>
  </>;
});
