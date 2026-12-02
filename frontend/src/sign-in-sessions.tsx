/* How long a member's sign-in lasts, in the Security tab for security
 * administrators. The server checks the role, the closed choices, and the platform
 * ceilings; a saved change applies to every signed-in member at once. */
import {useContext, useEffect, useState, type FormEvent} from 'react';
import {SectionFeedbackContext} from './section-feedback';

type Snapshot = {revision: number | null; idle_seconds: number; absolute_seconds: number; idle_choices: number[];
  absolute_choices: number[]; default: {idle_seconds: number; absolute_seconds: number}; saved_at: string};
const API = '/company/sign-in-sessions/api/';

export function duration(seconds: number) {
  if (seconds % 86400 === 0) return seconds === 86400 ? '1 day' : `${seconds / 86400} days`;
  if (seconds % 3600 === 0) return seconds === 3600 ? '1 hour' : `${seconds / 3600} hours`;
  return `${Math.round(seconds / 60)} minutes`;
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
        body: JSON.stringify({idle_seconds: Number(form.get('idle')), absolute_seconds: Number(form.get('absolute')),
          expected_revision: data.revision})});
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
      <label>Sign out after inactivity <select name="idle" defaultValue={data.idle_seconds} key={`idle-${data.revision}`}>
        {data.idle_choices.map(value => <option key={value} value={value}>{duration(value)}</option>)}</select></label>
      <label>Maximum session length <select name="absolute" defaultValue={data.absolute_seconds} key={`absolute-${data.revision}`}>
        {data.absolute_choices.map(value => <option key={value} value={value}>{duration(value)}</option>)}</select></label>
      <p className="muted small">{data.revision === null
        ? `Not chosen yet: members are signed out after ${duration(data.default.idle_seconds)} of inactivity, and after ${duration(data.default.absolute_seconds)} at most.`
        : `Saved ${new Date(data.saved_at).toLocaleString()}.`} Company setting changes still need a sign-in from the last 4 hours.</p>
      <button disabled={busy}>Save sign-in sessions</button>
    </form>
  </section>;
}
