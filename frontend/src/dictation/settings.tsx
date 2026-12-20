/* Account page UI choices for dictation, auto-send, interruption, and wake-word training. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {
  NO_SPEECH_SECONDS, PAUSE_SECONDS, SEND_DELAYS, setInterruptsReading, setNoSpeechSeconds,
  setNoiseFilterLevel, setPauseSeconds, setSendDelaySeconds, setSendsDictation, setWakePhrase,
  useInterruptsReading, useNoSpeechSeconds, useNoiseFilterLevel, usePauseSeconds,
  useSendDelaySeconds, useSendsDictation, useWakePhrase, wakePhrase, wakeWordEnabled, type NoiseFilterLevel,
} from '../read-aloud';
import {wakeWordSupported} from '../voice-wake';
import {MAX_WAKE_PHRASE_CHARS, WAKE_PHRASE, isValidWakePhrase} from '../wake-match';
import {REQUIRED_ENROLL_SAMPLES, clearWakeTemplates, subscribeWakeTemplates, wakeTemplateCount} from '../wake-templates';
import {
  beginWakeTraining, cancelWakeTraining, formatDuration,
  setEnrollStatus, setWakeStandby, useVoiceSnapshot,
} from './store';

/* The Account page choices for dictation and voice mode, for a member whose company has dictation on. */
export function DictationSettings() {
  const snapshot = useVoiceSnapshot();
  const send = useSendsDictation();
  const interrupt = useInterruptsReading();
  const sendDelay = useSendDelaySeconds();
  const pause = usePauseSeconds();
  const idleTimeout = useNoSpeechSeconds();
  const noiseFilter = useNoiseFilterLevel();
  const phrase = useWakePhrase();
  const trainedCount = useSyncExternalStore(subscribeWakeTemplates, () => wakeTemplateCount(phrase));
  const isDefaultPhrase = phrase.toLowerCase() === WAKE_PHRASE.toLowerCase();
  const isTrained = trainedCount >= REQUIRED_ENROLL_SAMPLES;
  const enrolling = snapshot.mode === 'enrolling';
  const [phraseDraft, setPhraseDraft] = useState(phrase);
  useEffect(() => { setPhraseDraft(phrase); }, [phrase]);
  const commitPhrase = () => {
    const trimmed = phraseDraft.trim();
    if (!trimmed) { setPhraseDraft(setWakePhrase('')); return; }
    if (!isValidWakePhrase(trimmed)) { setPhraseDraft(phrase); return; }
    setPhraseDraft(setWakePhrase(trimmed));
  };
  const wakeChecked = snapshot.mode === 'standby' || (snapshot.mode === 'handsfree' && wakeWordEnabled());
  const noiseSummary = noiseFilter === 'quiet' ? 'quiet sensitivity' : noiseFilter === 'noisy' ? 'noisy sensitivity' : 'normal sensitivity';
  return <section className="account-section dictation-settings" aria-labelledby="dictation-settings-title">
    <h4 id="dictation-settings-title">Dictation</h4>
    <label className="check"><input type="checkbox" id="dictation-send" checked={send}
      onChange={event => setSendsDictation(event.target.checked)}/>
      <span>Auto-send dictation<small className="muted">{sendDelay === 0
        ? ' · when the message box is empty, sends immediately once you pause or release'
        : ` · when the message box is empty, sends automatically after ${formatDuration(sendDelay)} once you pause or release; click Edit or type to cancel`}</small></span></label>
    {snapshot.enabled && snapshot.wakeAllowed && wakeWordSupported() && <>
      <label className="check"><input type="checkbox" id="voice-wake-word" checked={wakeChecked}
        onChange={event => setWakeStandby(event.target.checked, '', true)}/>
        <span>Always-on wake word (&ldquo;{phrase}&rdquo;)<small className="muted"> · listens locally in your browser with no audio sent until you say &ldquo;{phrase}&rdquo;</small></span></label>
      {(wakeChecked || enrolling) && <div className="voice-wake-sub">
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
                  <span id="voice-wake-train-status" className="muted small">{snapshot.enrollStatus}</span>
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
                        if (!res.ok) setEnrollStatus(res.reason);
                      }}>
                      {isTrained ? 'Retrain' : `Train (${REQUIRED_ENROLL_SAMPLES} samples)`}
                    </button>
                    {isTrained && <button type="button" className="secondary small-button" id="voice-wake-train-clear"
                      onClick={() => clearWakeTemplates(phrase)}>Clear</button>}
                  </>}
          </span></div>
        {!enrolling && snapshot.enrollStatus && <p className="muted small" role="status">{snapshot.enrollStatus}</p>}
      </div>}
    </>}
    <label className="check"><input type="checkbox" id="voice-interrupt" checked={interrupt}
      onChange={event => setInterruptsReading(event.target.checked)}/>
      <span>Interrupt talk-back by speaking<small className="muted"> · in voice mode, speaking stops read-aloud and sends your follow-up into the active reply; say &ldquo;stop&rdquo; or &ldquo;cancel&rdquo; to end it (works best with company voice or headphones)</small></span></label>
    <details className="voice-advanced">
      <summary>Timing &amp; sensitivity <span className="muted small">· {formatDuration(pause)} pause · {sendDelay === 0 ? 'instant send' : `${formatDuration(sendDelay)} send delay`} · {formatDuration(idleTimeout)} idle · {noiseSummary}</span></summary>
      <div className="voice-advanced-body">
        <label className="read-aloud-row"><span>Pause to finish</span>
          <select id="voice-pause" value={String(pause)}
            onChange={event => setPauseSeconds(Number(event.target.value))}>
            {PAUSE_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
          </select>
          <small className="muted read-aloud-hint">Silence after you finish speaking before Dezk stops recording and transcribes.</small></label>
        <label className="read-aloud-row"><span>Auto-send delay</span>
          <select id="dictation-send-delay" value={String(sendDelay)}
            onChange={event => setSendDelaySeconds(Number(event.target.value))}>
            {SEND_DELAYS.map(value => <option key={value} value={String(value)}>
              {value === 0 ? 'Immediately (0 seconds)' : formatDuration(value)}
            </option>)}
          </select>
          <small className="muted read-aloud-hint">Wait after transcription before sending automatically so you can click Edit or type to cancel (0 seconds sends immediately).</small></label>
        <label className="read-aloud-row"><span>Idle timeout</span>
          <select id="voice-timeout" value={String(idleTimeout)}
            onChange={event => setNoSpeechSeconds(Number(event.target.value))}>
            {NO_SPEECH_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
          </select>
          <small className="muted read-aloud-hint">How long voice mode waits for you to start speaking before turning off (or returning to wake-word standby).</small></label>
        <label className="read-aloud-row"><span>Background noise filtering</span>
          <select id="voice-noise-filter" value={noiseFilter}
            onChange={event => setNoiseFilterLevel(event.target.value as NoiseFilterLevel)}>
            <option value="quiet">Quiet room (more sensitive)</option>
            <option value="normal">Normal (default)</option>
            <option value="noisy">Noisy room (stricter)</option>
          </select>
          <small className="muted read-aloud-hint">Adjusts how easily voice mode, wake standby, and interruption ignore room noise.</small></label>
      </div>
    </details>
  </section>;
}

/* The Account page choice on its own, for the browser tests. */
export function mountDictationSettings(root: HTMLElement) {
  const view = createRoot(root);
  view.render(<DictationSettings/>);
  return {clear: () => view.unmount()};
}
