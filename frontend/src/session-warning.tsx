/* A warning before an idle sign-out, and a notice before the maximum
 * session length. The server keeps the time of the session's last activity and its
 * company's limits; this view reads them before it warns, so input in another tab
 * of the same session counts. Reading the limits is not activity. "Stay signed in"
 * reports activity, which the server records as input. */
import {createRoot} from 'react-dom/client';
import {useEffect, useRef, useState} from 'react';
import {pageCsrf, post} from './client';

const WARN_SECONDS = 120;
const MAXIMUM_NOTICE_SECONDS = 600;
type Limits = {idle_limit: number; idle_remaining: number; maximum_remaining: number};

async function read(): Promise<Limits | null> {
  const response = await fetch('/api/session/limits', {credentials: 'same-origin', headers: {Accept: 'application/json'}});
  if (response.status === 401) {
    const body = await response.json().catch(() => ({}));
    window.dispatchEvent(new CustomEvent('platform-signed-out', {detail: {reason: body.reason || 'idle'}}));
    return null;
  }
  return response.ok ? response.json() : null;
}

const minutes = (seconds: number) => seconds >= 60 ? `${Math.ceil(seconds / 60)} minutes` : `${seconds} seconds`;

function SessionWarning() {
  const [idle, setIdle] = useState<number | null>(null);
  const [maximum, setMaximum] = useState<number | null>(null);
  const [noticeClosed, setNoticeClosed] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const stay = useRef<HTMLButtonElement>(null);

  const schedule = (limits: Limits | null) => {
    window.clearTimeout(timer.current);
    if (!limits) return;
    const warn = limits.idle_remaining <= WARN_SECONDS;
    setIdle(warn ? limits.idle_remaining : null);
    setMaximum(limits.maximum_remaining <= MAXIMUM_NOTICE_SECONDS ? limits.maximum_remaining : null);
    // While warning, read again often so another tab's input closes the warning.
    const next = warn ? Math.min(15, Math.max(1, limits.idle_remaining))
      : Math.max(5, Math.min(limits.idle_remaining - WARN_SECONDS,
        limits.maximum_remaining > MAXIMUM_NOTICE_SECONDS ? limits.maximum_remaining - MAXIMUM_NOTICE_SECONDS : Infinity, 3600));
    timer.current = window.setTimeout(() => void read().then(schedule).catch(() => schedule(limits)), next * 1000);
  };

  useEffect(() => {
    void read().then(schedule).catch(() => {});
    return () => window.clearTimeout(timer.current);
  }, []);
  useEffect(() => { if (idle !== null) stay.current?.focus(); }, [idle !== null]);

  const keep = () => post<Limits>('/api/session/activity', pageCsrf()).then(schedule).catch(() => {});
  return <>
    {idle !== null && <section className="session-ended session-warning" role="alertdialog" aria-modal="true"
      aria-labelledby="session-warning-title" aria-describedby="session-warning-text">
      <div className="login-card auth-card">
        <h1 id="session-warning-title">Are you still there?</h1>
        <p id="session-warning-text">You'll be signed out in {minutes(idle)} because of inactivity.</p>
        <button ref={stay} type="button" className="auth-action" onClick={keep}>Stay signed in</button>
      </div>
    </section>}
    {idle === null && maximum !== null && !noticeClosed && <p className="session-maximum-notice" role="status">
      Your session reaches its maximum length in {minutes(maximum)}. You'll need to sign in again then.
      <button type="button" className="quiet small-button" onClick={() => setNoticeClosed(true)}>Dismiss</button>
    </p>}
  </>;
}

export function mountSessionWarning(container: HTMLElement) {
  const root = createRoot(container);
  root.render(<SessionWarning/>);
  return {clear() { root.render(null); }};
}
