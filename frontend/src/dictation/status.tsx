/* Dictation status line and inline voice-mode controls beside the composer, rendered from VoiceSnapshot. */
import {useEffect, useRef} from 'react';
import {createPortal} from 'react-dom';
import {setAutoRead, setModeReading, stopReading} from '../read-aloud';
import {formatLivePreview} from '../speech-endpoint';
import {bargeInSupported} from '../vad-worker-client';
import {registerMicLevelTarget} from './mic-level';
import {MAX_SECONDS, cancelWakeTraining, clearDictationNotice, setVoiceMode, setWakeStandby} from './store';
import type {VoiceSnapshot} from './types';

function statusText(params: {
  snapshot: VoiceSnapshot;
  voiceRead: {offered: boolean; speaking: boolean; auto: boolean};
  interrupt: boolean;
  turnRunning: boolean;
  activePhrase: string;
}): string {
  const {snapshot, voiceRead, interrupt, turnRunning, activePhrase} = params;
  const {mode, ui, wake, enrollStatus, ended} = snapshot;
  const handsFree = mode === 'handsfree' || mode === 'standby';
  if (mode === 'enrolling') return enrollStatus;
  if (ui.phase === 'recording') {
    const listening = ui.source !== 'ptt';
    const previewText = ui.preview ? formatLivePreview(ui.preview) : '';
    const listenLabel = ui.live ? 'Listening (live)' : 'Listening';
    if (previewText) return `${listenLabel} · “${previewText}”`;
    return listening ? `${listenLabel}…` : `Recording · ${ui.seconds} s of ${MAX_SECONDS}`;
  }
  if (ui.phase === 'sending') return 'Turning speech into text…';
  if (ui.phase === 'notice') return ui.text;
  if (ui.phase === 'pending') return `Sending in ${ui.seconds} s`;
  if (handsFree) {
    if (voiceRead.speaking && interrupt && bargeInSupported()) return 'Reading · speak to interrupt';
    if (turnRunning && interrupt && bargeInSupported()) return 'Working · speak to steer, or say "stop"';
    if (mode === 'standby') {
      if (wake.loading) {
        if (wake.stage === 'mic') return 'Starting microphone…';
        if (typeof wake.progress === 'number' && wake.progress > 0) return `Loading wake word… ${wake.progress}%`;
        return 'Loading wake word…';
      }
      if (wake.suspended) return `Click anywhere to activate "${activePhrase}"`;
      return `Listening for "${activePhrase}"`;
    }
    return voiceRead.auto ? 'Voice mode · the microphone listens again after the reply' : 'Voice mode · read-back is off';
  }
  return ended;
}

export function DictationStatusBar({snapshot, voiceRead, interrupt, turnRunning, activePhrase, onStopWaiting, onResume, statusSlot, onStatus}: {
  snapshot: VoiceSnapshot;
  voiceRead: {offered: boolean; speaking: boolean; auto: boolean};
  interrupt: boolean;
  turnRunning: boolean;
  activePhrase: string;
  onStopWaiting: () => void;
  onResume?: () => void;
  statusSlot?: HTMLElement | null;
  onStatus?: (status: string) => void;
}) {
  const {mode, ui, wake, ended} = snapshot;
  const enrolling = mode === 'enrolling';
  const handsFree = mode === 'handsfree' || mode === 'standby';
  const capturing = ui.phase === 'recording';
  const errorNotice = ui.phase === 'notice' && ui.error;
  const showLiveMeter = !enrolling && (ui.phase === 'recording'
    || (handsFree && ui.phase === 'idle' && (
      (mode === 'standby' && !wake.loading && !wake.suspended)
      || (voiceRead.speaking && interrupt && bargeInSupported())
      || (turnRunning && interrupt && bargeInSupported())
    )));
  const meterRef = useRef<HTMLSpanElement | null>(null);
  useEffect(() => showLiveMeter ? registerMicLevelTarget(meterRef.current) : undefined, [showLiveMeter]);
  const status = statusText({snapshot, voiceRead, interrupt, turnRunning, activePhrase});
  const onStatusRef = useRef(onStatus);
  onStatusRef.current = onStatus;
  useEffect(() => { onStatusRef.current?.(status); }, [status]);
  const dismissible = Boolean(!enrolling && !capturing && !handsFree && ((ui.phase === 'notice' && !ui.error) || (ui.phase === 'idle' && ended)));
  const showReadAloudBar = Boolean(!enrolling && !handsFree && voiceRead.auto && voiceRead.offered && ui.phase === 'idle' && !status);
  const node = <>
    <p id="dictation-status"
      className={'chat-command-notice composer-dictation' + (errorNotice ? ' refused' : '')
        + (capturing ? ' is-recording' : handsFree && !errorNotice ? ' is-live' : '')}
      role="status" aria-live="polite" hidden={!status}>
      <span className="composer-dictation-text">
        {showLiveMeter
          ? <span ref={meterRef} className="voice-live-meter" data-audio="quiet" aria-hidden="true"><span/><span/><span/><span/></span>
          : (capturing || (handsFree && !errorNotice) || enrolling) && <span className={'composer-dictation-dot' + (capturing ? ' recording' : '')} aria-hidden="true"/>}
        {status}
      </span>
      <span className="composer-dictation-actions">
        {enrolling && <button type="button" id="voice-wake-train-cancel-bar" className="secondary small-button"
          onClick={cancelWakeTraining}>Cancel</button>}
        {!enrolling && ui.phase === 'pending' && <button type="button" id="dictation-edit" className="secondary small-button"
          onClick={onStopWaiting}>Edit</button>}
        {!enrolling && handsFree && ui.phase !== 'pending' && voiceRead.offered && <button type="button" id="voice-read-toggle"
          className="secondary small-button" aria-pressed={voiceRead.auto}
          onClick={() => { const next = !voiceRead.auto; setAutoRead(next); if (next) setModeReading(true); }}>
          {voiceRead.auto ? 'Read-back: On' : 'Read-back: Off'}</button>}
        {!enrolling && handsFree && voiceRead.speaking && ui.phase === 'idle' && <button type="button" id="voice-stop-reading"
          className="secondary small-button" onClick={() => stopReading(true)}>Stop audio</button>}
        {onResume && !enrolling && mode === 'standby' && errorNotice && !turnRunning && !voiceRead.speaking
          && <button type="button" id="voice-wake-retry" className="secondary small-button"
            onClick={onResume}>Try again</button>}
        {onResume && !enrolling && mode === 'handsfree' && !turnRunning && !voiceRead.speaking
          && (ui.phase === 'idle' || ui.phase === 'notice')
          && <button type="button" id="voice-listen-now" className="secondary small-button"
            onClick={onResume}>Listen now</button>}
        {!enrolling && mode === 'handsfree' && ui.phase !== 'pending' && <button type="button" id="voice-mode-off" className="secondary small-button"
          onClick={() => setVoiceMode(false)}>Turn off voice mode</button>}
        {!enrolling && mode === 'standby' && ui.phase !== 'pending' && <button type="button" id="voice-wake-off" className="secondary small-button"
          onClick={() => setWakeStandby(false, '', true)}>Turn off</button>}
        {dismissible && <button type="button" className="icon composer-dictation-dismiss" aria-label="Dismiss voice notice"
          onClick={clearDictationNotice}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true" focusable="false">
            <path d="M4 4l8 8M12 4l-8 8"/>
          </svg>
        </button>}
      </span>
    </p>
    {showReadAloudBar && <p id="read-aloud-bar" className="chat-command-notice composer-dictation" role="status">
      <span className="composer-dictation-text">Read-aloud is on</span>
      <span className="composer-dictation-actions">
        <button type="button" id="voice-read-off" className="secondary small-button"
          onClick={() => { setAutoRead(false); stopReading(true); }}>Turn off read-aloud</button>
      </span>
    </p>}
  </>;
  return statusSlot ? createPortal(node, statusSlot) : node;
}
