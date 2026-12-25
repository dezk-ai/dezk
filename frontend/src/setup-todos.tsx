/* The Admin Overview setup to-do list. One read serves the list and the
 * open-step badges on the Admin entry and the Overview tab; a change reads it again.
 * The server decides every state and permission; this view only shows them. */
import {useState, useSyncExternalStore} from 'react';
import {pageCsrf as csrf} from './client';

export type SetupStep = {key: string; level: 'required' | 'recommended' | 'optional'; title: string; why: string;
  state: 'open' | 'partial' | 'done' | 'dismissed'; detail: string; review: boolean; may: boolean; href: string; who: string; security: boolean;
  external_href?: string; external_label?: string};
type Setup = {steps: SetupStep[]; open: number; done: number; total: number};

const API = '/company/setup/api/';
let current: Setup | null = null;
let lastPayload = '';
let loading = false;
const listeners = new Set<() => void>();
const changed = () => listeners.forEach(listener => listener());
const subscribe = (listener: () => void) => { listeners.add(listener); return () => listeners.delete(listener); };

export async function loadSetup() {
  if (loading) return;
  loading = true;
  try {
    const response = await fetch(API, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
    if (response.ok) {
      const text = await response.text();
      if (text !== lastPayload) {
        lastPayload = text;
        current = JSON.parse(text) as Setup;
        changed();
      }
    }
  } catch { /* the list stays as it was */ } finally { loading = false; }
}

async function act(step: string, action: 'dismiss' | 'restore' | 'confirm') {
  const response = await fetch(API, {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': 'application/json', Accept: 'application/json', 'X-CSRFToken': csrf() || ''},
    body: JSON.stringify({step, action})});
  const text = await response.text();
  let body: Setup & {error?: string} = {steps: [], open: 0, done: 0, total: 0};
  try { body = JSON.parse(text); } catch { /* handled below */ }
  if (!response.ok) throw new Error(body.error || 'The setup step could not be changed. Try again.');
  lastPayload = text;
  current = body; changed();
}

export function useSetupCount() {
  return useSyncExternalStore(subscribe, () => current?.open ?? 0);
}

/** The open-step count as a small badge; nothing when no step is open. */
export function SetupBadge() {
  const count = useSetupCount();
  return count ? <span className="setup-badge" aria-label={`${count} setup ${count === 1 ? 'step' : 'steps'} to do`}>{count}</span> : null;
}

const MARK: Record<SetupStep['state'], [string, string]> = {
  done: ['✓', 'Done'], partial: ['', 'Partly done'], open: ['', 'Not done'], dismissed: ['–', 'Not needed']};

type Run = (step: SetupStep, action: 'dismiss' | 'restore' | 'confirm') => void;
type Open = (event: React.MouseEvent<HTMLAnchorElement>, step: SetupStep) => void;

/** One checklist row: a check mark for its state, why it matters or what is started, and its actions. */
function Row({step, open, busy, run}: {step: SetupStep; open: Open; busy: boolean; run: Run}) {
  const [mark, label] = MARK[step.state];
  const todo = step.state === 'open' || step.state === 'partial';
  return <li className={`setup-step setup-${step.state} setup-${step.level}${step.may ? '' : ' setup-locked'}`} data-step={step.key}>
    <span className={`setup-check setup-check-${step.state}`} role="img" aria-label={label} title={label}>{mark}</span>
    <div className="setup-step-text">
      <strong>{step.title}</strong>
      {step.level === 'required' && step.state !== 'done' && <span className="setup-tag setup-tag-required">Required</span>}
      {step.state === 'partial' && <span className="setup-tag setup-tag-partial">Started</span>}
      {step.state === 'dismissed' && <span className="setup-tag">Not needed</span>}
      {step.state !== 'done' && <p className="small">{step.detail || step.why}</p>}
      {todo && !step.may && <p className="muted small">{step.who} can do this.</p>}
    </div>
    {step.may && step.state !== 'done' && <div className="setup-step-actions">
      {step.state === 'dismissed'
        ? <button type="button" className="quiet small-button" disabled={busy} onClick={() => run(step, 'restore')}>Show again</button>
        : <>
          {step.external_href && <a className="setup-go setup-external" href={step.external_href} target="_blank" rel="noopener noreferrer">
            {step.external_label || 'Open portal'} ↗</a>}
          <a className="setup-go" href={step.href} onClick={event => open(event, step)}>
            {step.review ? 'Review' : step.state === 'partial' ? 'Continue' : 'Set up'} →</a>
          {step.review && <button type="button" className="secondary small-button" disabled={busy} onClick={() => run(step, 'confirm')}>Keep current settings</button>}
          {step.level !== 'required' && <button type="button" className="quiet small-button" disabled={busy}
            aria-label={`${step.title}: not needed`} onClick={() => run(step, 'dismiss')}>Not needed</button>}
        </>}
    </div>}
  </li>;
}

/** The checklist at the top of the Overview. `open` follows a step's link inside the Admin modal. */
export function SetupList({open}: {open: Open}) {
  const data = useSyncExternalStore(subscribe, () => current);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  if (!data) return null;
  const run: Run = (step, action) => {
    setBusy(true); setError('');
    act(step.key, action).catch(exc => setError((exc as Error).message)).finally(() => setBusy(false));
  };
  const main = data.steps.filter(step => step.level !== 'optional');
  const optional = data.steps.filter(step => step.level === 'optional');
  const optionalDone = optional.filter(step => step.state === 'done').length;
  const complete = data.done === data.total;
  const percent = data.total ? Math.round(100 * data.done / data.total) : 100;
  const rows = (steps: SetupStep[]) => <ul className="setup-list">{steps.map(step =>
    <Row key={step.key} step={step} open={open} busy={busy} run={run}/>)}</ul>;
  return <section className={'setup-todos' + (complete ? ' setup-complete' : '')} id="setup-todos" aria-labelledby="setup-todos-title">
    <div className="setup-head">
      <h3 id="setup-todos-title">{complete ? 'Setup complete' : 'Setup'}</h3>
      <span className="setup-count num">{data.done} of {data.total} done</span>
    </div>
    <div className="setup-progress" role="progressbar" aria-label="Setup progress" aria-valuemin={0} aria-valuemax={data.total}
      aria-valuenow={data.done}><span style={{width: `${percent}%`}}/></div>
    {error && <p className="error" role="alert">{error}</p>}
    {complete ? <details className="setup-more"><summary>Show the steps</summary>{rows(main)}</details> : rows(main)}
    {optional.length > 0 && <details className="setup-more">
      <summary>If you need it · {optionalDone} of {optional.length} done</summary>{rows(optional)}</details>}
  </section>;
}
