/* ADR 0305: the Voice tab of Admin.
 * A company administrator turns dictation on by choosing a speech provider template (or a self-hosted server),
 * a transcription model, and a matching company key from Admin › Models › Company keys. Dictation is off by default.
 * The administrator also chooses which browser voices the chat may use to read replies aloud. An online browser voice
 * sends the reply text to the browser vendor; "Local only" keeps it on the device, and "Off" removes Listen and
 * Auto-read replies. These are application guards, not boundaries.
 * Slice 2: the administrator can choose a company voice instead: a speech provider, a key, a speech model and a
 * voice. Then Listen and Auto-read play audio that the host makes with the company's key. It is off by default. */
import {type ReactNode, useEffect, useId, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConnectorRow, type Status} from './connector-row';
import {syncReadAloudCompany, type BrowserVoices} from './read-aloud';
import {VOICE_OUTPUT_PROVIDERS, VOICE_PROVIDERS, voiceProviderOf, voicesForOutputModel} from './voice-templates';

type KeyChoice = {id: string; name: string; provider: 'openai-api' | 'openai'; kind: string};
export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[];
  dictation: boolean; key: string; base_url: string; model: string; working: boolean; keys: KeyChoice[]; openai_api_base: string;
  suggested_models: Record<string, string>; provider_voice: boolean; voice_key: string; voice_base_url: string;
  voice_model: string; voice_name: string; voice_working: boolean; voice_choices?: string[];
  suggested_voice_models: Record<string, string>; suggested_voice: string; wake_word?: boolean};

function VoiceSettings({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false), [status, setStatus] = useState({text: '', row: ''});
  const initialSaved = initial.keys.find(item => item.id === initial.key);
  const initialProviderId = initial.key || initial.base_url
    ? voiceProviderOf(initialSaved?.provider, initial.base_url)
    : VOICE_PROVIDERS[0].id;
  const initialProvider = VOICE_PROVIDERS.find(item => item.id === initialProviderId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
  const initialDefaultModel = initial.model || initialProvider.models[0]?.id || initial.suggested_models[initialProvider.keyProvider] || '';
  const [providerId, setProviderId] = useState(initialProvider.id);
  const [key, setKey] = useState(initial.key);
  const [baseUrl, setBaseUrl] = useState(initialProvider.url ? '' : initial.base_url);
  const [model, setModel] = useState(initialDefaultModel);
  const [details, setDetails] = useState(
    !initialProvider.models.length || (Boolean(initialDefaultModel) && !initialProvider.models.some(item => item.id === initialDefaultModel))
  );
  const list = useId();
  // Tracks an auto-filled preset/suggested model so switching providers refreshes it until the administrator edits it.
  const filled = useRef(initial.model ? '' : initialDefaultModel);
  const provider = VOICE_PROVIDERS.find(item => item.id === providerId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
  const destination = provider.keyProvider === 'openai-api' ? data.openai_api_base : (provider.url || baseUrl.trim());
  const matchingKeys = data.keys.filter(item => item.provider === provider.keyProvider);
  const chosen = matchingKeys.find(item => item.id === key);
  const saved = data.keys.find(item => item.id === data.key);
  const preset = provider.models.find(item => item.id === model);

  function chooseProvider(nextId: string) {
    const next = VOICE_PROVIDERS.find(item => item.id === nextId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
    if (next.id === providerId) return;
    setProviderId(next.id);
    setKey('');
    setBaseUrl('');
    let nextModel = model;
    if (!model.trim() || model === filled.current || provider.models.some(item => item.id === model)) {
      nextModel = next.models[0]?.id || data.suggested_models[next.keyProvider] || '';
      filled.current = nextModel;
      setModel(nextModel);
    }
    setDetails(!next.models.length || !next.models.some(item => item.id === nextModel));
  }

  function changeBaseUrl(nextUrl: string) {
    setBaseUrl(nextUrl);
    setKey('');
  }

  function choosePreset(nextModel: string) {
    if (!nextModel) {
      if (model === filled.current || provider.models.some(item => item.id === model)) {
        filled.current = '';
        setModel('');
      }
      setDetails(true);
      return;
    }
    filled.current = nextModel;
    setModel(nextModel);
  }

  async function save(change: Record<string, unknown>, done: string, row: string) {
    setBusy(true); setStatus({text: '', row});
    try {
      const response = await fetch('/company/voice-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(change)});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus({text: body.error || 'The setting was not saved. Try again.', row}); return; }
      setData(body);
      syncReadAloudCompany(body.browser_voices, Boolean(body.provider_voice && body.voice_working),
        body.voice_name || '', Array.isArray(body.voice_choices) ? body.voice_choices : []);
      if (row === 'dictation') {
        const nextSaved = (body.keys || []).find((item: KeyChoice) => item.id === body.key);
        const nextPid = body.key || body.base_url ? voiceProviderOf(nextSaved?.provider, body.base_url || '') : providerId;
        const nextProv = VOICE_PROVIDERS.find(item => item.id === nextPid) || provider;
        setProviderId(nextProv.id);
        setKey(body.key || '');
        setBaseUrl(nextProv.url ? '' : (body.base_url || ''));
        setModel(body.model || '');
        filled.current = '';
      }
      setStatus({text: done, row});
    } catch {
      setStatus({text: 'The setting was not saved. Check your connection and try again.', row});
    } finally { setBusy(false); }
  }

  const dictation = (enabled: boolean) => save(enabled
    ? {dictation: true, key: key || null, base_url: provider.keyProvider === 'openai' ? destination : '', model: model.trim()}
    : {dictation: false, key: data.key || null, base_url: data.base_url, model: data.model},
    enabled ? 'Saved. Members see the microphone the next time they open or reload Dezk.' : 'Saved. Dictation is off.', 'dictation');
  const canEnable = Boolean(chosen && model.trim() && destination);
  const dictationStatus: Status = !data.dictation ? {text: 'Off', tone: 'off'}
    : data.working ? {text: `On · ${saved?.name ?? 'key'} · ${data.model}`, tone: 'ok'} : {text: 'On, but cannot work now', tone: 'warn'};
  const voice = data.browser_voice_choices.find(choice => choice.value === data.browser_voices);
  const notice = (row: string) => status.row === row && status.text ? <p role="status" className="muted small">{status.text}</p> : null;

  return <section className="voice-settings connector-list" aria-label="Voice">
    <ConnectorRow id="voice-dictation" list={list} name="Dictation" glyph="D" status={dictationStatus}>
      <p className="muted small">Members hold the microphone button to speak a message. Dezk sends each recording to the endpoint below with
        your company's key, puts the text in the message box for the member to check, and keeps no recording.</p>
      {!data.keys.length && <p className="muted small" id="voice-no-key">Add an OpenAI API key or an OpenAI-compatible key in Admin › Models › Company keys to use dictation.</p>}
      <fieldset className="voice-settings-form" disabled={busy}>
        <label htmlFor="voice-provider">Speech provider</label>
        <select id="voice-provider" value={provider.id} onChange={event => chooseProvider(event.target.value)}>
          {VOICE_PROVIDERS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
        <p className="muted small">{provider.help}</p>
        {!provider.url && <>
          <label htmlFor="voice-base-url">Server URL</label>
          <input id="voice-base-url" type="url" value={baseUrl} placeholder="https://speech.example.com/v1"
            onChange={event => changeBaseUrl(event.target.value)}/>
        </>}
        {provider.models.length > 0 && <>
          <label htmlFor="voice-model-preset">Model</label>
          <select id="voice-model-preset" value={preset ? model : ''} onChange={event => choosePreset(event.target.value)}>
            {provider.models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
            <option value="">Other model…</option>
          </select>
        </>}
        <label htmlFor="voice-key">Key</label>
        <select id="voice-key" value={chosen ? key : ''} onChange={event => setKey(event.target.value)}>
          <option value="">Choose a key</option>
          {matchingKeys.map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}
        </select>
        {!matchingKeys.length && data.keys.length > 0 && <p className="muted small" id="voice-no-matching-key">
          {provider.keyProvider === 'openai-api'
            ? 'Add an OpenAI API key in Admin › Models › Company keys to use OpenAI dictation.'
            : 'Add an OpenAI-compatible key (Other service or your own server) in Admin › Models › Company keys for this provider.'}
        </p>}
        <details className="model-connection" open={details} onToggle={event => setDetails((event.target as HTMLDetailsElement).open)}>
          <summary>Connection details{preset && !details ? ` · ${model}` : ''}</summary>
          {provider.url && <p className="muted small">To use a different server URL, choose Self-hosted or other OpenAI-compatible server.</p>}
          <label htmlFor="voice-model">Transcription model</label>
          <input id="voice-model" value={model} spellCheck={false} aria-describedby="voice-model-help" onChange={event => {
            filled.current = '';
            setModel(event.target.value);
          }}/>
          <p className="muted small" id="voice-model-help">The model that the endpoint serves, for example {provider.models[0]?.id || data.suggested_models[provider.keyProvider]}.</p>
        </details>
        <p className="muted small" id="voice-destination">
          {destination
            ? <>Recordings go to <code>{destination}</code>.</>
            : 'Enter a server URL to choose where recordings go.'}
        </p>
        <div className="voice-settings-actions">
          {data.dictation
            ? <><button type="button" disabled={!canEnable} onClick={() => dictation(true)}>Save changes</button>
              <button type="button" className="secondary" id="voice-dictation-off" onClick={() => dictation(false)}>Turn dictation off</button></>
            : <button type="button" id="voice-dictation-on" disabled={!canEnable} onClick={() => dictation(true)}>Turn dictation on</button>}
        </div>
      </fieldset>
      {data.dictation && !data.working && <p className="model-choice-warning" id="voice-dictation-state">Dictation cannot work now: the key has no current
        version, or company security does not permit its server.</p>}
      {notice('dictation')}
    </ConnectorRow>
    <CompanyVoice data={data} busy={busy} list={list} save={save} notice={notice('provider-voice')}/>
    <ConnectorRow id="voice-read-aloud" list={list} name="Read aloud" glyph="R" status={{text: voice?.label ?? '', tone: data.browser_voices === 'off' ? 'off' : 'ok'}}>
      {data.provider_voice && data.voice_working && <p className="muted small" id="voice-browser-unused">The company voice reads replies now, so members do not use these browser voices.</p>}
      <fieldset className="voice-settings-choices" disabled={busy}>
        <legend className="muted small">Which browser voices members may use to read replies aloud</legend>
        {data.browser_voice_choices.map(choice => <label key={choice.value} className="check">
          <input type="radio" name="browser-voices" value={choice.value} checked={data.browser_voices === choice.value}
            onChange={() => save({browser_voices: choice.value}, 'Saved. Members see the change the next time they open or reload Dezk.', 'voices')}/>
          <span><strong>{choice.label}</strong> <span className="muted">· {choice.help}</span></span></label>)}
      </fieldset>
      {notice('voices')}
    </ConnectorRow>
    <ConnectorRow id="voice-wake-policy" list={list} name="Wake word" glyph="W"
      status={!data.dictation ? {text: 'Off · requires dictation', tone: 'off'}
        : data.wake_word !== false ? {text: 'Allowed', tone: 'ok'} : {text: 'Off', tone: 'off'}}>
      <p className="muted small">Members can opt into local always-on wake-word standby (&ldquo;Hey Dezk&rdquo;) in their browser.
        Standby runs locally in WebAssembly with no network calls until the wake phrase is heard. Turning dictation off disables wake-word standby automatically.</p>
      <div className="voice-settings-actions">
        {data.wake_word !== false
          ? <button type="button" className="secondary" id="voice-wake-policy-off" disabled={busy}
              onClick={() => save({wake_word: false}, 'Saved. Wake-word standby is disabled for your company.', 'wake')}>Disable wake word</button>
          : <button type="button" id="voice-wake-policy-on" disabled={busy}
              onClick={() => save({wake_word: true}, 'Saved. Members can opt into wake-word standby when dictation is on.', 'wake')}>Allow wake word</button>}
      </div>
      {notice('wake')}
    </ConnectorRow>
  </section>;
}

function useAllowedBrowserVoiceCount(browserVoices: BrowserVoices): number | null {
  const [count, setCount] = useState<number | null>(() => {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) return null;
    if (browserVoices === 'off') return 0;
    const all = window.speechSynthesis.getVoices();
    return browserVoices === 'local_only' ? all.filter(v => v.localService).length : all.length;
  });
  useEffect(() => {
    if (typeof window === 'undefined' || !('speechSynthesis' in window)) { setCount(null); return; }
    const update = () => {
      if (browserVoices === 'off') { setCount(0); return; }
      const all = window.speechSynthesis.getVoices();
      setCount(browserVoices === 'local_only' ? all.filter(v => v.localService).length : all.length);
    };
    update();
    window.speechSynthesis.addEventListener?.('voiceschanged', update);
    return () => window.speechSynthesis.removeEventListener?.('voiceschanged', update);
  }, [browserVoices]);
  return count;
}

/* ADR 0305 slice 2: the company voice. Off by default; turning it on needs a key of the template's kind, the server
 * URL for a self-hosted server, a speech model and a default voice. The server checks every value again. */
function CompanyVoice({data, busy, list, save, notice}: {data: VoiceSnapshot; busy: boolean; list: string;
  save: (change: Record<string, unknown>, done: string, row: string) => Promise<void>; notice: ReactNode}) {
  const saved = data.keys.find(item => item.id === data.voice_key);
  const initial = data.voice_key || data.voice_base_url ? (saved?.provider === 'openai-api' ? 'openai' : 'own') : VOICE_OUTPUT_PROVIDERS[0].id;
  const [providerId, setProviderId] = useState(initial);
  const provider = VOICE_OUTPUT_PROVIDERS.find(item => item.id === providerId) || VOICE_OUTPUT_PROVIDERS[0];
  const [key, setKey] = useState(data.voice_key);
  const [baseUrl, setBaseUrl] = useState(provider.url ? '' : data.voice_base_url);
  const initialModel = data.voice_model || provider.models[0]?.id || data.suggested_voice_models[provider.keyProvider] || '';
  const initialVoices = voicesForOutputModel(provider, initialModel);
  const initialVoice = data.voice_name || initialVoices[0] || data.suggested_voice;
  const [model, setModel] = useState(initialModel);
  const [voiceName, setVoiceName] = useState(initialVoice);
  const [customModel, setCustomModel] = useState(
    Boolean(provider.models.length && initialModel && !provider.models.some(item => item.id === initialModel))
  );
  const [customVoice, setCustomVoice] = useState(
    Boolean(initialVoices.length && initialVoice && !initialVoices.includes(initialVoice))
  );
  const matchingKeys = data.keys.filter(item => item.provider === provider.keyProvider);
  const chosen = matchingKeys.find(item => item.id === key);
  const destination = provider.keyProvider === 'openai-api' ? data.openai_api_base : (provider.url || baseUrl.trim());
  const canEnable = Boolean(chosen && model.trim() && voiceName.trim() && destination);
  const availableVoices = voicesForOutputModel(provider, model);
  const browserVoiceCount = useAllowedBrowserVoiceCount(data.browser_voices);
  function chooseProvider(nextId: string) {
    const next = VOICE_OUTPUT_PROVIDERS.find(item => item.id === nextId) || VOICE_OUTPUT_PROVIDERS[0];
    const nextModel = next.models[0]?.id || data.suggested_voice_models[next.keyProvider] || '';
    const nextVoices = voicesForOutputModel(next, nextModel);
    setProviderId(next.id); setKey(''); setBaseUrl('');
    setCustomModel(false); setCustomVoice(false);
    setModel(nextModel);
    setVoiceName(nextVoices[0] || data.suggested_voice);
  }
  function chooseModel(nextModel: string) {
    if (!nextModel) {
      if (provider.models.some(item => item.id === model)) setModel('');
      setCustomModel(true);
      return;
    }
    setCustomModel(false);
    setModel(nextModel);
    const nextVoices = voicesForOutputModel(provider, nextModel);
    if (!customVoice && nextVoices.length > 0 && !nextVoices.includes(voiceName)) {
      setVoiceName(nextVoices[0]);
    }
  }
  function chooseVoice(nextVoice: string) {
    if (!nextVoice) {
      if (availableVoices.includes(voiceName)) setVoiceName('');
      setCustomVoice(true);
      return;
    }
    setCustomVoice(false);
    setVoiceName(nextVoice);
  }
  const turn = (enabled: boolean) => save(enabled
    ? {provider_voice: true, voice_key: key || null, voice_base_url: provider.keyProvider === 'openai' ? destination : '',
       voice_model: model.trim(), voice_name: voiceName.trim()}
    : {provider_voice: false, voice_key: data.voice_key || null, voice_base_url: data.voice_base_url,
       voice_model: data.voice_model, voice_name: data.voice_name},
    enabled ? 'Saved. Members hear the company voice the next time they open or reload Dezk.' : 'Saved. Members use browser voices again the next time they open or reload Dezk.',
    'provider-voice');
  const status: Status = !data.provider_voice ? {text: 'Off · browser voices', tone: 'off'}
    : data.voice_working ? {text: `On · ${saved?.name ?? 'key'} · ${data.voice_model} · ${data.voice_name}`, tone: 'ok'}
    : {text: 'On, but cannot work now', tone: 'warn'};
  const formatVoice = (name: string) => name ? name[0].toUpperCase() + name.slice(1) : name;
  const usingBrowserVoices = !data.provider_voice || !data.voice_working;
  return <ConnectorRow id="voice-provider-voice" list={list} name="Company voice" glyph="V" status={status}>
    <p className="muted small">Listen and Auto-read replies can use your company's speech provider instead of browser voices.
      Dezk sends the text of each reply that a member listens to, to the endpoint below with your company's key, and keeps no audio.
      Each reply counts against the company's speech allowance.</p>
    <fieldset className="voice-settings-form" disabled={busy}>
      <label htmlFor="voice-output-provider">Voice provider</label>
      <select id="voice-output-provider" value={provider.id} onChange={event => chooseProvider(event.target.value)}>
        {VOICE_OUTPUT_PROVIDERS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select>
      <p className="muted small">{provider.help}</p>
      {!provider.url && <>
        <label htmlFor="voice-output-base-url">Voice server URL</label>
        <input id="voice-output-base-url" type="url" value={baseUrl} placeholder="https://speech.example.com/v1"
          onChange={event => { setBaseUrl(event.target.value); setKey(''); }}/>
      </>}
      <label htmlFor="voice-output-key">Voice key</label>
      <select id="voice-output-key" value={chosen ? key : ''} onChange={event => setKey(event.target.value)}>
        <option value="">Choose a key</option>
        {matchingKeys.map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}
      </select>
      <label htmlFor="voice-output-model">Speech model</label>
      {provider.models.length > 0
        ? <>
            <select id="voice-output-model" value={customModel ? '' : model} onChange={event => chooseModel(event.target.value)}>
              {provider.models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
              <option value="">Other model…</option>
            </select>
            {customModel && <input id="voice-output-model-custom" aria-label="Custom speech model" value={model}
              placeholder={provider.models[0]?.id || data.suggested_voice_models[provider.keyProvider]} spellCheck={false}
              onChange={event => {
                const nextModel = event.target.value;
                setModel(nextModel);
                const nextVoices = voicesForOutputModel(provider, nextModel);
                if (!customVoice && nextVoices.length > 0 && !nextVoices.includes(voiceName)) setVoiceName(nextVoices[0]);
              }}/>}
          </>
        : <input id="voice-output-model" value={model} spellCheck={false} onChange={event => setModel(event.target.value)}/>}
      <label htmlFor="voice-output-voice">Voice name</label>
      {availableVoices.length > 0
        ? <>
            <select id="voice-output-voice" value={customVoice ? '' : voiceName} onChange={event => chooseVoice(event.target.value)}>
              {availableVoices.map(item => <option key={item} value={item}>{formatVoice(item)}</option>)}
              <option value="">Other voice…</option>
            </select>
            {customVoice && <input id="voice-output-voice-custom" aria-label="Custom voice name" value={voiceName}
              placeholder={data.suggested_voice} spellCheck={false} onChange={event => setVoiceName(event.target.value)}/>}
            <p className="muted small">Default voice for your company. Members can choose another voice style in Account › Read aloud.</p>
          </>
        : <input id="voice-output-voice" value={voiceName} spellCheck={false} onChange={event => setVoiceName(event.target.value)}/>}
      <p className="muted small" id="voice-output-destination">
        {destination ? <>Reply text goes to <code>{destination}</code>.</> : 'Enter a server URL to choose where reply text goes.'}
      </p>
      <div className="voice-settings-actions">
        {data.provider_voice
          ? <><button type="button" disabled={!canEnable} onClick={() => turn(true)}>Save changes</button>
            <button type="button" className="secondary" id="voice-provider-off" onClick={() => turn(false)}>Use browser voices</button></>
          : <button type="button" id="voice-provider-on" disabled={!canEnable} onClick={() => turn(true)}>Use the company voice</button>}
      </div>
    </fieldset>
    {data.provider_voice && !data.voice_working && <p className="model-choice-warning" id="voice-provider-state">The company voice cannot work now:
      the key has no current version, or company security does not permit its server. Members use browser voices meanwhile.</p>}
    {usingBrowserVoices && data.browser_voices === 'off' && <p className="model-choice-warning" id="voice-browser-unavailable">
      Browser voices are off in Read aloud below, so replies will not be spoken until you allow browser voices or turn on the company voice.</p>}
    {usingBrowserVoices && data.browser_voices !== 'off' && browserVoiceCount === 0 && <p className="model-choice-warning" id="voice-browser-unavailable">
      This browser currently has no {data.browser_voices === 'local_only' ? 'local ' : ''}speech voices installed (common on Linux Chrome), so browser read-aloud will be silent here.
      Install OS speech voices, allow online voices below, or turn on the company voice.</p>}
    {notice}
  </ConnectorRow>;
}

export function mountVoiceSettings(root: HTMLElement, data: VoiceSnapshot, csrf: string) {
  const view = createRoot(root);
  view.render(<VoiceSettings initial={data} csrf={csrf}/>);
  return {clear: () => view.unmount()};
}
