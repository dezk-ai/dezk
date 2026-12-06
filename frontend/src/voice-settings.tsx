/* ADR 0305: the Voice card of the Models tab.
 * A company administrator turns dictation on and chooses its endpoint from the company's model keys: an OpenAI API
 * key, or an OpenAI-compatible key with the server's URL, and the transcription model. Dictation is off by default.
 * The administrator also chooses which browser voices the chat may use to read replies aloud. An online browser voice
 * sends the reply text to the browser vendor; "Local only" keeps it on the device, and "Off" removes Listen and
 * Auto-read replies. These are application guards, not boundaries. */
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import type {BrowserVoices} from './read-aloud';

type KeyChoice = {id: string; name: string; provider: 'openai-api' | 'openai'; kind: string};
export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[];
  dictation: boolean; key: string; base_url: string; model: string; working: boolean; keys: KeyChoice[]; openai_api_base: string;
  suggested_models: Record<string, string>};

function VoiceSettings({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false), [status, setStatus] = useState('');
  const [key, setKey] = useState(initial.key), [baseUrl, setBaseUrl] = useState(initial.base_url), [model, setModel] = useState(initial.model);
  const chosen = data.keys.find(item => item.id === key);
  async function save(change: Record<string, unknown>, done: string) {
    setBusy(true); setStatus('');
    try {
      const response = await fetch('/company/voice-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(change)});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus(body.error || 'The setting was not saved. Try again.'); return; }
      setData(body); setKey(body.key); setBaseUrl(body.base_url); setModel(body.model); setStatus(done);
    } catch {
      setStatus('The setting was not saved. Check your connection and try again.');
    } finally { setBusy(false); }
  }
  const dictation = (enabled: boolean) => save({dictation: enabled, key: key || null,
    base_url: chosen?.provider === 'openai' ? baseUrl : '', model},
    enabled ? 'Saved. Members see the microphone the next time they open or reload Dezk.' : 'Saved. Dictation is off.');
  return <section className="voice-settings" aria-labelledby="voice-settings-title">
    <h3 id="voice-settings-title" className="cap">Voice</h3>
    <fieldset className="voice-settings-dictation" disabled={busy}>
      <legend>Dictation</legend>
      <p className="muted small">Members hold the microphone button to speak a message. Dezk sends each recording to the endpoint below with
        your company's key, puts the text in the message box for the member to check, and keeps no recording.</p>
      {!data.keys.length && <p className="muted small" id="voice-no-key">Add an OpenAI API key or an OpenAI-compatible key above to use dictation.</p>}
      <label className="voice-settings-field"><span>Key</span>
        <select id="voice-key" value={key} onChange={event => {
          const next = data.keys.find(item => item.id === event.target.value);
          setKey(event.target.value);
          if (next && !model) setModel(data.suggested_models[next.provider] || '');
        }}>
          <option value="">Choose a key</option>
          {data.keys.map(item => <option key={item.id} value={item.id}>{item.name} ({item.kind})</option>)}</select></label>
      {chosen?.provider === 'openai' && <label className="voice-settings-field"><span>Server URL</span>
        <input id="voice-base-url" type="url" value={baseUrl} placeholder="https://speech.example.com" onChange={event => setBaseUrl(event.target.value)}/></label>}
      {chosen?.provider === 'openai-api' && <p className="muted small">Recordings go to {data.openai_api_base}.</p>}
      <label className="voice-settings-field"><span>Model</span>
        <input id="voice-model" value={model} placeholder={chosen ? data.suggested_models[chosen.provider] : 'gpt-4o-mini-transcribe'}
          onChange={event => setModel(event.target.value)}/></label>
      <div className="voice-settings-actions">
        {data.dictation
          ? <><button type="button" className="secondary" onClick={() => dictation(true)}>Save changes</button>
            <button type="button" className="secondary" id="voice-dictation-off" onClick={() => dictation(false)}>Turn dictation off</button></>
          : <button type="button" id="voice-dictation-on" disabled={!key || !model} onClick={() => dictation(true)}>Turn dictation on</button>}
      </div>
      <p className="muted small" id="voice-dictation-state">{!data.dictation ? 'Dictation is off.'
        : data.working ? 'Dictation is on.' : 'Dictation is on, but it cannot work now: the key has no current version or company security does not permit its server.'}</p>
    </fieldset>
    <fieldset className="voice-settings-choices" disabled={busy}>
      <legend>Browser voices for reading replies aloud</legend>
      {data.browser_voice_choices.map(choice => <label key={choice.value} className="voice-settings-choice">
        <input type="radio" name="browser-voices" value={choice.value} checked={data.browser_voices === choice.value}
          onChange={() => save({browser_voices: choice.value}, 'Saved. Members see the change the next time they open or reload Dezk.')}/>
        <span><strong>{choice.label}</strong><small className="muted"> · {choice.help}</small></span></label>)}
    </fieldset>
    <p role="status" className="muted small">{status}</p>
  </section>;
}

export function mountVoiceSettings(root: HTMLElement, data: VoiceSnapshot, csrf: string) {
  const view = createRoot(root);
  view.render(<VoiceSettings initial={data} csrf={csrf}/>);
  return {clear: () => view.unmount()};
}
