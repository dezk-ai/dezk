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
import {clearDeferredListenerReady, consumeDeferredEvent, markDeferredListenerReady} from './deferred-events';
import {setDictation, setWakeWordPolicy} from './dictation';
import {syncReadAloudCompany, type BrowserVoices} from './read-aloud';
import {ProviderVoiceTestButton} from './read-aloud/voice-picker';
import {setStreamingDictation} from './speech-stream';
import {
  LOCAL_DICTATION_PROVIDER, VOICE_OUTPUT_PROVIDERS, VOICE_PROVIDERS, voiceOutputProviderOf, voiceProviderOf,
  voiceProviderUrl, voicesForOutputModel,
} from './voice-templates';

type KeyChoice = {id: string; name: string; provider: 'openai-api' | 'openai'; kind: string; managed?: boolean};
export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[];
  dictation: boolean; dictation_engine?: 'provider' | 'local'; key: string; base_url: string; model: string; working: boolean; keys: KeyChoice[]; openai_api_base: string;
  provider_urls?: Record<string, string>;
  managed_ai_tab?: string; managed_ai_tab_label?: string;
  suggested_models: Record<string, string>; provider_voice: boolean; voice_key: string; voice_base_url: string;
  voice_model: string; voice_name: string; voice_working: boolean; voice_choices?: string[];
  suggested_voice_models: Record<string, string>; suggested_voice: string; wake_word?: boolean;
  streaming_dictation?: boolean};

function syncDictationCompany(body: VoiceSnapshot) {
  const dictationOn = Boolean(body.dictation && body.working);
  const engine = !dictationOn ? 'off' : (body.dictation_engine === 'local' ? 'local' : 'provider');
  setDictation(dictationOn, engine);
  setWakeWordPolicy(Boolean(dictationOn && body.wake_word !== false));
  setStreamingDictation(Boolean(body.streaming_dictation));
}

function openManagedSetupTab(manageTab: string) {
  if (!manageTab) return;
  const tabButton = document.querySelector<HTMLElement>(`[data-tab="settings-${manageTab}-tab"]`);
  window.dispatchEvent(new CustomEvent('platform:managed-ai-setup', {detail: {tab: manageTab}}));
  tabButton?.click();
  tabButton?.focus();
}

function VoiceSettings({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false), [status, setStatus] = useState<{text: string; row: string; error?: boolean}>({text: '', row: ''});
  const initialSaved = initial.keys.find(item => item.id === initial.key);
  const initialProviderId = initial.dictation_engine === 'local'
    || (!initial.dictation_engine && !initial.key && !initial.base_url)
    ? LOCAL_DICTATION_PROVIDER.id
    : (initial.key || initial.base_url
      ? voiceProviderOf(initialSaved?.provider, initial.base_url, initial.provider_urls)
      : VOICE_PROVIDERS[0].id);
  const initialProvider = VOICE_PROVIDERS.find(item => item.id === initialProviderId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
  const initialProviderEndpoint = voiceProviderUrl(initialProvider, initial.provider_urls);
  const initialDefaultModel = initial.model || initialProvider.models[0]?.id || initial.suggested_models[initialProvider.keyProvider] || '';
  const [providerId, setProviderId] = useState(
    initialProviderId === LOCAL_DICTATION_PROVIDER.id ? LOCAL_DICTATION_PROVIDER.id : initialProvider.id,
  );
  const [key, setKey] = useState(initial.key);
  const [baseUrl, setBaseUrl] = useState(initialProviderEndpoint ? '' : initial.base_url);
  const [model, setModel] = useState(initialDefaultModel);
  const [details, setDetails] = useState(
    !initialProvider.models.length || (Boolean(initialDefaultModel) && !initialProvider.models.some(item => item.id === initialDefaultModel))
  );
  const list = useId();
  // Tracks an auto-filled preset/suggested model so switching providers refreshes it until the administrator edits it.
  const filled = useRef(initial.model ? '' : initialDefaultModel);
  const isLocal = providerId === LOCAL_DICTATION_PROVIDER.id;
  const provider = VOICE_PROVIDERS.find(item => item.id === providerId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
  const providerEndpoint = voiceProviderUrl(provider, data.provider_urls);
  const destination = provider.keyProvider === 'openai-api' ? data.openai_api_base : (providerEndpoint || baseUrl.trim());
  const matchingKeys = data.keys.filter(item => item.provider === provider.keyProvider);
  const isManaged = !isLocal && provider.id === 'dezk-managed-ai';
  const managedKey = isManaged ? matchingKeys.find(item => item.managed === true) : undefined;
  const chosen = isManaged ? managedKey : matchingKeys.find(item => item.id === key);
  const effectiveKey = chosen?.id || '';
  const manageTab = data.managed_ai_tab ?? 'models';
  const manageTabLabel = data.managed_ai_tab_label ?? 'Manage in Models';
  const saved = data.keys.find(item => item.id === data.key);
  const preset = provider.models.find(item => item.id === model);

  function chooseProvider(nextId: string) {
    if (nextId === LOCAL_DICTATION_PROVIDER.id) {
      setProviderId(LOCAL_DICTATION_PROVIDER.id);
      return;
    }
    const next = VOICE_PROVIDERS.find(item => item.id === nextId) || VOICE_PROVIDERS[VOICE_PROVIDERS.length - 1];
    if (next.id === providerId) return;
    const managedKey = next.id === 'dezk-managed-ai'
      ? data.keys.find(item => item.provider === next.keyProvider && item.managed === true)
      : undefined;
    setProviderId(next.id);
    setKey(managedKey?.id || '');
    setBaseUrl('');
    let nextModel = model;
    if (isLocal || !model.trim() || model === filled.current || provider.models.some(item => item.id === model)) {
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

  async function save(change: Record<string, unknown>, done: string, row: string): Promise<boolean> {
    setBusy(true); setStatus({text: '', row});
    try {
      const response = await fetch('/company/voice-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(change)});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus({text: body.error || 'The setting was not saved. Try again.', row, error: true}); return false; }
      setData(body);
      syncReadAloudCompany(body.browser_voices, Boolean(body.provider_voice && body.voice_working),
        body.voice_name || '', Array.isArray(body.voice_choices) ? body.voice_choices : []);
      syncDictationCompany(body);
      if (row === 'dictation') {
        if (body.dictation_engine === 'local') {
          setProviderId(LOCAL_DICTATION_PROVIDER.id);
        } else {
          const nextSaved = (body.keys || []).find((item: KeyChoice) => item.id === body.key);
          const nextPid = body.key || body.base_url ? voiceProviderOf(nextSaved?.provider, body.base_url || '', body.provider_urls) : providerId;
          const nextProv = VOICE_PROVIDERS.find(item => item.id === nextPid) || provider;
          const nextEndpoint = voiceProviderUrl(nextProv, body.provider_urls);
          setProviderId(nextProv.id);
          setKey(body.key || '');
          setBaseUrl(nextEndpoint ? '' : (body.base_url || ''));
          setModel(body.model || '');
        }
        filled.current = '';
      }
      setStatus({text: done, row});
      return true;
    } catch {
      setStatus({text: 'The setting was not saved. Check your connection and try again.', row, error: true});
      return false;
    } finally { setBusy(false); }
  }

  const dictation = (enabled: boolean) => save(enabled
    ? (isLocal
      ? {dictation: true, dictation_engine: 'local'}
      : {dictation: true, dictation_engine: 'provider', key: effectiveKey || null, base_url: provider.keyProvider === 'openai' ? destination : '', model: model.trim()})
    : (data.dictation_engine === 'local'
      ? {dictation: false, dictation_engine: 'local'}
      : {dictation: false, dictation_engine: 'provider', key: data.key || null, base_url: data.base_url, model: data.model}),
    enabled ? 'Saved. Members see the microphone the next time they open or reload Dezk.' : 'Saved. Dictation is off.', 'dictation');
  const canEnable = isLocal || Boolean(chosen && model.trim() && destination);
  const savedIsLocal = data.dictation_engine === 'local';
  const dictationStatus: Status = !data.dictation ? {text: 'Off', tone: 'off'}
    : savedIsLocal ? {text: 'On · On-device (TinyASR)', tone: 'ok'}
    : data.working ? {text: `On · ${saved?.name ?? 'key'} · ${data.model}`, tone: 'ok'} : {text: 'On, but cannot work now', tone: 'warn'};
  const notice = (row: string) => status.row === row && status.text
    ? <p role={status.error ? 'alert' : 'status'} className={status.error ? 'field-error small' : 'muted small'}>{status.text}</p>
    : null;

  return <section className="voice-settings connector-list" aria-label="Voice">
    <ConnectorRow id="voice-dictation" list={list} name="Dictation" glyph="D" status={dictationStatus}>
      <p className="muted small">Members hold the microphone button to speak a message. Dezk transcribes each recording with
        your chosen speech provider or on-device in the browser, puts the text in the message box for the member to check, and keeps no recording.</p>
      {!data.keys.length && !isLocal && <p className="muted small" id="voice-no-key">Add an OpenAI API key or an OpenAI-compatible key in Admin › Models › Company keys, or choose On-device in browser (TinyASR, English) without a key.</p>}
      <fieldset className="voice-settings-form" disabled={busy}>
        <label htmlFor="voice-provider">Speech provider</label>
        <select id="voice-provider" value={isLocal ? LOCAL_DICTATION_PROVIDER.id : provider.id} onChange={event => chooseProvider(event.target.value)}>
          <option value={LOCAL_DICTATION_PROVIDER.id}>{LOCAL_DICTATION_PROVIDER.label}</option>
          {VOICE_PROVIDERS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
        <p className="muted small">{isLocal ? LOCAL_DICTATION_PROVIDER.help : provider.help}</p>
        {!isLocal && <>
        {!providerEndpoint && <>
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
        {isManaged
          ? <div className="managed-ai-inline-status" id="voice-dictation-managed-status">
              <p className="muted small">{managedKey
                ? 'Uses your company’s Dezk Managed AI connection automatically. No separate key is needed.'
                : 'Dezk Managed AI is not set up yet.'}</p>
              {manageTab && <button type="button" className="secondary small" onClick={() => openManagedSetupTab(manageTab)}>
                {managedKey ? manageTabLabel : 'Set up Dezk Managed AI'}</button>}
            </div>
          : <>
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
          </>}
        <details className="model-connection" open={details} onToggle={event => setDetails((event.target as HTMLDetailsElement).open)}>
          <summary>Connection details{preset && !details ? ` · ${model}` : ''}</summary>
          {providerEndpoint && <p className="muted small">To use a different server URL, choose Self-hosted or other OpenAI-compatible server.</p>}
          <label htmlFor="voice-model">Transcription model</label>
          <input id="voice-model" value={model} spellCheck={false} aria-describedby="voice-model-help" onChange={event => {
            filled.current = '';
            setModel(event.target.value);
          }}/>
          <p className="muted small" id="voice-model-help">The model that the endpoint serves, for example {provider.models[0]?.id || data.suggested_models[provider.keyProvider]}.</p>
        </details>
        </>}
        <p className="muted small" id="voice-destination">
          {isLocal
            ? 'Recordings stay in the member’s browser and are transcribed locally (English, ~35 MB first-use download from this server).'
            : destination
              ? (provider.id === 'dezk-managed-ai'
                ? <>Recordings go to Dezk Managed AI (<code>{destination}</code>).</>
                : <>Recordings go to <code>{destination}</code>.</>)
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
    <ReadAloudCard data={data} busy={busy} list={list} save={save} notice={notice('read-aloud')}/>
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

type ReadAloudMode = 'off' | 'browser' | 'company';

/* Unified Read aloud card (ADR 0305): one clear choice between Off, Browser voices (free, device-dependent),
 * and Company voice (AI provider, consistent across every device). For named providers such as OpenAI, members choose
 * their own voice style in Account › Read aloud so Admin only configures provider, key, and model. */
function ReadAloudCard({data, busy, list, save, notice}: {data: VoiceSnapshot; busy: boolean; list: string;
  save: (change: Record<string, unknown>, done: string, row: string) => Promise<boolean>; notice: ReactNode}) {
  const savedMode: ReadAloudMode = data.provider_voice ? 'company'
    : data.browser_voices === 'off' ? 'off' : 'browser';
  const [mode, setMode] = useState<ReadAloudMode>(savedMode);
  useEffect(() => { setMode(savedMode); }, [savedMode]);

  const savedKey = data.keys.find(item => item.id === data.voice_key);
  const initialProvider = data.voice_key || data.voice_base_url
    ? voiceOutputProviderOf(savedKey?.provider, data.voice_base_url, data.provider_urls)
    : VOICE_OUTPUT_PROVIDERS[0].id;
  const [providerId, setProviderId] = useState(initialProvider);
  const provider = VOICE_OUTPUT_PROVIDERS.find(item => item.id === providerId) || VOICE_OUTPUT_PROVIDERS[0];
  const providerEndpoint = voiceProviderUrl(provider, data.provider_urls);
  const [key, setKey] = useState(data.voice_key);
  const [baseUrl, setBaseUrl] = useState(providerEndpoint ? '' : data.voice_base_url);
  const initialModel = data.voice_model || provider.models[0]?.id || data.suggested_voice_models[provider.keyProvider] || '';
  const initialVoices = voicesForOutputModel(provider, initialModel);
  const initialVoice = data.voice_name || initialVoices[0] || data.suggested_voice;
  const [model, setModel] = useState(initialModel);
  const [voiceName, setVoiceName] = useState(initialVoice);
  const [customModel, setCustomModel] = useState(
    Boolean(provider.models.length && initialModel && !provider.models.some(item => item.id === initialModel))
  );
  const matchingKeys = data.keys.filter(item => item.provider === provider.keyProvider);
  const isManaged = provider.id === 'dezk-managed-ai';
  const managedKey = isManaged ? matchingKeys.find(item => item.managed === true) : undefined;
  const chosen = isManaged ? managedKey : matchingKeys.find(item => item.id === key);
  const effectiveKey = chosen?.id || '';
  const manageTab = data.managed_ai_tab ?? 'models';
  const manageTabLabel = data.managed_ai_tab_label ?? 'Manage in Models';
  const destination = provider.keyProvider === 'openai-api' ? data.openai_api_base : (providerEndpoint || baseUrl.trim());
  const availableVoices = voicesForOutputModel(provider, model);
  const needsVoiceInput = availableVoices.length === 0;
  const resolvedVoice = needsVoiceInput
    ? voiceName.trim()
    : (data.voice_name && (availableVoices.includes(data.voice_name) || data.voice_model === model.trim())
      ? data.voice_name
      : availableVoices[0] || data.suggested_voice);
  const canEnableCompany = Boolean(chosen && model.trim() && resolvedVoice && destination);
  const expectedBaseUrl = provider.keyProvider === 'openai' ? destination : '';
  const companyDirty = !data.provider_voice
    || effectiveKey !== data.voice_key
    || expectedBaseUrl !== (data.voice_base_url || '')
    || model.trim() !== data.voice_model
    || resolvedVoice !== (data.voice_name || data.suggested_voice);
  const canTestCompany = Boolean(data.provider_voice && data.voice_working && !busy && !companyDirty);
  const browserVoiceCount = useAllowedBrowserVoiceCount(data.browser_voices);
  const browserSubChoices = data.browser_voice_choices.filter(choice => choice.value !== 'off');
  const activeBrowserChoice = data.browser_voice_choices.find(choice => choice.value === data.browser_voices);

  function chooseProvider(nextId: string) {
    const next = VOICE_OUTPUT_PROVIDERS.find(item => item.id === nextId) || VOICE_OUTPUT_PROVIDERS[0];
    const nextModel = next.models[0]?.id || data.suggested_voice_models[next.keyProvider] || '';
    const nextVoices = voicesForOutputModel(next, nextModel);
    const managedKey = next.id === 'dezk-managed-ai'
      ? data.keys.find(item => item.provider === next.keyProvider && item.managed === true)
      : undefined;
    setProviderId(next.id); setKey(managedKey?.id || ''); setBaseUrl('');
    setCustomModel(false);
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
  }

  const companyPayload = (enabled: boolean) => enabled
    ? {provider_voice: true, voice_key: effectiveKey || null, voice_base_url: provider.keyProvider === 'openai' ? destination : '',
       voice_model: model.trim(), voice_name: resolvedVoice}
    : {provider_voice: false, voice_key: data.voice_key || null, voice_base_url: data.voice_base_url,
       voice_model: data.voice_model, voice_name: data.voice_name};

  async function chooseMode(next: ReadAloudMode) {
    setMode(next);
    if (next === 'off') {
      const change: Record<string, unknown> = {browser_voices: 'off'};
      if (data.provider_voice) Object.assign(change, companyPayload(false));
      const ok = await save(change, 'Saved. Read aloud is off for your company.', 'read-aloud');
      if (!ok) setMode(savedMode);
      return;
    }
    if (next === 'browser') {
      // Default to local_only when turning browser voices on from Off so reply text never leaves
      // the member's device until an administrator explicitly allows online browser voices.
      const nextBrowser: BrowserVoices = data.browser_voices === 'off' ? 'local_only' : data.browser_voices;
      const change: Record<string, unknown> = {browser_voices: nextBrowser};
      if (data.provider_voice) Object.assign(change, companyPayload(false));
      const ok = await save(change, 'Saved. Members use browser voices to read replies aloud.', 'read-aloud');
      if (!ok) setMode(savedMode);
    }
  }

  const status: Status = data.provider_voice
    ? (data.voice_working
      ? {text: `Company voice · ${savedKey?.name ?? 'key'} · ${data.voice_model}`, tone: 'ok'}
      : {text: 'Company voice · cannot work now', tone: 'warn'})
    : data.browser_voices === 'off'
      ? {text: 'Off', tone: 'off'}
      : {text: `Browser voices · ${activeBrowserChoice?.label ?? ''}`, tone: 'ok'};

  return <ConnectorRow id="voice-read-aloud" list={list} name="Read aloud" glyph="R" status={status}>
    <p className="muted small">Choose how Dezk reads agent replies aloud for Listen and Auto-read replies.</p>
    <fieldset className="voice-settings-choices" disabled={busy}>
      <legend className="muted small">Read-aloud voice source</legend>
      <label className="check">
        <input type="radio" name="read-aloud-mode" value="off" checked={mode === 'off'}
          onChange={() => chooseMode('off')}/>
        <span><strong>Off</strong> <span className="muted">· Hides Listen and Auto-read replies.</span></span>
      </label>
      <label className="check">
        <input type="radio" name="read-aloud-mode" value="browser" checked={mode === 'browser'}
          onChange={() => chooseMode('browser')}/>
        <span><strong>Browser voices</strong> <span className="muted">· Free and uses no API key or speech allowance.
          Uses voices built into each member’s device or browser; quality and availability vary by OS (Linux Chrome often has none installed).</span></span>
      </label>
      {mode === 'browser' && <div className="voice-read-aloud-sub">
        <fieldset className="voice-settings-choices" disabled={busy}>
          <legend className="muted small">Which browser voices members may use</legend>
          {browserSubChoices.map(choice => <label key={choice.value} className="check">
            <input type="radio" name="browser-voices" value={choice.value} checked={data.browser_voices === choice.value}
              onChange={() => save({browser_voices: choice.value}, 'Saved. Members see the change the next time they open or reload Dezk.', 'read-aloud')}/>
            <span><strong>{choice.label}</strong> <span className="muted">· {choice.help}</span></span>
          </label>)}
        </fieldset>
        {data.browser_voices !== 'off' && browserVoiceCount === 0 && <p className="model-choice-warning" id="voice-browser-unavailable">
          This browser currently has no {data.browser_voices === 'local_only' ? 'local ' : ''}speech voices installed (common on Linux Chrome), so browser read-aloud will be silent here.
          Install OS speech voices, allow online voices above, or switch to Company voice.</p>}
      </div>}
      <label className="check">
        <input type="radio" name="read-aloud-mode" value="company" checked={mode === 'company'}
          onChange={() => chooseMode('company')}/>
        <span><strong>Company voice</strong> <span className="muted">· Consistent AI voices on every device and browser.
          Sends reply text to your company’s AI voice service with your API key and counts against your daily speech allowance.
          Members choose their own voice style in Account › Read aloud.</span></span>
      </label>
    </fieldset>
    {mode === 'company' && <div className="voice-read-aloud-sub">
      <fieldset className="voice-settings-form" disabled={busy}>
        <label htmlFor="voice-output-provider">Voice provider</label>
        <select id="voice-output-provider" value={provider.id} onChange={event => chooseProvider(event.target.value)}>
          {VOICE_OUTPUT_PROVIDERS.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select>
        <p className="muted small">{provider.help}</p>
        {!providerEndpoint && <>
          <label htmlFor="voice-output-base-url">Voice server URL</label>
          <input id="voice-output-base-url" type="url" value={baseUrl} placeholder="https://speech.example.com/v1"
            onChange={event => { setBaseUrl(event.target.value); setKey(''); }}/>
        </>}
        {isManaged
          ? <div className="managed-ai-inline-status" id="voice-output-managed-status">
              <p className="muted small">{managedKey
                ? 'Uses your company’s Dezk Managed AI connection automatically. No separate key is needed.'
                : 'Dezk Managed AI is not set up yet.'}</p>
              {manageTab && <button type="button" className="secondary small" onClick={() => openManagedSetupTab(manageTab)}>
                {managedKey ? manageTabLabel : 'Set up Dezk Managed AI'}</button>}
            </div>
          : <>
            <label htmlFor="voice-output-key">Voice key</label>
            <select id="voice-output-key" value={chosen ? key : ''} onChange={event => setKey(event.target.value)}>
              <option value="">Choose a key</option>
              {matchingKeys.map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}
            </select>
          </>}
        <label htmlFor="voice-output-model">Speech model</label>
        {provider.models.length > 0
          ? <>
              <select id="voice-output-model" value={customModel ? '' : model} onChange={event => chooseModel(event.target.value)}>
                {provider.models.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
                <option value="">Other model…</option>
              </select>
              {customModel && <input id="voice-output-model-custom" aria-label="Custom speech model" value={model}
                placeholder={provider.models[0]?.id || data.suggested_voice_models[provider.keyProvider]} spellCheck={false}
                onChange={event => setModel(event.target.value)}/>}
            </>
          : <input id="voice-output-model" value={model} spellCheck={false} onChange={event => setModel(event.target.value)}/>}
        {needsVoiceInput
          ? <>
              <label htmlFor="voice-output-voice">Voice name</label>
              <input id="voice-output-voice" value={voiceName} spellCheck={false} onChange={event => setVoiceName(event.target.value)}/>
              <p className="muted small">The voice ID that your self-hosted server expects.</p>
            </>
          : <p className="muted small">Members choose their preferred voice style (and can preview voices) in Account › Read aloud.</p>}
        <p className="muted small" id="voice-output-destination">
          {destination
            ? (provider.id === 'dezk-managed-ai'
              ? <>Reply text goes to Dezk Managed AI (<code>{destination}</code>).</>
              : <>Reply text goes to <code>{destination}</code>.</>)
            : 'Enter a server URL to choose where reply text goes.'}
        </p>
        <div className="voice-settings-actions">
          <button type="button" id="voice-provider-on" disabled={!canEnableCompany}
            onClick={() => save(companyPayload(true), 'Saved. Members hear the company voice the next time they open or reload Dezk.', 'read-aloud')}>
            {data.provider_voice ? 'Save changes' : 'Use the company voice'}
          </button>
          <ProviderVoiceTestButton id="voice-provider-test" override="" rate={1} disabled={!canTestCompany}
            successText="Company voice preview played."/>
        </div>
        {data.provider_voice && data.voice_working && companyDirty && <p className="muted small">Save changes to test the updated voice settings.</p>}
      </fieldset>
      {data.provider_voice && !data.voice_working && <p className="model-choice-warning" id="voice-provider-state">The company voice cannot work now:
        the key has no current version, or company security does not permit its server.{' '}
        {data.browser_voices === 'off'
          ? 'Browser voices are also off, so read-aloud is unavailable until the key or server is fixed.'
          : 'Members fall back to browser voices meanwhile.'}</p>}
      {data.provider_voice && !data.voice_working && data.browser_voices !== 'off' && browserVoiceCount === 0 && <p className="model-choice-warning" id="voice-browser-unavailable">
        This browser also has no {data.browser_voices === 'local_only' ? 'local ' : ''}speech voices installed, so read-aloud will be silent until the company voice key or server is fixed.</p>}
    </div>}
    {notice}
  </ConnectorRow>;
}

export function VoiceSettingsShell({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial);
  const [reloadVersion, setReloadVersion] = useState(0);
  useEffect(() => {
    let cancelled = false;
    const reload = () => void fetch('/api/bootstrap', {
      credentials: 'same-origin',
      cache: 'no-store',
      headers: {Accept: 'application/json'},
    })
      .then(response => response.ok ? response.json() : null)
      .then(fresh => {
        const next: VoiceSnapshot | undefined = fresh?.snapshots?.voice;
        if (cancelled || !next) return;
        setData(next);
        syncReadAloudCompany(
          next.browser_voices,
          Boolean(next.provider_voice && next.voice_working),
          next.voice_name || '',
          Array.isArray(next.voice_choices) ? next.voice_choices : [],
        );
        syncDictationCompany(next);
        setReloadVersion(version => version + 1);
      })
      .catch(() => {});
    window.addEventListener('platform:voice-changed', reload);
    markDeferredListenerReady('platform:voice-changed');
    if (consumeDeferredEvent('platform:voice-changed').fired) reload();
    return () => {
      cancelled = true;
      window.removeEventListener('platform:voice-changed', reload);
      clearDeferredListenerReady('platform:voice-changed');
    };
  }, []);
  return <VoiceSettings key={reloadVersion} initial={data} csrf={csrf}/>;
}

export function mountVoiceSettings(root: HTMLElement, data: VoiceSnapshot, csrf: string) {
  const view = createRoot(root);
  view.render(<VoiceSettingsShell initial={data} csrf={csrf}/>);
  return {clear: () => view.unmount()};
}
