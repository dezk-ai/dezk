/* ADR 0188 amendment (owner, 2026-10-21): whether Files asks before Move to Trash.
 * A member preference saved on the server, so it follows the member across devices.
 * It changes only what the page asks. It grants and removes no authority. */
import {useSyncExternalStore} from 'react';

type FilesPreferences = {ask: boolean; url: string; csrf: string; failed: boolean};
let prefs: FilesPreferences = {ask: true, url: '', csrf: '', failed: false};
const listeners = new Set<() => void>();
const emit = (next: Partial<FilesPreferences>) => {prefs = {...prefs, ...next}; listeners.forEach(listener => listener());};

/* A reply without the field (an older server) asks, as the default does. */
export function initFilesPreferences(ask: unknown, url: unknown, csrf: string) {
  emit({ask: ask !== false, url: typeof url === 'string' && url.startsWith('/') ? url : '', csrf, failed: false});
}
export const askBeforeTrash = () => prefs.ask;
export function useFilesPreferences() {
  return useSyncExternalStore(listener => {listeners.add(listener); return () => {listeners.delete(listener);};}, () => prefs, () => prefs);
}
/* The page shows the new choice at once and goes back to the saved one if the server does not confirm it. */
export async function saveAskBeforeTrash(ask: boolean) {
  const before = prefs.ask;
  if (!prefs.url) {emit({failed: true}); return false;}
  emit({ask, failed: false});
  try {
    const response = await fetch(prefs.url, {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': prefs.csrf}, body: JSON.stringify({confirm_trash: ask})});
    const value = response.ok && !response.redirected ? await response.json() : null;
    if (value?.confirm_trash !== ask) throw new Error('not saved');
    return true;
  } catch (_) {
    emit({ask: before, failed: true});
    return false;
  }
}
