/* Lightweight buffer for window CustomEvents dispatched before a lazy settings tab mounts. */
const pending = new Map<string, unknown>();

export function bufferDeferredEvent(name: string, detail?: unknown) {
  pending.set(name, detail);
}

export function consumeDeferredEvent<T = unknown>(name: string): {fired: true; detail: T} | {fired: false} {
  if (!pending.has(name)) return {fired: false};
  const detail = pending.get(name) as T;
  pending.delete(name);
  return {fired: true, detail};
}

export function clearDeferredEvents() {
  pending.clear();
}
