/* ADR 0305 section 4 and 4a: read-aloud with the browser's own speech synthesis.
 *
 * "Listen" on an agent reply and "Auto-read replies" speak the reply with a browser voice. Dezk makes no network call
 * for it. A local voice speaks on the device; an online voice sends the reply text to the browser vendor, so the voice
 * list marks it. The company setting "Browser voices" (local and online, local only, or off) limits the list; it is an
 * application guard, not a boundary.
 *
 * The member's voice, speed and Auto-read choice are a preference of this browser, kept under the member's own
 * local storage key; the server keeps none of them.
 * Speech stops when the member records, types, switches conversation, presses Stop reading, or leaves the page.
 * A browser speaks only after a tap on the page, so turning Auto-read on and each Send start an empty utterance.
 *
 * Slice 2: a company can choose its provider voice instead. Then Listen and Auto-read play audio that the host makes
 * from the stored reply with the company's key, one part after another (platformSpeechRead, /chat/speech), under the
 * same stop and tap rules; the browser voices are not used. The host, not this page, decides the text it speaks. */
import {createRoot} from 'react-dom/client';
import {memo, useMemo, useState, useSyncExternalStore} from 'react';
import {setAutoRead, setReadRate, speak, stopReading} from './read-aloud/engine';
import {
  chosenVoice,
  defaultProviderVoice,
  listedVoices,
  offeredVoices,
  providerVoiceChoices,
  providerVoiceOverride,
  readAloudOffered,
  readAloudState,
  readRate,
  savePreferences,
  setProviderVoiceChoice,
  subscribe,
  synth,
  useReadAloud,
} from './read-aloud/store';
import {speechText} from './read-aloud/text';
import {InfoTip} from './info-tip';
import {ProviderVoiceTestButton, SpeedSlider, VoicePicker, VoiceTestButton} from './read-aloud/voice-picker';
import {voiceDisplayName} from './voice-templates';

export {
  PART_CHARS,
  STREAM_FIRST_CLAUSE_CHARS,
  STREAM_FIRST_CLAUSE_WORDS,
  STREAM_FIRST_MIN_CHARS,
  STREAM_FIRST_MIN_WORDS,
  STREAM_FIRST_PART_CHARS,
  STREAM_MIN_CHARS,
  STREAM_MIN_WORDS,
  STREAM_PART_CHARS,
  isSilentIgnoreReply,
  replyText,
  speechParts,
  speechText,
  stableStreamingMarkdown,
  streamingMarkdownParts,
  streamingSpeechParts,
  type SpokenTurn,
} from './read-aloud/text';

export {
  DEFAULT_NOISE_FILTER,
  DEFAULT_NO_SPEECH,
  DEFAULT_PAUSE,
  DEFAULT_SEND_DELAY,
  NOISE_FILTER_LEVELS,
  NO_SPEECH_SECONDS,
  PAUSE_SECONDS,
  RATES,
  SEND_DELAYS,
  autoRead,
  chosenProviderVoice,
  chosenVoice,
  defaultProviderVoice,
  defaultVoice,
  interruptsReading,
  listedVoices,
  noSpeechSeconds,
  noiseFilterLevel,
  offeredVoices,
  onReplyRead,
  pauseSeconds,
  providerVoice,
  providerVoiceChoices,
  providerVoiceOverride,
  readAloudOffered,
  readAloudSupported,
  readRate,
  readingStartedAt,
  registerYieldListening,
  sendDelaySeconds,
  sendsDictation,
  setInterruptsReading,
  setNoSpeechSeconds,
  setNoiseFilterLevel,
  setPauseSeconds,
  setProviderVoiceChoice,
  setSendDelaySeconds,
  setSendsDictation,
  setWakePhrase,
  setWakeWordEnabled,
  subscribeReadAloud,
  useInterruptsReading,
  useNoSpeechSeconds,
  useNoiseFilterLevel,
  usePauseSeconds,
  useSendDelaySeconds,
  useSendsDictation,
  useVoiceReadState,
  useWakePhrase,
  useWakeWordEnabled,
  wakePhrase,
  wakeWordEnabled,
  type BrowserVoices,
  type NoiseFilterLevel,
} from './read-aloud/store';

export {
  WAKE_GREETING_TEXT,
  followTurns,
  forgetRunningReplies,
  holdReading,
  primeSpeech,
  readCompleted,
  replayLastReply,
  resumeSteeredReply,
  setAutoRead,
  setModeReading,
  setReadAloudCompany,
  setReadRate,
  speak,
  speakWakeGreeting,
  stopReading,
  syncReadAloudCompany,
} from './read-aloud/engine';

/* "Listen" on an agent reply; while that reply is spoken it is "Stop reading". It makes no request. */
export function useReplyListen(text: string, message: string) {
  const hasSpeech = useMemo(() => Boolean(text && speechText(text)), [text]);
  const snapshot = useSyncExternalStore(subscribe, () => {
    if (!hasSpeech || !readAloudOffered()) return '';
    const mine = readAloudState.speaking === message;
    const isLoading = readAloudState.loading === message;
    const online = !readAloudState.provider && chosenVoice()?.localService === false;
    return `${mine ? 1 : 0}${isLoading ? 1 : 0}${online ? 1 : 0}`;
  });
  return useMemo(() => {
    if (!snapshot) return null;
    return {mine: snapshot[0] === '1', isLoading: snapshot[1] === '1', online: snapshot[2] === '1'};
  }, [snapshot]);
}

export const ListenButton = memo(function ListenButton({text, message, conversation = ''}: {text: string; message: string; conversation?: string}) {
  const state = useReplyListen(text, message);
  if (!state) return null;
  const {mine, isLoading, online} = state;
  return <><button type="button" className={'quiet small-button chat-listen' + (isLoading ? ' is-loading' : '')}
    aria-pressed={mine} aria-busy={isLoading || undefined}
    aria-label={online && !mine ? 'Listen with an online voice' : undefined}
    onClick={() => mine ? stopReading(true) : speak(text, message, conversation)}>
    {isLoading && <span className="chat-listen-spin" aria-hidden="true"/>}
    {isLoading ? 'Loading…' : mine ? 'Stop reading' : 'Listen'}</button>
    {/* An online voice sends the text to the browser vendor; the member sees that at the control that starts it. */}
    {online && <small className="muted chat-listen-online" title="Your browser sends the reply text to the company that makes the browser. Account › Read aloud offers other voices.">
      online voice</small>}</>;
});

/* The Account page on its own, for the browser tests of its layout. */
export function mountReadAloudSettings(root: HTMLElement) {
  const view = createRoot(root);
  view.render(<ReadAloudSettings/>);
  return {clear: () => view.unmount()};
}

/* The Account page of the member's read-aloud choices on this device. */
export function ReadAloudSettings() {
  const {offered, auto} = useReadAloud();
  const [testError, setTestError] = useState('');
  const autoBox = <label className="check voice-row voice-toggle-row read-aloud-auto">
    <input type="checkbox" id="read-aloud-auto" checked={auto}
      onChange={event => setAutoRead(event.target.checked)}/>
    <span className="voice-row-info">
      <span className="voice-row-label-line">
        <strong className="voice-row-title">Auto-read replies</strong>
        <InfoTip text="Reads each new reply in the open conversation when it is complete."/>
      </span>
    </span>
  </label>;
  const rate = readRate();
  const speed = <div className="voice-row read-aloud-speed-row">
    <div className="voice-row-info">
      <label className="voice-row-title" htmlFor="read-aloud-rate">Speed</label>
    </div>
    <div className="voice-row-control voice-row-slider">
      <SpeedSlider value={rate} onChange={next => setReadRate(next)}/>
    </div>
  </div>;
  // Slice 2: when the company voice offers multiple styles (for example OpenAI), let each member pick their own.
  if (readAloudState.provider) {
    const formatVoice = voiceDisplayName;
    const selectedStyle = providerVoiceOverride();
    const choices = providerVoiceChoices();
    const defaultStyle = defaultProviderVoice();
    return <section className="account-section read-aloud-settings" aria-label="Read aloud">
      <div className="voice-card">
        <div className="voice-row">
          <div className="voice-row-info">
            <span className="voice-row-label-line">
              {choices.length > 1
                ? <label className="voice-row-title" htmlFor="read-aloud-provider-voice">Voice</label>
                : <span className="voice-row-title">Voice</span>}
              <InfoTip id="read-aloud-provider" text="Your company reads replies with its own AI voice service. Dezk sends the reply text to that service with your company's key. These choices stay on this device."/>
            </span>
          </div>
          <div className="voice-row-control voice-row-control-nowrap">
            {choices.length > 1 && <select id="read-aloud-provider-voice" className="voice-pill-select" value={selectedStyle}
              onChange={event => { setTestError(''); setProviderVoiceChoice(event.target.value); }}>
              <option value="">{defaultStyle ? `Default (${formatVoice(defaultStyle)})` : 'Default'}</option>
              {choices.map(item => <option key={item} value={item}>{formatVoice(item)}</option>)}
            </select>}
            <ProviderVoiceTestButton override={selectedStyle} rate={rate} onError={setTestError}/>
          </div>
        </div>
        {testError && <p className="voice-card-error voice-test-error" role="alert">{testError}</p>}
        {speed}
        {autoBox}
      </div>
    </section>;
  }
  if (!synth) return <p className="muted">This browser cannot read replies aloud.</p>;
  if (!offered) return <p className="muted">{readAloudState.policy === 'local_only'
    ? 'Your company allows only voices that speak on this device, and this device has none. Your device settings can add a voice.'
    : 'This browser has no voice to read replies aloud.'}</p>;
  const voices = listedVoices(offeredVoices()), voice = chosenVoice();
  return <section className="account-section read-aloud-settings" aria-label="Read aloud">
    <div className="voice-card">
      <div className="voice-row">
        <div className="voice-row-info">
          <span className="voice-row-label-line">
            <span className="voice-row-title">Voice</span>
            <InfoTip text="Your browser reads replies with its own voice. These choices stay on this device."/>
          </span>
        </div>
        <div className="voice-row-control voice-row-control-nowrap">
          <VoicePicker voices={voices} selected={voice} onChange={uri => savePreferences({voice: uri})}/>
          <VoiceTestButton voice={voice} rate={rate}/>
        </div>
      </div>
      {voice && !voice.localService && <p className="voice-card-note muted small" id="read-aloud-online">This is an online voice: your browser sends the reply text to the company that makes the browser. Choose a voice without “online” to keep the text on this device.</p>}
      {speed}
      {autoBox}
    </div>
  </section>;
}
