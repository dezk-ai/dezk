/* Lightweight buffer for window CustomEvents dispatched before a lazy settings tab attaches its listener. */
const pending = new Map<string, unknown>();
const ready = new Set<string>();

export function bufferDeferredEvent(name: string, detail?: unknown) {
  if (ready.has(name)) return;
  pending.set(name, detail);
}

export function markDeferredListenerReady(name: string) {
  ready.add(name);
}

export function clearDeferredListenerReady(name: string) {
  ready.delete(name);
}

export function consumeDeferredEvent<T = unknown>(name: string): {fired: true; detail: T} | {fired: false} {
  if (!pending.has(name)) return {fired: false};
  const detail = pending.get(name) as T;
  pending.delete(name);
  return {fired: true, detail};
}

export function clearDeferredEvents() {
  pending.clear();
  ready.clear();
}
