/* Dictation status line and inline voice-mode controls beside the composer. */
import {useEffect, useRef} from 'react';
import {setAutoRead, setModeReading, stopReading} from '../read-aloud';
import {formatLivePreview} from '../speech-endpoint';
import {bargeInSupported} from '../vad-worker-client';
import type {WakeLoadStage} from '../voice-wake';
import {registerMicLevelTarget} from './mic-level';
import {MAX_SECONDS, cancelWakeTraining, dictationState, setVoiceMode, setWakeStandby} from './state';
import type {DictationUiState} from './types';

function statusText(params: {
  state: DictationUiState;
  listening: boolean;
  handsFree: boolean;
  voiceRead: {offered: boolean; speaking: boolean; auto: boolean};
  interrupt: boolean;
  turnRunning: boolean;
  wakeLoading: boolean;
  wakeStage: WakeLoadStage;
  wakeProgress: number | null;
  wakeSuspended: boolean;
  activePhrase: string;
}): string {
  const {state, listening, handsFree, voiceRead, interrupt, turnRunning, wakeLoading, wakeStage, wakeProgress, wakeSuspended, activePhrase} = params;
  if (dictationState.activeEnrollSession) return dictationState.enrollStatus;
  if (state.phase === 'recording') {
    const previewText = state.preview ? formatLivePreview(state.preview) : '';
    const listenLabel = state.live ? 'Listening (live)' : 'Listening';
    if (previewText) return `${listenLabel} · “${previewText}”`;
    return listening ? `${listenLabel} · pause when you are done` : `Recording · ${state.seconds} s of ${MAX_SECONDS}`;
  }
  if (state.phase === 'sending') return 'Turning speech into text…';
  if (state.phase === 'notice') return state.text;
  if (state.phase === 'pending') return `Sending in ${state.seconds} s`;
  if (handsFree) {
    if (voiceRead.speaking && interrupt && bargeInSupported()) return 'Reading · speak to interrupt';
    if (turnRunning && interrupt && bargeInSupported()) return 'Working · speak to steer, or say "stop"';
    if (dictationState.wakeActive) {
      if (wakeLoading) {
        if (wakeStage === 'mic') return 'Starting microphone…';
        if (typeof wakeProgress === 'number' && wakeProgress > 0) return `Loading wake word… ${wakeProgress}%`;
        return 'Loading wake word…';
      }
      if (wakeSuspended) return `Click anywhere to activate "${activePhrase}"`;
      return `Listening for "${activePhrase}"`;
    }
    return voiceRead.auto ? 'Voice mode · the microphone listens again after the reply' : 'Voice mode · read-back is off';
  }
  return voiceRead.speaking ? 'Reading reply aloud' : dictationState.ended;
}

export function DictationStatusBar({state, listening, handsFree, voiceRead, interrupt, turnRunning, wakeLoading, wakeStage, wakeProgress, wakeSuspended, activePhrase, onStopWaiting}: {
  state: DictationUiState;
  listening: boolean;
  handsFree: boolean;
  voiceRead: {offered: boolean; speaking: boolean; auto: boolean};
  interrupt: boolean;
  turnRunning: boolean;
  wakeLoading: boolean;
  wakeStage: WakeLoadStage;
  wakeProgress: number | null;
  wakeSuspended: boolean;
  activePhrase: string;
  onStopWaiting: () => void;
}) {
  const enrolling = Boolean(dictationState.activeEnrollSession);
  const showLiveMeter = !enrolling && (state.phase === 'recording'
    || (handsFree && state.phase === 'idle' && (
      (dictationState.wakeActive && !wakeLoading && !wakeSuspended)
      || (voiceRead.speaking && interrupt && bargeInSupported())
      || (turnRunning && interrupt && bargeInSupported())
    )));
  const meterRef = useRef<HTMLSpanElement | null>(null);
  useEffect(() => showLiveMeter ? registerMicLevelTarget(meterRef.current) : undefined, [showLiveMeter]);
  const status = statusText({
    state, listening, handsFree, voiceRead, interrupt, turnRunning, wakeLoading, wakeStage, wakeProgress, wakeSuspended, activePhrase,
  });
  return <p id="dictation-status" className={'chat-command-notice composer-dictation' + (state.phase === 'notice' && state.error ? ' refused' : '')}
    role="status" aria-live="polite" hidden={!status}>
    {showLiveMeter && <span ref={meterRef} className="voice-live-meter" data-audio="quiet" aria-hidden="true"><span/><span/><span/><span/></span>}{status}{enrolling && <> <button type="button" id="voice-wake-train-cancel-bar" className="secondary small-button"
      onClick={cancelWakeTraining}>Cancel</button></>}
    {!enrolling && state.phase === 'pending' && <> <button type="button" id="dictation-edit" className="secondary small-button"
      onClick={onStopWaiting}>Edit</button></>}
    {!enrolling && handsFree && state.phase !== 'pending' && voiceRead.offered && <> <button type="button" id="voice-read-toggle"
      className="secondary small-button" aria-pressed={voiceRead.auto}
      onClick={() => { const next = !voiceRead.auto; setAutoRead(next); if (next) setModeReading(true); }}>
      {voiceRead.auto ? 'Read-back: On' : 'Read-back: Off'}</button></>}
    {!enrolling && voiceRead.speaking && state.phase === 'idle' && <> <button type="button" id="voice-stop-reading"
      className="secondary small-button" onClick={() => stopReading(true)}>Stop audio</button></>}
    {!enrolling && dictationState.mode && state.phase !== 'pending' && <> <button type="button" id="voice-mode-off" className="secondary small-button"
      onClick={() => setVoiceMode(false)}>Turn off voice mode</button></>}
    {!enrolling && dictationState.wakeActive && state.phase !== 'pending' && <> <button type="button" id="voice-wake-off" className="secondary small-button"
      onClick={() => setWakeStandby(false, '', true)}>Turn off</button></>}</p>;
}
