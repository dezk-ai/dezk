import {useEffect, useState} from 'react';

/* A failed feature request does not prove the whole service is down.
 * Check the session-aware reachability endpoint before showing a page-wide warning. */
type Listener = (unavailable: boolean) => void;
const listeners = new Set<Listener>();
let unavailable = false, probing = false, timer: ReturnType<typeof setTimeout> | null = null;

function publish(next: boolean) {
  if (next === unavailable) return;
  unavailable = next;
  for (const listener of listeners) listener(next);
}

async function check() {
  if (probing) return;
  probing = true;
  let reachable = false;
  try {
    const response = await fetch('/api/service-health', {credentials: 'same-origin', cache: 'no-store',
      headers: {Accept: 'application/json'}, signal: AbortSignal.timeout(5000)});
    // An ended sign-in is reachable and follows the existing sign-in flow.
    reachable = response.status < 500 || response.redirected;
  } catch (_) { /* A network failure is confirmed by this separate request. */ }
  probing = false;
  publish(!reachable);
  if (!reachable && listeners.size && timer === null) {
    timer = setTimeout(() => {timer = null; void check();}, 5000);
  }
}

export function requestServiceProbe() {
  if (timer !== null) {clearTimeout(timer); timer = null;}
  void check();
}

export function subscribeServiceHealth(listener: Listener) {
  listeners.add(listener);
  listener(unavailable);
  const onOnline = () => {if (unavailable) requestServiceProbe();};
  window.addEventListener('online', onOnline);
  return () => {
    listeners.delete(listener);
    window.removeEventListener('online', onOnline);
    if (!listeners.size && timer !== null) {clearTimeout(timer); timer = null;}
  };
}

export function useServiceUnavailable() {
  const [offline, setOffline] = useState(unavailable);
  useEffect(() => subscribeServiceHealth(setOffline), []);
  return offline;
}
