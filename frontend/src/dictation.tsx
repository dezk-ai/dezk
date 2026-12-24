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
import {memo, type MutableRefObject, useEffect, useRef} from 'react';
import {
  useInterruptsReading, useSendsDictation, useVoiceReadState, useWakePhrase, useWakeWordEnabled,
} from './read-aloud';
import {wakeWordSupported} from './voice-wake';
import {registerVoiceCommand} from './dictation/commands';
import {voiceController} from './dictation/controller';
import {registerMicLevelTarget, registerWakePulseTarget} from './dictation/mic-level';
import {dictationSupported, useVoiceSnapshot, voiceMode} from './dictation/store';
import {DictationStatusBar} from './dictation/status';

function blurComposer(onlyWhenEmpty: boolean, emptyOverride?: boolean) {
  const active = document.activeElement;
  if (!(active instanceof HTMLTextAreaElement)) return;
  if (active.id !== 'chat-text' && active.id !== 'room-text') return;
  const empty = emptyOverride ?? !active.value;
  if (onlyWhenEmpty && !empty) return;
  active.blur();
}

export function focusAfterDictation(field: HTMLTextAreaElement | null, options?: {autoSend?: boolean}) {
  if (!field) return;
  const coarse = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    && window.matchMedia('(pointer: coarse)').matches;
  if (!options?.autoSend && !voiceMode() && !coarse) field.focus();
  else if (document.activeElement === field) field.blur();
}

export {playVoiceSendCue, playVoiceWakeCue} from './dictation/cues';
export {DictationSettings, mountDictationSettings} from './dictation/settings';
export {
  MAX_SECONDS,
  NO_SPEECH_MS,
  PAUSE_MS,
  SEND_DELAY_MS,
  beginWakeTraining,
  cancelWakeTraining,
  clearDictationNotice,
  dictationSupported,
  setDictation,
  setVoiceMode,
  setWakeStandby,
  setWakeWordPolicy,
  useVoiceListening,
  useVoiceMode,
  voiceMode,
  voiceModeSupported,
  wakeStandby,
} from './dictation/store';

registerVoiceCommand();

/* The microphone button beside Send. `onText` adds the transcript to the composer. `draft` names the draft that
 * the composer shows: when it changes (another conversation), a recording stops and its text is dropped. `text` is
 * the message box text, `attached` its files, and `onSend` sends it: with send on release, words that went into an
 * empty box are sent after SEND_DELAY_MS, unless the member changes the text or the files, selects Edit, turns the
 * choice off, or dictation goes away first. */
export const MicButton = memo(function MicButton({disabled, draft, onText, text, draftRef, subscribeDraft, attached, onSend, turnRunning = false, onInterrupt, onWarmup, statusSlot, onStatus}: {
  disabled: boolean; draft: number; onText: (text: string, options?: {autoSend?: boolean}) => void; text?: string; draftRef?: MutableRefObject<string>;
  subscribeDraft?: (listener: () => void) => () => void; attached: unknown;
  onSend: () => void; turnRunning?: boolean; onInterrupt?: () => void; onWarmup?: () => void;
  statusSlot?: HTMLElement | null; onStatus?: (status: string) => void;
}) {
  const snapshot = useVoiceSnapshot();
  const sends = useSendsDictation();
  const interrupt = useInterruptsReading();
  const voiceRead = useVoiceReadState();
  const activePhrase = useWakePhrase();
  const wakeEnabled = useWakeWordEnabled();

  const hostContext = {
    draft, text, draftRef, subscribeDraft, attached, disabled, turnRunning,
    voiceSpeaking: voiceRead.speaking, interrupt, sends,
    onText, onSend, onInterrupt, onWarmup,
  };
  useEffect(() => voiceController.attachHost(hostContext), []);
  useEffect(() => { voiceController.syncHost(hostContext); });

  const available = snapshot.enabled && dictationSupported();
  const wakeOffered = available && snapshot.wakeAllowed && wakeWordSupported();
  const voiceModeActive = snapshot.mode === 'handsfree';
  const wakeOn = snapshot.mode === 'standby' || (voiceModeActive && (snapshot.returnToWake || wakeEnabled));
  const recording = snapshot.ui.phase === 'recording';
  const handsFree = snapshot.mode === 'handsfree' || snapshot.mode === 'standby';
  const liveMicEq = available && snapshot.ui.phase === 'recording' && (handsFree || snapshot.ui.source !== 'ptt');
  const wakeBtnRef = useRef<HTMLButtonElement | null>(null);
  const micEqRef = useRef<HTMLSpanElement | null>(null);
  useEffect(() => wakeOffered ? registerWakePulseTarget(wakeBtnRef.current) : undefined, [wakeOffered]);
  useEffect(() => liveMicEq ? registerMicLevelTarget(micEqRef.current) : undefined, [liveMicEq]);
  useEffect(() => { if (voiceModeActive || recording) blurComposer(false); }, [voiceModeActive, recording]);
  useEffect(() => {
    if (!voiceRead.speaking) return;
    blurComposer(true, draftRef ? !draftRef.current : undefined);
    return subscribeDraft?.(() => {
      if (!draftRef?.current) blurComposer(true, true);
    });
  }, [voiceRead.speaking, subscribeDraft, draftRef]);
  const showReadAloudBar = Boolean(!handsFree && snapshot.mode !== 'enrolling' && voiceRead.auto && voiceRead.offered && snapshot.ui.phase === 'idle' && !snapshot.ended);
  if (!available && !showReadAloudBar) return null;

  return <>
    {available && <span className="composer-voice-controls">
      {wakeOffered && <button ref={wakeBtnRef} type="button" id="wake-toggle"
        className={'icon promptbar-btn composer-wake' + (wakeOn ? ' wake-on' : '')}
        aria-pressed={wakeOn}
        aria-label="Wake word"
        title={wakeOn ? `Wake word "${activePhrase}" is on. Click to turn off.` : `Turn on wake word ("${activePhrase}").`}
        disabled={disabled || snapshot.ui.phase === 'sending' || snapshot.mode === 'enrolling'}
        onClick={() => voiceController.onWakeToggleClick()}>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
          <circle cx="12" cy="12" r="2"/>
          <path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.82a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14"/>
        </svg>
      </button>}
      <button type="button" id="dictate"
        className={'icon promptbar-btn composer-mic' + (recording && !voiceModeActive ? ' recording' : '') + (voiceModeActive ? ' voice-on' : '')}
        aria-pressed={recording}
        aria-label={voiceModeActive ? 'Turn off voice mode' : recording ? 'Recording. Click to stop' : 'Start dictation'}
        title={voiceModeActive ? 'Turn off voice mode' : recording ? 'Click to stop dictating.' : 'Click to dictate, or hold Space. The text goes into the message box for you to check.'}
        disabled={disabled || snapshot.ui.phase === 'sending'}
        onClick={() => voiceController.onMicButtonClick()}>
        {recording
          ? <span ref={liveMicEq ? micEqRef : null} className="promptbar-eq" aria-hidden="true"><span/><span/><span/></span>
          : voiceModeActive
            ? <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true" focusable="false"><path d="M18 6L6 18M6 6l12 12"/></svg>
            : <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2M12 19v3"/></svg>}</button>
    </span>}
    <DictationStatusBar snapshot={snapshot} voiceRead={voiceRead} interrupt={interrupt} turnRunning={turnRunning}
      activePhrase={activePhrase} onStopWaiting={() => voiceController.stopWaiting()} onResume={() => voiceController.rearm()}
      statusSlot={statusSlot} onStatus={onStatus}/>
  </>;
});
