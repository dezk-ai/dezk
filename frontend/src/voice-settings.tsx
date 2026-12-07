/* ADR 0305: the Voice tab of Admin.
 * A company administrator turns dictation on by choosing a speech provider template (or a self-hosted server),
 * a transcription model, and a matching company key from Admin › Models › Company keys. Dictation is off by default.
 * The administrator also chooses which browser voices the chat may use to read replies aloud. An online browser voice
 * sends the reply text to the browser vendor; "Local only" keeps it on the device, and "Off" removes Listen and
 * Auto-read replies. These are application guards, not boundaries. */
import {useId, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConnectorRow, type Status} from './connector-row';
import type {BrowserVoices} from './read-aloud';
import {VOICE_PROVIDERS, voiceProviderOf} from './voice-templates';

type KeyChoice = {id: string; name: string; provider: 'openai-api' | 'openai'; kind: string};
export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[];
  dictation: boolean; key: string; base_url: string; model: string; working: boolean; keys: KeyChoice[]; openai_api_base: string;
  suggested_models: Record<string, string>};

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
    <ConnectorRow id="voice-read-aloud" list={list} name="Read aloud" glyph="R" status={{text: voice?.label ?? '', tone: data.browser_voices === 'off' ? 'off' : 'ok'}}>
      <fieldset className="voice-settings-choices" disabled={busy}>
        <legend className="muted small">Which browser voices members may use to read replies aloud</legend>
        {data.browser_voice_choices.map(choice => <label key={choice.value} className="check">
          <input type="radio" name="browser-voices" value={choice.value} checked={data.browser_voices === choice.value}
            onChange={() => save({browser_voices: choice.value}, 'Saved. Members see the change the next time they open or reload Dezk.', 'voices')}/>
          <span><strong>{choice.label}</strong> <span className="muted">· {choice.help}</span></span></label>)}
      </fieldset>
      {notice('voices')}
    </ConnectorRow>
  </section>;
}

export function mountVoiceSettings(root: HTMLElement, data: VoiceSnapshot, csrf: string) {
  const view = createRoot(root);
  view.render(<VoiceSettings initial={data} csrf={csrf}/>);
  return {clear: () => view.unmount()};
}
