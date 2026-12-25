/* Lightweight transient toast notification store (strict leaf module). */
import {useSyncExternalStore} from 'react';

export type ToastTone = 'error' | 'warn' | 'info';

export type ToastItem = {
  id: number;
  text: string;
  tone: ToastTone;
  durationMs: number;
  dedupeKey?: string;
  announce: boolean;
};

export type ToastOptions = {
  tone?: ToastTone;
  durationMs?: number;
  dedupeKey?: string;
  announce?: boolean;
};

const MAX_TOASTS = 3;
let seq = 0;
let items: ToastItem[] = [];
const timers = new Map<number, ReturnType<typeof setTimeout>>();
const listeners = new Set<() => void>();

function emit() {
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function clearTimer(id: number) {
  const timer = timers.get(id);
  if (timer !== undefined) {
    clearTimeout(timer);
    timers.delete(id);
  }
}

export function getToasts(): readonly ToastItem[] {
  return items;
}

export function dismissToast(id: number): void {
  clearTimer(id);
  const next = items.filter(item => item.id !== id);
  if (next.length === items.length) return;
  items = next;
  emit();
}

export function clearToasts(): void {
  for (const id of Array.from(timers.keys())) clearTimer(id);
  if (!items.length) return;
  items = [];
  emit();
}

export function showToast(rawText: string, options: ToastOptions = {}): number {
  const text = rawText.trim();
  if (!text) return 0;
  const tone: ToastTone = options.tone ?? 'error';
  const durationMs = options.durationMs ?? (tone === 'error' ? 6000 : 4500);
  const dedupeKey = options.dedupeKey;
  const announce = options.announce !== false;
  const id = ++seq;
  const entry: ToastItem = {id, text, tone, durationMs, announce, ...(dedupeKey !== undefined ? {dedupeKey} : {})};

  const matchIndex = items.findIndex(existing =>
    dedupeKey !== undefined ? existing.dedupeKey === dedupeKey : existing.tone === tone && existing.text === text);

  if (matchIndex >= 0) {
    const previous = items[matchIndex];
    clearTimer(previous.id);
    items = [...items.slice(0, matchIndex), ...items.slice(matchIndex + 1), entry];
  } else {
    const next = [...items, entry];
    while (next.length > MAX_TOASTS) {
      const evicted = next.shift()!;
      clearTimer(evicted.id);
    }
    items = next;
  }

  if (durationMs > 0 && typeof setTimeout === 'function') {
    timers.set(id, setTimeout(() => dismissToast(id), durationMs));
  }
  emit();
  return id;
}

export function useToasts(): readonly ToastItem[] {
  return useSyncExternalStore(subscribe, getToasts, getToasts);
}
