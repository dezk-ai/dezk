/* ADR 0147 slice 4: the company's conversation retention period, in the Security
 * tab for security administrators. The server checks the role and every bound;
 * this page only offers them. */
import {useContext, useEffect, useRef, useState, type FormEvent} from 'react';
import {ReasonAction} from './reason-action';
import {SectionFeedbackContext} from './section-feedback';
// docs/editions.md: an extension may replace the notes (`text`) and add cards after the period (`retention.card`).
import {Slot, slotText, useSlot} from './slots';

/** What a `retention.card` entry receives: the answer of the retention API, and the send of its actions. */
export type RetentionProps = {view: Record<string, unknown>; busy: boolean;
  send: (body: Record<string, unknown>, form: HTMLFormElement, done: string) => Promise<void>};

/** What the hook of a `retention.card` entry gives: the text of the period in place of the range, and a note after it. */
export type RetentionPeriod = {period?: string; note?: string};

type Snapshot = {schema: 1; revision: number | null; conversation_days: number | null; changed_at: string | null;
  changed_by: string | null; minimum_days: number; maximum_days: number} & Record<string, unknown>;

const PRESETS: [number, string][] = [[90, '90 days'], [180, '6 months'], [365, '1 year'], [1095, '3 years'],
  [1825, '5 years'], [2555, '7 years'], [3650, '10 years']];
const API = '/company/retention/api/';

function period(days: number) {
  const preset = PRESETS.find(([value]) => value === days);
  return preset ? `${preset[1]} (${days.toLocaleString()} days)` : `${days.toLocaleString()} days`;
}

export function Retention({csrf}: {csrf: string}) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  // In a Security section, save feedback shows in the section's sticky header.
  const section = useContext(SectionFeedbackContext);
  const periodForm = useRef<HTMLFormElement>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    if (data && periodForm.current) section?.baseline(periodForm.current);
  }, [data?.revision, data?.conversation_days, section]);
  useEffect(() => {
    let live = true;
    fetch(API, {credentials: 'same-origin', cache: 'no-store'}).then(async response => {
      if (response.status === 404) { if (live) setHidden(true); return; }
      if (!response.ok || response.redirected) throw new Error();
      const body = await response.json() as Snapshot;
      if (live && body.schema === 1) setData(body);
    }).catch(() => { if (live) setError('Retention settings could not be loaded. Try refreshing.'); });
    return () => { live = false; };
  }, []);
  async function send(body: Record<string, unknown>, form: HTMLFormElement, done: string) {
    if (busy) return;
    setBusy(true); setError(''); setNotice(''); section?.clear();
    try {
      const response = await fetch(API, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf}, body: JSON.stringify(body)});
      const reply = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(reply.error || 'The change was refused.');
      setData(reply as Snapshot); form.reset();
      if (section) section.notify('ok', done); else setNotice(done);
    } catch (cause) {
      const message = cause instanceof Error && cause.message ? cause.message : 'The change could not be saved.';
      if (section) section.notify('error', message); else setError(message);
    } finally { setBusy(false); }
  }
  if (hidden) return null;
  if (!data) return error ? <p className="security-message error" role="alert">{error}</p> : null;
  const field = (form: HTMLFormElement, name: string) => String(new FormData(form).get(name) || '');
  const hooked = useSlot('retention.card').find(entry => entry.hook);
  const shown = (hooked?.hook!({view: data, busy, send} satisfies RetentionProps) ?? {}) as RetentionPeriod;
  const savePeriod = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    void send({action: 'period', conversation_days: Number(field(form, 'days')), reason: field(form, 'reason'),
      expected_revision: data.revision}, form, 'Retention period saved.');
  };
  return <>
    {(error || notice) && <p className={'security-message' + (error ? ' error' : '')} role={error ? 'alert' : 'status'}>{error || notice}</p>}
    <section className="security-card" id="retention">
      <div className="security-card-head"><h2>Retention</h2>
        <p className="muted">{slotText('retention.help', 'How long conversations are kept before the retention run deletes them.')}</p></div>
      <p id="retention-current">{data.conversation_days === null
        ? 'No company period is set; conversations follow the platform default.'
        : <>Conversations are kept for <strong>{period(data.conversation_days)}</strong>.</>}
        {data.changed_by && <span className="muted"> Set by {data.changed_by} on {new Date(data.changed_at!).toLocaleDateString()}.</span>}</p>
      <form ref={periodForm} className="security-row-form retention-form" onSubmit={savePeriod}>
        <label>Days to keep conversations <input key={data.revision ?? 'initial'} name="days" type="number" required min={data.minimum_days} max={data.maximum_days}
          step={1} list="retention-presets" defaultValue={data.conversation_days ?? data.minimum_days}/></label>
        <datalist id="retention-presets">{PRESETS.filter(([value]) => value <= data.maximum_days)
          .map(([value, label]) => <option key={value} value={value}>{label}</option>)}</datalist>
        <ReasonAction id="retention-period-reason" placeholder="Why this period">
          <button type="submit" disabled={busy}>Save period</button></ReasonAction>
      </form>
      <p className="muted small">{shown.period ?? <>From {data.minimum_days} to {data.maximum_days.toLocaleString()} days.</>}
        {shown.note && ` ${shown.note}`}
        {slotText('retention.own', 'Attached files are deleted with their turns.')}</p>
    </section>
    <Slot<RetentionProps> name="retention.card" props={{view: data, busy, send}}/>
  </>;
}
