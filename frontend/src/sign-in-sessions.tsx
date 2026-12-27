/* How long a member's sign-in lasts, in the Security tab for security
 * administrators. The server checks the role, the closed choices, and the platform
 * ceilings; a saved change applies to every signed-in member at once. */
import {useContext, useEffect, useState, type FormEvent} from 'react';
import {SectionFeedbackContext} from './section-feedback';

type LimitValue = number | null;
type Snapshot = {revision: number | null; idle_seconds: LimitValue; absolute_seconds: LimitValue; idle_choices: LimitValue[];
  absolute_choices: LimitValue[]; default: {idle_seconds: LimitValue; absolute_seconds: LimitValue}; saved_at: string};
const API = '/company/sign-in-sessions/api/';

export function duration(seconds: LimitValue) {
  if (seconds === null) return 'Off';
  if (seconds % 86400 === 0) return seconds === 86400 ? '1 day' : `${seconds / 86400} days`;
  if (seconds % 3600 === 0) return seconds === 3600 ? '1 hour' : `${seconds / 3600} hours`;
  return `${Math.round(seconds / 60)} minutes`;
}

const toOptionValue = (value: LimitValue) => value === null ? '' : String(value);
const fromOptionValue = (value: FormDataEntryValue | null): LimitValue => value === null || value === '' ? null : Number(value);

function defaultNote(defaults: {idle_seconds: LimitValue; absolute_seconds: LimitValue}) {
  const {idle_seconds: idle, absolute_seconds: absolute} = defaults;
  if (idle === null && absolute === null) {
    return 'Not chosen yet: inactivity sign-out and maximum session length are off.';
  }
  if (idle === null) {
    return `Not chosen yet: inactivity sign-out is off, and members are signed out after ${duration(absolute)} at most.`;
  }
  if (absolute === null) {
    return `Not chosen yet: members are signed out after ${duration(idle)} of inactivity, with no maximum session length.`;
  }
  return `Not chosen yet: members are signed out after ${duration(idle)} of inactivity, and after ${duration(absolute)} at most.`;
}

export function SignInSessions({csrf}: {csrf: string}) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const section = useContext(SectionFeedbackContext);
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
  if (hidden) return null;
  if (!data) return error ? <p className="security-message error" role="alert">{error}</p> : null;
  const save = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    setBusy(true); setError(''); section?.clear();
    try {
      const response = await fetch(API, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({idle_seconds: fromOptionValue(form.get('idle')),
          absolute_seconds: fromOptionValue(form.get('absolute')), expected_revision: data.revision})});
      const reply = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(reply.error || 'The change was refused.');
      setData(reply as Snapshot);
      const done = 'Sign-in session limits saved. They apply to everyone who is signed in now.';
      if (section) section.notify('ok', done); else setError('');
    } catch (cause) {
      const message = cause instanceof Error && cause.message ? cause.message : 'The change could not be saved.';
      if (section) section.notify('error', message); else setError(message);
    } finally { setBusy(false); }
  };
  return <section className="security-card" id="sign-in-sessions">
    <div className="security-card-head"><h2>Sign-in sessions</h2>
      <p className="muted">Choose how long members stay signed in. A shorter limit signs out sessions that are already past it.</p></div>
    {error && <p className="security-message error" role="alert">{error}</p>}
    <form className="security-form" onSubmit={event => void save(event)}>
      <label>Sign out after inactivity <select name="idle" defaultValue={toOptionValue(data.idle_seconds)} key={`idle-${data.revision}-${toOptionValue(data.idle_seconds)}`}>
        {data.idle_choices.map(value => <option key={toOptionValue(value)} value={toOptionValue(value)}>{duration(value)}</option>)}</select></label>
      <label>Maximum session length <select name="absolute" defaultValue={toOptionValue(data.absolute_seconds)} key={`absolute-${data.revision}-${toOptionValue(data.absolute_seconds)}`}>
        {data.absolute_choices.map(value => <option key={toOptionValue(value)} value={toOptionValue(value)}>{duration(value)}</option>)}</select></label>
      <p className="muted small">{data.revision === null
        ? defaultNote(data.default)
        : `Saved ${new Date(data.saved_at).toLocaleString()}.`}</p>
      <button disabled={busy}>Save sign-in sessions</button>
    </form>
  </section>;
}
