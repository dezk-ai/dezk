/* Member activity for the ADR 0098 idle limit. Input in this page or in the
 * same-origin desktop frame is reported to Django at most every five minutes,
 * or every third of a shorter idle limit,
 * so a member working in chat or on the desktop keeps the session, and a page
 * left alone does not. Background polling never reports. The report grants
 * nothing; Django decides whether the session is still current. */
import {pageCsrf, post, type ClientError} from './client';

const INTERVAL_MS = 5 * 60 * 1000;
// Report at least three times per idle limit, so a shortened limit in a live
// fixture still sees continuous input as activity.
export const interval = (idleSeconds: number) =>
  Number.isFinite(idleSeconds) && idleSeconds > 0 ? Math.min(INTERVAL_MS, idleSeconds * 1000 / 3) : INTERVAL_MS;
const EVENTS = ['pointerdown', 'keydown', 'wheel', 'touchstart'] as const;

export function startActivity(csrf: string, target: Window = window, every = INTERVAL_MS) {
  let last = Date.now();
  let sending = false;
  let stopped = false;
  target.addEventListener('platform-signed-out', () => { stopped = true; });
  const report = () => {
    if (stopped || sending || Date.now() - last < every) return;
    sending = true;
    const sent = Date.now();
    const token = (target.document.querySelector('meta[name="platform-activity"]') as HTMLMetaElement | null)?.content
      || pageCsrf() || csrf;
    post('/api/session/activity', token)
      .then(() => { last = sent; })
      .catch((err: ClientError) => {
        if (err?.signedOut) stopped = true;
        else last = Date.now() - every + Math.min(every, 30_000);
      })
      .finally(() => { sending = false; });
  };
  const watch = (view: Window) => {
    for (const name of EVENTS) view.addEventListener(name, report, {capture: true, passive: true});
  };
  watch(target);
  // The desktop viewer is a same-origin iframe; its input never bubbles here.
  const watched = new WeakSet<Window>();
  const attach = (frame: HTMLIFrameElement) => {
    try {
      const view = frame.contentWindow;
      if (view && !watched.has(view) && view.document) { watched.add(view); watch(view); }
    } catch { /* not same-origin: nothing to watch */ }
  };
  target.document.addEventListener('load', event => {
    if (event.target instanceof HTMLIFrameElement) attach(event.target);
  }, true);
  target.document.querySelectorAll('iframe').forEach(attach);
  return report;
}

const marker = typeof document === 'undefined' ? null
  : document.querySelector('meta[name="platform-activity"]') as HTMLMetaElement | null;
if (marker?.content) {
  // An empty or missing data-idle-seconds means inactivity sign-out is off: report at the default five minutes,
  // which still keeps the session's rolling expiry moving while the member works.
  const idleSeconds = marker.dataset.idleSeconds ? Number(marker.dataset.idleSeconds) : NaN;
  startActivity(marker.content, window, interval(idleSeconds));
}
