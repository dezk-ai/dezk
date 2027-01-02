/* How long a member's sign-in lasts, in the Security tab for security
 * administrators. The server checks the role, the closed choices, and the platform
 * ceilings; a saved change applies to every signed-in member at once. */
import {useContext, useEffect, useRef, useState, type FormEvent} from 'react';
import {ConfirmDialog} from './confirm';
import {SectionFeedbackContext} from './section-feedback';

type LimitValue = number | null;
type Snapshot = {revision: number | null; idle_seconds: LimitValue; absolute_seconds: LimitValue;
  max_concurrent_sessions?: LimitValue; idle_choices: LimitValue[]; absolute_choices: LimitValue[];
  concurrent_choices?: LimitValue[]; default: {idle_seconds: number; absolute_seconds: number}; saved_at: string};
type ConfirmationStep = {heading: string; message: string; confirm: string; danger: boolean};
type PendingSave = {idle: LimitValue; absolute: LimitValue; concurrent: LimitValue; steps: ConfirmationStep[]};
const API = '/company/sign-in-sessions/api/';
const CONFIRMATIONS: Record<'maxOff' | 'idleOn', ConfirmationStep> = {
  maxOff: {
    heading: 'Turn off maximum session length?',
    message: 'A stolen session cookie stays valid until sign-out, suspension, a password reset, a limit change, or 30 days without any request.',
    confirm: 'Turn off limit',
    danger: true,
  },
  idleOn: {
    heading: 'Turn on inactivity sign-out?',
    message: 'Automatic logout after idle is a security boost, but it disrupts work and may cause a decrease in team productivity.',
    confirm: 'Turn on inactivity sign-out',
    danger: false,
  },
};

export function duration(seconds: LimitValue) {
  if (seconds === null) return 'Off';
  if (seconds % 86400 === 0) return seconds === 86400 ? '1 day' : `${seconds / 86400} days`;
  if (seconds % 3600 === 0) return seconds === 3600 ? '1 hour' : `${seconds / 3600} hours`;
  return `${Math.round(seconds / 60)} minutes`;
}

export function SignInSessions({csrf}: {csrf: string}) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingSave | null>(null);
  const section = useContext(SectionFeedbackContext);
  const saveButton = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const currentStep = pending?.steps[0] ?? null;
  useEffect(() => {
    let live = true;
    fetch(API, {credentials: 'same-origin', cache: 'no-store'}).then(async response => {
      if (response.status === 404) { if (live) setHidden(true); return; }
      if (!response.ok || response.redirected) throw new Error();
      const body = await response.json() as Snapshot;
      if (live) setData(body);
    }).catch(() => { if (live) setError('Sign-in session settings could not be loaded. Try refreshing.'); });
    return () => { live = false; };
  }, []);
  useEffect(() => {
    if (!currentStep && returnFocus.current) { returnFocus.current = false; saveButton.current?.focus(); }
  }, [currentStep]);
  if (hidden) return null;
  if (!data) return error ? <p className="security-message error" role="alert">{error}</p> : null;
  const hasConcurrent = Array.isArray(data.concurrent_choices);
  const commit = async (idle: LimitValue, absolute: LimitValue, concurrent: LimitValue) => {
    if (busy) return;
    setBusy(true); setError(''); section?.clear();
    try {
      const payload: Record<string, LimitValue> = {
        idle_seconds: idle, absolute_seconds: absolute, expected_revision: data.revision,
      };
      if (hasConcurrent) payload.max_concurrent_sessions = concurrent;
      const response = await fetch(API, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify(payload)});
      const reply = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(reply.error || 'The change was refused.');
      setData(reply as Snapshot);
      const done = 'Sign-in session limits saved. They apply to everyone who is signed in now.';
      if (section) section.notify('ok', done); else setError('');
    } catch (cause) {
      const message = cause instanceof Error && cause.message ? cause.message : 'The change could not be saved.';
      if (section) section.notify('error', message); else setError(message);
    } finally {
      setBusy(false); returnFocus.current = true; setPending(null);
    }
  };
  const save = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    const rawIdle = form.get('idle'), rawAbsolute = form.get('absolute');
    const rawConcurrent = hasConcurrent ? form.get('concurrent') : null;
    const nextIdle = rawIdle ? Number(rawIdle) : null;
    const nextAbsolute = rawAbsolute ? Number(rawAbsolute) : null;
    const nextConcurrent = rawConcurrent ? Number(rawConcurrent) : null;
    const steps: ConfirmationStep[] = [];
    if (data.absolute_seconds !== null && nextAbsolute === null) steps.push(CONFIRMATIONS.maxOff);
    if (data.idle_seconds === null && nextIdle !== null) steps.push(CONFIRMATIONS.idleOn);
    if (steps.length) setPending({idle: nextIdle, absolute: nextAbsolute, concurrent: nextConcurrent, steps});
    else void commit(nextIdle, nextAbsolute, nextConcurrent);
  };
  const cancelConfirm = () => { if (!busy) { returnFocus.current = true; setPending(null); } };
  const proceedConfirm = () => {
    if (busy || !pending) return;
    if (pending.steps.length > 1) setPending({...pending, steps: pending.steps.slice(1)});
    else void commit(pending.idle, pending.absolute, pending.concurrent);
  };
  return <section className="security-card" id="sign-in-sessions">
    <div className="security-card-head"><h2>Sign-in sessions</h2>
      <p className="muted">Choose how long members stay signed in. A shorter limit signs out sessions that are already past it.</p></div>
    {error && <p className="security-message error" role="alert">{error}</p>}
    <form className="security-form" onSubmit={save}>
      <label>Sign out after inactivity <select name="idle" defaultValue={data.idle_seconds ?? ''} key={`idle-${data.revision}-${data.idle_seconds ?? ''}`}>
        {data.idle_choices.map(value => <option key={value ?? ''} value={value ?? ''}>{duration(value)}</option>)}</select></label>
      <label>Maximum session length <select name="absolute" defaultValue={data.absolute_seconds ?? ''} key={`absolute-${data.revision}-${data.absolute_seconds ?? ''}`}>
        {data.absolute_choices.map(value => <option key={value ?? ''} value={value ?? ''}>{duration(value)}</option>)}</select></label>
      {hasConcurrent && <label>Maximum concurrent sessions per member <select name="concurrent" defaultValue={data.max_concurrent_sessions ?? ''} key={`concurrent-${data.revision}-${data.max_concurrent_sessions ?? ''}`}>
        {data.concurrent_choices!.map(value => <option key={value ?? ''} value={value ?? ''}>
          {value === null ? 'Unlimited' : `${value} ${value === 1 ? 'session' : 'sessions'}`}</option>)}</select>
        <span className="muted small">When a member signs in past this limit, their oldest active session is signed out automatically.</span></label>}
      <p className="muted small">{data.revision === null
        ? `Not chosen yet: members are signed out after ${duration(data.default.idle_seconds)} of inactivity, and after ${duration(data.default.absolute_seconds)} at most.`
        : `Saved ${new Date(data.saved_at).toLocaleString()}.`}</p>
      <button ref={saveButton} disabled={busy}>Save sign-in sessions</button>
    </form>
    {currentStep && <ConfirmDialog key={currentStep.heading} heading={currentStep.heading}
      question={currentStep.message} confirm={currentStep.confirm} cancel="Cancel"
      danger={currentStep.danger} pending={busy} onConfirm={proceedConfirm} onCancel={cancelConfirm}/>}
  </section>;
}
