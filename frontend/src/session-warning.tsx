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
type Limits = {idle_limit: number | null; idle_remaining: number | null; maximum_remaining: number | null};

type ReadResult = {kind: 'ok'; limits: Limits} | {kind: 'signed-out'} | {kind: 'retry'};

async function read(): Promise<ReadResult> {
  try {
    const response = await fetch('/api/session/limits', {credentials: 'same-origin', headers: {Accept: 'application/json'}});
    if (response.status === 401) {
      const body = await response.json().catch(() => ({}));
      window.dispatchEvent(new CustomEvent('platform-signed-out', {detail: {reason: body.reason || 'idle'}}));
      return {kind: 'signed-out'};
    }
    if (!response.ok) return {kind: 'retry'};
    return {kind: 'ok', limits: await response.json()};
  } catch {
    return {kind: 'retry'};
  }
}

const minutes = (seconds: number) => seconds >= 60 ? `${Math.ceil(seconds / 60)} minutes` : `${seconds} seconds`;

function SessionWarning() {
  const [idle, setIdle] = useState<number | null>(null);
  const [maximum, setMaximum] = useState<number | null>(null);
  const [noticeClosed, setNoticeClosed] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const stay = useRef<HTMLButtonElement>(null);
  const lastLimits = useRef<Limits | null>(null);
  const cancelled = useRef(false);

  const schedulePoll = (delayMs: number) => {
    window.clearTimeout(timer.current);
    if (cancelled.current) return;
    timer.current = window.setTimeout(() => void read().then(handleResult), delayMs);
  };

  const schedule = (limits: Limits | null) => {
    window.clearTimeout(timer.current);
    if (!limits || cancelled.current) return;
    lastLimits.current = limits;
    const warn = limits.idle_remaining !== null && limits.idle_remaining <= WARN_SECONDS;
    setIdle(warn ? limits.idle_remaining : null);
    setMaximum(limits.maximum_remaining !== null && limits.maximum_remaining <= MAXIMUM_NOTICE_SECONDS ? limits.maximum_remaining : null);
    // While warning, read again often so another tab's input closes the warning.
    // Poll at least hourly even when limits are off so the server can roll cookie expiry and pick up policy changes.
    const nextIdle = limits.idle_remaining === null ? Infinity : limits.idle_remaining - WARN_SECONDS;
    const nextMaximum = limits.maximum_remaining !== null && limits.maximum_remaining > MAXIMUM_NOTICE_SECONDS
      ? limits.maximum_remaining - MAXIMUM_NOTICE_SECONDS : Infinity;
    const next = warn ? Math.min(15, Math.max(1, limits.idle_remaining!))
      : Math.max(5, Math.min(nextIdle, nextMaximum, 3600));
    schedulePoll(next * 1000);
  };

  const handleResult = (result: ReadResult) => {
    if (cancelled.current || result.kind === 'signed-out') {
      window.clearTimeout(timer.current);
      return;
    }
    if (result.kind === 'retry') {
      schedulePoll(lastLimits.current ? 15_000 : 5_000);
      return;
    }
    schedule(result.limits);
  };

  useEffect(() => {
    cancelled.current = false;
    void read().then(handleResult);
    return () => {
      cancelled.current = true;
      window.clearTimeout(timer.current);
    };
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
