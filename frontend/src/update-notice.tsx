import {useEffect, useState} from 'react';
import {poll} from './polling';
// docs/editions.md (amendment of 2026-11-26): an extension may add its own update notices (`update.check` entries).
import {Slot} from './slots';

/* The notice of a new web release: the page offers a reload when the host serves another chat bundle than it loaded.
 * Updating stays manual, and the page never reloads by itself. */

const BUNDLE = /chat-[\w-]+\.js/;
export const RELEASE_CHECK_MS = 10 * 60 * 1000;

/** The chat bundle this page loaded, from its own script tags. */
export function loadedBundle(sources: Iterable<string>): string {
  for (const source of sources) {
    const match = BUNDLE.exec(source);
    if (match) return match[0];
  }
  return '';
}

/** Whether the host now serves a different web release than this page loaded. */
export function releaseChanged(loaded: string, current: unknown): boolean {
  return !!loaded && typeof current === 'string' && BUNDLE.test(current) && current !== loaded;
}

async function fetchJson(url: string): Promise<Record<string, unknown> | null> {
  try {
    const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store',
      headers: {Accept: 'application/json'}, signal: AbortSignal.timeout(10000)});
    return response.ok ? await response.json() : null;
  } catch (_) { return null; }
}

export function UpdateNotices() {
  const [reload, setReload] = useState(false);

  useEffect(() => {
    const loaded = loadedBundle(Array.from(document.scripts, script => script.src));
    if (!loaded) return;
    const check = async () => {
      const body = await fetchJson('/api/bootstrap');
      if (releaseChanged(loaded, body?.bundle)) setReload(true);
    };
    return poll(check, {intervalMs: RELEASE_CHECK_MS, firstMs: RELEASE_CHECK_MS, wakeOnShow: false, wakeOnFocus: false}).stop;
  }, []);

  return <>
    <Slot name="update.check" props={{}}/>
    {reload && <div className="update-notice" id="web-update-notice" role="status">
      <span>A new version of this page is available.</span>
      <button type="button" className="secondary" onClick={() => window.location.reload()}>Reload</button>
      <button type="button" className="secondary" onClick={() => setReload(false)}>Later</button>
    </div>}
  </>;
}
