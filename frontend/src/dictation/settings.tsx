/* Account page UI choices for dictation, auto-send, interruption, and wake-word training. */
import {useEffect, useState, useSyncExternalStore} from 'react';
import {createRoot} from 'react-dom/client';
import {
  NO_SPEECH_SECONDS, PAUSE_SECONDS, SEND_DELAYS, setInterruptsReading, setNoSpeechSeconds,
  setNoiseFilterLevel, setPauseSeconds, setSendDelaySeconds, setSendsDictation, setWakePhrase,
  useInterruptsReading, useNoSpeechSeconds, useNoiseFilterLevel, usePauseSeconds,
  useSendDelaySeconds, useSendsDictation, useWakePhrase, wakePhrase, wakeWordEnabled, type NoiseFilterLevel,
} from '../read-aloud';
import {InfoTip} from '../info-tip';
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
  return <section className="account-section dictation-settings" aria-labelledby="dictation-settings-title">
    <h4 id="dictation-settings-title" className="voice-group-title">Dictation</h4>
    <div className="voice-card">
      <label className="check voice-row voice-toggle-row">
        <input type="checkbox" id="dictation-send" checked={send}
          onChange={event => setSendsDictation(event.target.checked)}/>
        <span className="voice-row-info">
          <span className="voice-row-label-line">
            <strong className="voice-row-title">Auto-send dictation</strong>
            <InfoTip text={sendDelay === 0
              ? 'When the message box is empty, sends immediately once you pause or release.'
              : `When the message box is empty, sends automatically after ${formatDuration(sendDelay)} once you pause or release. Click Edit or type to cancel.`}/>
          </span>
        </span>
      </label>
      {snapshot.enabled && snapshot.wakeAllowed && wakeWordSupported() && <>
        <label className="check voice-row voice-toggle-row">
          <input type="checkbox" id="voice-wake-word" checked={wakeChecked}
            onChange={event => setWakeStandby(event.target.checked, '', true)}/>
          <span className="voice-row-info">
            <span className="voice-row-label-line">
              <strong className="voice-row-title">Always-on wake word</strong>
              <InfoTip text={`Listens locally in your browser with no audio sent until you say "${phrase}".`}/>
            </span>
          </span>
        </label>
        {(wakeChecked || enrolling) && <div className="voice-wake-sub">
          <div className="voice-row">
            <div className="voice-row-info">
              <label className="voice-row-title" htmlFor="voice-wake-phrase">Wake phrase</label>
            </div>
            <div className="voice-row-control">
              <input type="text" id="voice-wake-phrase" className="voice-pill-input" value={phraseDraft} maxLength={MAX_WAKE_PHRASE_CHARS}
                placeholder={WAKE_PHRASE} aria-label="Wake phrase"
                onChange={event => setPhraseDraft(event.target.value)}
                onBlur={commitPhrase}
                onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); commitPhrase(); } }}/>
              {phrase !== WAKE_PHRASE && <button type="button" className="secondary small-button" id="voice-wake-phrase-reset"
                onClick={() => setPhraseDraft(setWakePhrase(''))}>Reset</button>}
            </div>
          </div>
          <div className="voice-row">
            <div className="voice-row-info">
              <span className="voice-row-title">Wake training</span>
            </div>
            <div className="voice-row-control">
              <span id="voice-wake-train-status" className="voice-inline-status">
                {enrolling
                  ? snapshot.enrollStatus
                  : isDefaultPhrase
                    ? 'Built-in model'
                    : isTrained ? `Trained (${trainedCount})` : 'Not trained'}
              </span>
              {enrolling
                ? <button type="button" className="secondary small-button" id="voice-wake-train-cancel"
                    onClick={cancelWakeTraining}>Cancel</button>
                : !isDefaultPhrase && <>
                    <button type="button" className="secondary small-button" id="voice-wake-train"
                      onClick={() => {
                        commitPhrase();
                        const res = beginWakeTraining(wakePhrase());
                        if (!res.ok) setEnrollStatus(res.reason);
                      }}>
                      {isTrained ? 'Retrain' : `Train (${REQUIRED_ENROLL_SAMPLES})`}
                    </button>
                    {isTrained && <button type="button" className="secondary small-button" id="voice-wake-train-clear"
                      onClick={() => clearWakeTemplates(phrase)}>Clear</button>}
                  </>}
            </div>
          </div>
          {!enrolling && snapshot.enrollStatus && <p className="voice-card-note muted small" role="status">{snapshot.enrollStatus}</p>}
        </div>}
      </>}
      <label className="check voice-row voice-toggle-row">
        <input type="checkbox" id="voice-interrupt" checked={interrupt}
          onChange={event => setInterruptsReading(event.target.checked)}/>
        <span className="voice-row-info">
          <span className="voice-row-label-line">
            <strong className="voice-row-title">Interrupt by speaking</strong>
            <InfoTip text='In voice mode, speaking stops read-aloud and sends your follow-up into the active reply. Say "stop" or "cancel" to end it. Works best with company voice or headphones.'/>
          </span>
        </span>
      </label>
    </div>
    <details className="voice-advanced">
      <summary className="voice-advanced-summary">
        <strong className="voice-row-title">Timing &amp; sensitivity</strong>
        <svg className="voice-advanced-chev" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="m6 9 6 6 6-6"/>
        </svg>
      </summary>
      <div className="voice-advanced-body">
        <div className="voice-row">
          <div className="voice-row-info">
            <span className="voice-row-label-line">
              <label className="voice-row-title" htmlFor="voice-pause">Pause to finish</label>
              <InfoTip text="Silence after you finish speaking before Dezk stops recording and transcribes."/>
            </span>
          </div>
          <div className="voice-row-control">
            <select id="voice-pause" className="voice-pill-select" value={String(pause)}
              onChange={event => setPauseSeconds(Number(event.target.value))}>
              {PAUSE_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
            </select>
          </div>
        </div>
        <div className="voice-row">
          <div className="voice-row-info">
            <span className="voice-row-label-line">
              <label className="voice-row-title" htmlFor="dictation-send-delay">Auto-send delay</label>
              <InfoTip text="Wait after transcription before sending automatically so you can click Edit or type to cancel (0 seconds sends immediately)."/>
            </span>
          </div>
          <div className="voice-row-control">
            <select id="dictation-send-delay" className="voice-pill-select" value={String(sendDelay)}
              onChange={event => setSendDelaySeconds(Number(event.target.value))}>
              {SEND_DELAYS.map(value => <option key={value} value={String(value)}>
                {value === 0 ? 'Immediately (0 seconds)' : formatDuration(value)}
              </option>)}
            </select>
          </div>
        </div>
        <div className="voice-row">
          <div className="voice-row-info">
            <span className="voice-row-label-line">
              <label className="voice-row-title" htmlFor="voice-timeout">Idle timeout</label>
              <InfoTip text="How long voice mode waits for you to start speaking before turning off (or returning to wake-word standby)."/>
            </span>
          </div>
          <div className="voice-row-control">
            <select id="voice-timeout" className="voice-pill-select" value={String(idleTimeout)}
              onChange={event => setNoSpeechSeconds(Number(event.target.value))}>
              {NO_SPEECH_SECONDS.map(value => <option key={value} value={String(value)}>{formatDuration(value)}</option>)}
            </select>
          </div>
        </div>
        <div className="voice-row">
          <div className="voice-row-info">
            <span className="voice-row-label-line">
              <label className="voice-row-title" htmlFor="voice-noise-filter">Background noise filtering</label>
              <InfoTip text="Adjusts how easily voice mode, wake standby, and interruption ignore room noise."/>
            </span>
          </div>
          <div className="voice-row-control">
            <select id="voice-noise-filter" className="voice-pill-select" value={noiseFilter}
              onChange={event => setNoiseFilterLevel(event.target.value as NoiseFilterLevel)}>
              <option value="quiet">Quiet room (more sensitive)</option>
              <option value="normal">Normal (default)</option>
              <option value="noisy">Noisy room (stricter)</option>
            </select>
          </div>
        </div>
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
