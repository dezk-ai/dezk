import {ModelLogo} from './model-logo';
import {badgeText, formatRetiringDate} from './model-pill';
import {useEffect, useRef, useState} from 'react';

type Choice = {id: string; label: string; source: string; transport: string; local_model: string;
  kind?: string; model?: string; base_url?: string; endpoint: string; warning: string; disabled: boolean;
  lifecycle?: 'active' | 'legacy' | 'retiring' | 'retired'; retires_on?: string; replacement?: string; replacement_label?: string;
  // The cost tier, "$" to "$$$$", at the rate the company pays; '' when not metered.
  tier?: string};
export type Snapshot = {selected: string; choices: Choice[]; action: string; no_model?: string; notices?: {setting: string; text: string}[]};

export function ModelPicker({snapshot, csrf}: {snapshot: Snapshot; csrf: string}) {
  const [selected, setSelected] = useState(snapshot.selected);
  const prevSelected = useRef(snapshot.selected);
  useEffect(() => {
    // React may run the updater after this effect has moved the ref, so it compares against this copy.
    const previous = prevSelected.current;
    setSelected(current =>
      current === previous || !snapshot.choices.some(item => item.id === current)
        ? snapshot.selected
        : current,
    );
    prevSelected.current = snapshot.selected;
  }, [snapshot.selected, snapshot.choices]);
  const choice = snapshot.choices.find(item => item.id === selected);
  const changed = selected !== snapshot.selected;
  return <form method="post" action={snapshot.action} id="model-selection-form">
    {(snapshot.notices || []).map(notice => <p key={notice.setting + notice.text} role="status" className="model-choice-warning model-notice">{notice.text}</p>)}
    {snapshot.no_model && <p role="status" id="model-selection-none" className="model-choice-warning">{snapshot.no_model}</p>}
    <input type="hidden" name="csrfmiddlewaretoken" value={csrf}/>
    <input type="hidden" name="transport" value={choice?.transport ?? ''}/>
    <input type="hidden" name="local_model" value={choice?.local_model ?? ''}/>
    <input type="hidden" name="endpoint" value={choice?.endpoint ?? ''}/>
    <label htmlFor="model-choice">Company default model</label>
    <div className="model-picker-line"><ModelLogo kind={choice?.kind} model={choice?.model || choice?.local_model} baseUrl={choice?.base_url}/><select id="model-choice" value={selected} onChange={event => setSelected(event.target.value)} aria-describedby="model-choice-help">
      {!selected && <option value="" disabled>No model selected</option>}
      {[...new Set(snapshot.choices.map(item => item.source))].map(source => <optgroup key={source} label={source}>
        {snapshot.choices.filter(item => item.source === source && (
          item.id === snapshot.selected || !item.lifecycle || item.lifecycle === 'active'
        )).map(item => <option key={item.id} value={item.id} disabled={item.disabled}>
          {item.label}{item.lifecycle === 'retiring' && item.retires_on ? ` (retiring ${formatRetiringDate(item.retires_on)})` : item.lifecycle === 'legacy' ? ' (legacy)' : item.lifecycle === 'retired' ? ' (retired)' : ''}{badgeText(item, 'label') ? ` · ${badgeText(item, 'label')}` : ''}{item.tier ? ` · ${item.tier}` : ''}{item.disabled ? ' — unavailable' : item.warning && (!item.lifecycle || item.lifecycle === 'active') ? ' — not served here' : ''}
        </option>)}
      </optgroup>)}
    </select></div>
    <p id="model-choice-help" className="muted small">Choose one default. This does not limit the company to one model. Changes apply on the next turn to agents that follow this default.</p>
    <p id="model-cost-help" className="muted small">$ to $$$$ compares the company’s models by an estimated price per million tokens, three input tokens for each output token, at the price that applies to the company. The cheapest is $, the most expensive $$$$, and the others $$ or $$$. A model with no price shows no tier.</p>
    <details className="admin-help"><summary>How a member’s model is chosen</summary><ul>
      <li>An agent uses this company default unless its group settings or its own allowed model choice select another model.</li>
      <li>Members whose groups inherit the company model catalog can choose any company model. To limit the choice, turn off “Inherit the company model catalog” in People › Groups and select the allowed models. A group can also set its own default.</li>
      <li>Members choose an allowed model for each agent from its model selector or Edit agent settings. A member in several groups may use only the models every one of those groups allows.</li>
      <li>If the member’s groups name different defaults, the company default is used when it is allowed. Otherwise model use is unavailable, with an explanation, rather than a guess.</li>
    </ul></details>
    {choice?.warning && <p role="status" className="model-choice-warning">{choice.warning}</p>}
    <button type="submit" disabled={!changed || !choice || choice.disabled}>Save company default</button>
    {changed && <span className="muted small model-unsaved">Not saved yet</span>}
  </form>;
}
