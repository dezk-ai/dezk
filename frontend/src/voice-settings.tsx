/* ADR 0305: the Voice tab of Admin.
 * A company administrator turns dictation on and chooses its endpoint from the company's model keys: an OpenAI API
 * key, or an OpenAI-compatible key with the server's URL, and the transcription model. Dictation is off by default.
 * The administrator also chooses which browser voices the chat may use to read replies aloud. An online browser voice
 * sends the reply text to the browser vendor; "Local only" keeps it on the device, and "Off" removes Listen and
 * Auto-read replies. These are application guards, not boundaries. */
import {useId, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {ConnectorRow, type Status} from './connector-row';
import type {BrowserVoices} from './read-aloud';

type KeyChoice = {id: string; name: string; provider: 'openai-api' | 'openai'; kind: string};
export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[];
  dictation: boolean; key: string; base_url: string; model: string; working: boolean; keys: KeyChoice[]; openai_api_base: string;
  suggested_models: Record<string, string>};

function VoiceSettings({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false), [status, setStatus] = useState({text: '', row: ''});
  const [key, setKey] = useState(initial.key), [baseUrl, setBaseUrl] = useState(initial.base_url), [model, setModel] = useState(initial.model);
  const list = useId(), filled = useRef('');
  const chosen = data.keys.find(item => item.id === key);
  const saved = data.keys.find(item => item.id === data.key);
  async function save(change: Record<string, unknown>, done: string, row: string) {
    setBusy(true); setStatus({text: '', row});
    try {
      const response = await fetch('/company/voice-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(change)});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus({text: body.error || 'The setting was not saved. Try again.', row}); return; }
      setData(body); setKey(body.key); setBaseUrl(body.base_url); setModel(body.model); setStatus({text: done, row});
    } catch {
      setStatus({text: 'The setting was not saved. Check your connection and try again.', row});
    } finally { setBusy(false); }
  }
  const dictation = (enabled: boolean) => save({dictation: enabled, key: key || null,
    base_url: chosen?.provider === 'openai' ? baseUrl : '', model: model.trim()},
    enabled ? 'Saved. Members see the microphone the next time they open or reload Dezk.' : 'Saved. Dictation is off.', 'dictation');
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
        <label htmlFor="voice-key">Key</label>
        <select id="voice-key" value={key} onChange={event => {
          const next = data.keys.find(item => item.id === event.target.value);
          setKey(event.target.value);
          // The suggestion is a value, never a placeholder that looks like one. It follows the key's provider until the
          // administrator edits it.
          if (next && (!model.trim() || model === filled.current)) {
            filled.current = data.suggested_models[next.provider] || '';
            setModel(filled.current);
          }
        }}>
          <option value="">Choose a key</option>
          {data.keys.map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}</select>
        {chosen?.provider === 'openai' && <><label htmlFor="voice-base-url">Server URL</label>
          <input id="voice-base-url" type="url" value={baseUrl} placeholder="https://speech.example.com" onChange={event => setBaseUrl(event.target.value)}/></>}
        {chosen?.provider === 'openai-api' && <p className="muted small">Recordings go to {data.openai_api_base}.</p>}
        <label htmlFor="voice-model">Transcription model</label>
        <input id="voice-model" value={model} spellCheck={false} aria-describedby="voice-model-help" onChange={event => setModel(event.target.value)}/>
        <p className="muted small" id="voice-model-help">{chosen ? `The model that the endpoint serves, for example ${data.suggested_models[chosen.provider]}.`
          : 'Choose a key first.'}</p>
        <div className="voice-settings-actions">
          {data.dictation
            ? <><button type="button" onClick={() => dictation(true)}>Save changes</button>
              <button type="button" className="secondary" id="voice-dictation-off" onClick={() => dictation(false)}>Turn dictation off</button></>
            : <button type="button" id="voice-dictation-on" disabled={!key || !model.trim()} onClick={() => dictation(true)}>Turn dictation on</button>}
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
