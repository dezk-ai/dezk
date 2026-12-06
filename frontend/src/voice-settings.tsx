/* ADR 0305: the Voice card of the Models tab.
 * A company administrator chooses which browser voices the chat may use to read replies aloud.
 * An online browser voice sends the reply text to the browser vendor; "Local only" keeps it on the device, and "Off"
 * removes Listen and Auto-read replies. This is an application guard, not a boundary. */
import {useState} from 'react';
import {createRoot} from 'react-dom/client';
import type {BrowserVoices} from './read-aloud';

export type VoiceSnapshot = {browser_voices: BrowserVoices; browser_voice_choices: {value: BrowserVoices; label: string; help: string}[]};

function VoiceSettings({initial, csrf}: {initial: VoiceSnapshot; csrf: string}) {
  const [data, setData] = useState(initial), [busy, setBusy] = useState(false), [status, setStatus] = useState('');
  async function save(value: BrowserVoices) {
    setBusy(true); setStatus('');
    try {
      const response = await fetch('/company/voice-settings', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({browser_voices: value})});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) { setStatus(body.error || 'The setting was not saved. Try again.'); return; }
      setData(body); setStatus('Saved. Members see the change the next time they open or reload Dezk.');
    } catch {
      setStatus('The setting was not saved. Check your connection and try again.');
    } finally { setBusy(false); }
  }
  return <section className="voice-settings" aria-labelledby="voice-settings-title">
    <h3 id="voice-settings-title" className="cap">Voice</h3>
    <fieldset className="voice-settings-choices" disabled={busy}>
      <legend>Browser voices for reading replies aloud</legend>
      {data.browser_voice_choices.map(choice => <label key={choice.value} className="voice-settings-choice">
        <input type="radio" name="browser-voices" value={choice.value} checked={data.browser_voices === choice.value}
          onChange={() => save(choice.value)}/>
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
