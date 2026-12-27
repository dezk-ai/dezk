/* How long a member's sign-in lasts, in the Security tab for security
 * administrators. The server checks the role, the closed choices, and the platform
 * ceilings; a saved change applies to every signed-in member at once. */
import {useContext, useEffect, useRef, useState, type FormEvent} from 'react';
import {createPortal} from 'react-dom';
import {SectionFeedbackContext} from './section-feedback';

type LimitValue = number | null;
type Snapshot = {revision: number | null; idle_seconds: LimitValue; absolute_seconds: LimitValue; idle_choices: LimitValue[];
  absolute_choices: LimitValue[]; default: {idle_seconds: LimitValue; absolute_seconds: LimitValue}; saved_at: string};
type ConfirmationStep = {heading: string; message: string; confirm: string; danger: boolean};
type PendingSave = {idle: LimitValue; absolute: LimitValue; steps: ConfirmationStep[]};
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

function confirmationsFor(current: Snapshot, nextIdle: LimitValue, nextAbsolute: LimitValue): ConfirmationStep[] {
  const steps: ConfirmationStep[] = [];
  if (current.absolute_seconds !== null && nextAbsolute === null) {
    steps.push({
      heading: 'Turn off maximum session length?',
      message: 'A stolen session cookie stays valid until sign-out, suspension, a password reset, a limit change, or 30 days without any request.',
      confirm: 'Turn off limit',
      danger: true,
    });
  }
  if (current.idle_seconds === null && nextIdle !== null) {
    steps.push({
      heading: 'Turn on inactivity sign-out?',
      message: 'Automatic logout after idle is a security boost, but it disrupts work and may cause a decrease in team productivity.',
      confirm: 'Turn on inactivity sign-out',
      danger: false,
    });
  }
  return steps;
}

export function SignInSessions({csrf}: {csrf: string}) {
  const [data, setData] = useState<Snapshot | null>(null);
  const [hidden, setHidden] = useState(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<PendingSave | null>(null);
  const section = useContext(SectionFeedbackContext);
  const saveButton = useRef<HTMLButtonElement>(null);
  const confirmButton = useRef<HTMLButtonElement>(null);
  const modalRef = useRef<HTMLDivElement>(null);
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
    if (currentStep) confirmButton.current?.focus();
    else if (returnFocus.current) { returnFocus.current = false; saveButton.current?.focus(); }
  }, [currentStep]);
  useEffect(() => {
    if (!currentStep) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        if (!busy) { returnFocus.current = true; setPending(null); }
        return;
      }
      if (event.key !== 'Tab' || !modalRef.current) return;
      if (busy) { event.preventDefault(); return; }
      const buttons = [...modalRef.current.querySelectorAll<HTMLElement>('button:not([disabled])')];
      if (!buttons.length) { event.preventDefault(); return; }
      const first = buttons[0], last = buttons[buttons.length - 1];
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !modalRef.current.contains(active))) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (active === last || !modalRef.current.contains(active))) {
        event.preventDefault(); first.focus();
      }
    };
    document.addEventListener('keydown', onKey, true);
    return () => document.removeEventListener('keydown', onKey, true);
  }, [currentStep, busy]);
  if (hidden) return null;
  if (!data) return error ? <p className="security-message error" role="alert">{error}</p> : null;
  const commit = async (idle: LimitValue, absolute: LimitValue) => {
    if (busy) return;
    setBusy(true); setError(''); section?.clear();
    try {
      const response = await fetch(API, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
        body: JSON.stringify({idle_seconds: idle, absolute_seconds: absolute, expected_revision: data.revision})});
      const reply = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(reply.error || 'The change was refused.');
      setData(reply as Snapshot);
      const done = 'Sign-in session limits saved. They apply to everyone who is signed in now.';
      if (section) section.notify('ok', done); else setError('');
    } catch (cause) {
      const message = cause instanceof Error && cause.message ? cause.message : 'The change could not be saved.';
      if (section) section.notify('error', message); else setError(message);
    } finally {
      setBusy(false);
      returnFocus.current = true;
      setPending(null);
    }
  };
  const save = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busy) return;
    const form = new FormData(event.currentTarget);
    const nextIdle = fromOptionValue(form.get('idle'));
    const nextAbsolute = fromOptionValue(form.get('absolute'));
    const steps = confirmationsFor(data, nextIdle, nextAbsolute);
    if (steps.length > 0) {
      setPending({idle: nextIdle, absolute: nextAbsolute, steps});
      return;
    }
    void commit(nextIdle, nextAbsolute);
  };
  const cancelConfirm = () => {
    if (busy) return;
    returnFocus.current = true;
    setPending(null);
  };
  const proceedConfirm = () => {
    if (busy || !pending) return;
    if (pending.steps.length > 1) {
      setPending({...pending, steps: pending.steps.slice(1)});
      return;
    }
    void commit(pending.idle, pending.absolute);
  };
  return <section className="security-card" id="sign-in-sessions">
    <div className="security-card-head"><h2>Sign-in sessions</h2>
      <p className="muted">Choose how long members stay signed in. A shorter limit signs out sessions that are already past it.</p></div>
    {error && <p className="security-message error" role="alert">{error}</p>}
    <form className="security-form" onSubmit={save}>
      <label>Sign out after inactivity <select name="idle" defaultValue={toOptionValue(data.idle_seconds)} key={`idle-${data.revision}-${toOptionValue(data.idle_seconds)}`}>
        {data.idle_choices.map(value => <option key={toOptionValue(value)} value={toOptionValue(value)}>{duration(value)}</option>)}</select></label>
      <label>Maximum session length <select name="absolute" defaultValue={toOptionValue(data.absolute_seconds)} key={`absolute-${data.revision}-${toOptionValue(data.absolute_seconds)}`}>
        {data.absolute_choices.map(value => <option key={toOptionValue(value)} value={toOptionValue(value)}>{duration(value)}</option>)}</select></label>
      <p className="muted small">{data.revision === null
        ? defaultNote(data.default)
        : `Saved ${new Date(data.saved_at).toLocaleString()}.`}</p>
      <button ref={saveButton} disabled={busy}>Save sign-in sessions</button>
    </form>
    {currentStep && createPortal(
      <div className="confirm-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) cancelConfirm(); }}>
        <div ref={modalRef} className="room-confirm confirm-modal" role="dialog" aria-modal="true"
          aria-labelledby="sign-in-sessions-confirm-title" aria-describedby="sign-in-sessions-confirm-text">
          <h3 id="sign-in-sessions-confirm-title" className="confirm-modal-title">{currentStep.heading}</h3>
          <p id="sign-in-sessions-confirm-text" className="confirm-modal-question">{currentStep.message}</p>
          <div className="confirm-modal-actions">
            <button ref={confirmButton} type="button"
              className={currentStep.danger ? 'secondary small-button danger' : 'small-button'}
              disabled={busy} onClick={proceedConfirm}>{currentStep.confirm}</button>
            <button type="button" className="secondary small-button" disabled={busy} onClick={cancelConfirm}>Cancel</button>
          </div>
        </div>
      </div>,
      document.body,
    )}
  </section>;
}
