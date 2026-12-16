/* React hooks for wake-word standby monitoring, voice barge-in monitoring, and desktop Space push-to-talk. */
import {useEffect, useRef, useState} from 'react';
import {autoRead, holdReading, readAloudOffered, speakWakeGreeting, stopReading, wakeWordEnabled} from '../read-aloud';
import {bargeInSupported, terminateVadWorker} from '../vad-worker-client';
import {type BargeSession, startBargeMonitor} from '../voice-barge';
import {type WakeLoadStage, type WakeSession, startWakeMonitor, wakeWordSupported} from '../voice-wake';
import {playVoiceWakeCue} from './cues';
import {pulseWakeHit, reportMicLevel, resetMicLevel} from './mic-level';
import type {DictationUiState, MeterHandle, MicLatestCallbacks, MicRefs, RecordingActions} from './types';
import {MAX_SECONDS, dictationState, setVoiceMode, setWakeStandby, shouldReturnToWakeStandby, voiceModeSupported} from './state';

export function useMicRefs(draft: number, text: string, latest: MicLatestCallbacks): MicRefs {
  const refs: MicRefs = {
    recorder: useRef<MediaRecorder | null>(null), started: useRef(0), timer: useRef(0), held: useRef(false),
    armed: useRef(false), skipInitialArm: useRef(false), meter: useRef<MeterHandle | null>(null),
    barge: useRef<BargeSession | null>(null), wake: useRef<WakeSession | null>(null),
    listening: useRef(false), drop: useRef(false), shown: useRef(draft), origin: useRef(draft),
    press: useRef(0), waiting: useRef(0), box: useRef(text), latest: useRef(latest),
  };
  refs.box.current = text;
  refs.latest.current = latest;
  refs.shown.current = draft;
  return refs;
}

export function useWakeMonitor(params: {
  available: boolean;
  disabled: boolean;
  voiceSpeaking: boolean;
  turnRunning: boolean;
  phase: DictationUiState['phase'];
  noticeError: boolean;
  refs: MicRefs;
  actions: RecordingActions;
}) {
  const {available, disabled, voiceSpeaking, turnRunning, phase, noticeError, refs, actions} = params;
  const [wakeLoading, setWakeLoading] = useState(false);
  const [wakeStage, setWakeStage] = useState<WakeLoadStage>('');
  const [wakeProgress, setWakeProgress] = useState<number | null>(null);
  const [wakeSuspended, setWakeSuspended] = useState(false);
  const restoredWake = useRef(false);
  const {mode, wakeActive, wakeAllowed} = dictationState;

  const cancelWake = (terminate = false) => {
    if (!refs.wake.current) { if (terminate && !dictationState.mode) terminateVadWorker(); return; }
    const wasCapturing = refs.wake.current.isCapturing();
    const session = refs.wake.current;
    refs.wake.current = null;
    if (dictationState.activeWakeSession === session) dictationState.activeWakeSession = null;
    session.cancel(terminate);
    resetMicLevel();
    setWakeLoading(false);
    setWakeStage('');
    setWakeProgress(null);
    setWakeSuspended(false);
    if (!wasCapturing) return;
    refs.listening.current = false; refs.drop.current = false;
    holdReading(false);
    actions.setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
  };

  useEffect(() => {
    if (restoredWake.current || !available || !wakeAllowed || !wakeWordSupported()) return;
    const timer = window.setTimeout(() => {
      restoredWake.current = true;
      if (!dictationState.mode && !dictationState.wakeActive && !document.hidden && wakeWordEnabled()) {
        setWakeStandby(true, '', false);
      }
    }, 250);
    return () => window.clearTimeout(timer);
  }, [available, wakeAllowed]);

  useEffect(() => {
    if (wakeActive) actions.setState(current => current.phase === 'notice' ? {phase: 'idle'} : current);
    else {
      if (refs.wake.current?.isCapturing()) refs.drop.current = true;
      cancelWake(!dictationState.mode);
    }
  }, [wakeActive]);

  // ADR 0312: local always-on wake-word standby when explicitly enabled and neither reading nor running a turn.
  useEffect(() => {
    const wantWake = wakeActive && wakeAllowed && available && !mode && !voiceSpeaking && !turnRunning
      && !document.hidden && !disabled && (phase === 'idle' || (phase === 'notice' && !noticeError)) && !refs.recorder.current
      && !refs.barge.current?.isCapturing() && wakeWordSupported();
    if (!wantWake) {
      if (refs.wake.current && !refs.wake.current.isCapturing()) cancelWake((!wakeActive && !mode) || !wakeAllowed || !available);
      return;
    }
    if (refs.barge.current) actions.cancelBarge();
    if (refs.wake.current) return;
    setWakeLoading(true);
    setWakeStage('');
    setWakeProgress(null);
    setWakeSuspended(false);
    const session = startWakeMonitor({
      maxSeconds: MAX_SECONDS,
      onLoadProgress: (stage, percent) => {
        if (refs.wake.current !== session) return;
        setWakeStage(stage);
        setWakeProgress(percent);
      },
      onReady: ok => {
        if (refs.wake.current !== session) return;
        setWakeLoading(!ok);
        if (ok) { setWakeStage(''); setWakeProgress(null); }
      },
      onLevel: reportMicLevel,
      onAudioState: suspended => {
        if (refs.wake.current !== session) return;
        setWakeSuspended(suspended);
        if (suspended) resetMicLevel();
      },
      onWake: () => {
        if (refs.wake.current !== session) return;
        pulseWakeHit();
        refs.armed.current = false;
        actions.stopWaiting();
        refs.origin.current = refs.shown.current;
        refs.listening.current = true;
        refs.drop.current = false;
        dictationState.ended = '';
        playVoiceWakeCue();
        // Mute read-aloud immediately on speech onset, but keep any running turn alive until we hear
        // whether the member is cancelling ("stop"/"cancel") or adding a follow-up.
        stopReading(false, true);
        holdReading(true);
        refs.latest.current.onWarmup?.();
        actions.setState({phase: 'recording', seconds: 0});
      },
      onTick: seconds => actions.setState(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => actions.setState(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onWakeOnly: () => {
        if (refs.wake.current !== session) return false;
        if (!autoRead() || !readAloudOffered() || !voiceModeSupported()) return false;
        refs.wake.current = null;
        if (dictationState.activeWakeSession === session) dictationState.activeWakeSession = null;
        session.cancel(false);
        setWakeLoading(false);
        setWakeStage('');
        setWakeProgress(null);
        setWakeSuspended(false);
        refs.listening.current = false;
        stopReading(false);
        holdReading(false);
        actions.setState({phase: 'idle'});
        refs.skipInitialArm.current = true;
        setVoiceMode(true);
        if (!speakWakeGreeting()) refs.skipInitialArm.current = false;
        return true;
      },
      onCommandTimeout: () => {
        if (refs.wake.current !== session) return;
        refs.listening.current = false;
        holdReading(false);
        actions.setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
      },
      onClip: (blob, seconds, stripMode) => {
        refs.wake.current = null;
        if (dictationState.activeWakeSession === session) dictationState.activeWakeSession = null;
        setWakeLoading(false);
        setWakeStage('');
        setWakeProgress(null);
        setWakeSuspended(false);
        refs.listening.current = false;
        holdReading(false);
        if (refs.origin.current !== refs.shown.current || refs.drop.current) {
          refs.drop.current = false; actions.setState({phase: 'idle'}); return;
        }
        actions.submitClip(blob, seconds, false, stripMode, true);
      },
      onTranscript: (raw, stripMode) => {
        refs.wake.current = null;
        if (dictationState.activeWakeSession === session) dictationState.activeWakeSession = null;
        setWakeLoading(false);
        setWakeStage('');
        setWakeProgress(null);
        setWakeSuspended(false);
        refs.listening.current = false;
        holdReading(false);
        if (refs.origin.current !== refs.shown.current || refs.drop.current) {
          refs.drop.current = false; actions.setState({phase: 'idle'}); return;
        }
        actions.deliverTranscript(raw, false, stripMode, true);
      },
      onEnded: reason => {
        if (refs.wake.current !== session) return;
        refs.wake.current = null;
        if (dictationState.activeWakeSession === session) dictationState.activeWakeSession = null;
        resetMicLevel();
        setWakeLoading(false);
        setWakeStage('');
        setWakeProgress(null);
        setWakeSuspended(false);
        refs.listening.current = false;
        holdReading(false);
        actions.setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
        if (reason) setWakeStandby(false, reason);
      },
    });
    refs.wake.current = session;
    dictationState.activeWakeSession = session;
  }, [wakeActive, wakeAllowed, available, mode, voiceSpeaking, turnRunning, disabled, phase]);

  return {wakeLoading, wakeStage, wakeProgress, wakeSuspended, cancelWake};
}

export function useBargeMonitor(params: {
  available: boolean;
  disabled: boolean;
  interrupt: boolean;
  voiceSpeaking: boolean;
  turnRunning: boolean;
  phase: DictationUiState['phase'];
  noticeError: boolean;
  refs: MicRefs;
  actions: RecordingActions;
}) {
  const {available, disabled, interrupt, voiceSpeaking, turnRunning, phase, noticeError, refs, actions} = params;
  const {mode, wakeActive} = dictationState;

  // Voice barge-in: monitor with local Silero VAD during read-aloud or an in-flight turn when voice mode or wake standby and interrupt are on.
  useEffect(() => {
    const wantBarge = (mode || wakeActive) && available && interrupt && (voiceSpeaking || turnRunning)
      && !document.hidden && !disabled && (phase === 'idle' || (phase === 'notice' && !noticeError)) && !refs.recorder.current
      && !refs.wake.current && bargeInSupported();
    if (!wantBarge) {
      if (refs.barge.current && !refs.barge.current.isCapturing()) actions.cancelBarge();
      return;
    }
    if (refs.barge.current) return;
    const session = startBargeMonitor({
      maxSeconds: MAX_SECONDS,
      onLevel: reportMicLevel,
      onInterrupt: () => {
        refs.armed.current = false;
        actions.stopWaiting();
        refs.origin.current = refs.shown.current;
        refs.listening.current = true;
        refs.drop.current = false;
        dictationState.ended = '';
        // Mute read-aloud immediately on speech onset, but keep any running turn alive until we hear
        // whether the member is cancelling ("stop"/"cancel") or adding a follow-up.
        stopReading(false, true);
        holdReading(true);
        refs.latest.current.onWarmup?.();
        actions.setState({phase: 'recording', seconds: 0});
      },
      onTick: seconds => actions.setState(current => current.phase === 'recording' ? {...current, seconds} : current),
      onPreview: (preview, live) => actions.setState(current => current.phase === 'recording' ? {...current, preview, live: !!live} : current),
      onClip: (blob, seconds) => {
        refs.barge.current = null;
        refs.listening.current = false;
        holdReading(false);
        if (refs.origin.current !== refs.shown.current || refs.drop.current) {
          refs.drop.current = false; actions.setState({phase: 'idle'}); return;
        }
        actions.submitClip(blob, seconds, dictationState.mode, false, false, true);
      },
      onTranscript: raw => {
        refs.barge.current = null;
        refs.listening.current = false;
        holdReading(false);
        if (refs.origin.current !== refs.shown.current || refs.drop.current) {
          refs.drop.current = false; actions.setState({phase: 'idle'}); return;
        }
        actions.deliverTranscript(raw, dictationState.mode, false, false, true);
      },
      onEnded: () => {
        // A session that was cancelled or replaced leaves the newer recording's state alone.
        if (refs.barge.current !== session) return;
        refs.barge.current = null;
        resetMicLevel();
        refs.listening.current = false;
        holdReading(false);
        actions.setState(current => current.phase === 'recording' ? {phase: 'idle'} : current);
      },
    });
    refs.barge.current = session;
  }, [mode, wakeActive, available, interrupt, voiceSpeaking, turnRunning, disabled, phase, noticeError]);
}

// Hold Space on a desktop, when no text field, button or menu has focus; a hidden page ends the recording.
export function useDictationShortcuts(params: {
  available: boolean;
  refs: MicRefs;
  start: () => void;
  stop: () => void;
  cancelWake: (terminate?: boolean) => void;
}) {
  const {available, refs, start, stop, cancelWake} = params;
  const resumeWakeOnVisible = useRef(false);
  const actionsRef = useRef({start, stop, cancelWake});
  actionsRef.current = {start, stop, cancelWake};
  useEffect(() => {
    if (!available) { resumeWakeOnVisible.current = false; return; }
    const typing = (target: EventTarget | null) => target instanceof HTMLElement
      && (target.isContentEditable || !!target.closest('input, textarea, select, button, a, [role="menu"], [role="dialog"], iframe'));
    const down = (event: KeyboardEvent) => {
      if (event.code !== 'Space' || event.repeat || event.ctrlKey || event.metaKey || event.altKey || typing(event.target)) return;
      event.preventDefault(); actionsRef.current.start();
    };
    const up = (event: KeyboardEvent) => { if (event.code === 'Space' && refs.held.current) { event.preventDefault(); actionsRef.current.stop(); } };
    // A hidden page ends a recording; voice mode and wake standby stop so a background tab never listens.
    // Returning to the tab resumes wake-word standby automatically when it was active or armed to return.
    const onVisibility = () => {
      if (document.hidden) {
        const shouldResumeWake = (dictationState.wakeActive || shouldReturnToWakeStandby()) && wakeWordEnabled();
        if (refs.listening.current || refs.wake.current?.isCapturing()) refs.drop.current = true;
        actionsRef.current.stop();
        actionsRef.current.cancelWake(true);
        terminateVadWorker();
        if (dictationState.mode) setVoiceMode(false, 'Voice mode is off: Dezk went to the background. Type /voice to start it again.');
        if (dictationState.wakeActive) setWakeStandby(false, 'Wake-word standby is off: Dezk went to the background. Type /voice wake on to start it again.');
        if (shouldResumeWake) resumeWakeOnVisible.current = true;
        return;
      }
      if (!resumeWakeOnVisible.current) return;
      resumeWakeOnVisible.current = false;
      if (!dictationState.mode && !dictationState.wakeActive && wakeWordEnabled()) {
        setWakeStandby(true, '', false);
      }
    };
    document.addEventListener('keydown', down); document.addEventListener('keyup', up);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      document.removeEventListener('keydown', down); document.removeEventListener('keyup', up);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [available, refs]);
}
