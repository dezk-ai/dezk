/* One shared clock for every time display on the page (ADR 0178: ticking timers).
 * It runs one timer, and only while a display subscribes. Ticks land just after each
 * whole second, so a clock with seconds shows the right second. The timer stops while
 * the tab is hidden, and the displays catch up when the tab is shown again.
 * A display selects the value it shows from the time, so it renders only when that
 * value changes: an age in minutes renders once a minute, not every second. */
import {useEffect, useState, useSyncExternalStore} from 'react';

const listeners = new Set<() => void>();
let now = Date.now(), timer = 0, fresh = false;

function emit() {
  now = Date.now();
  for (const listener of [...listeners]) listener();
}

function schedule() {
  window.clearTimeout(timer);
  timer = 0;
  if (!listeners.size || document.hidden) return;
  timer = window.setTimeout(() => { timer = 0; emit(); schedule(); }, 1000 - Date.now() % 1000 + 20);
}

function visibility() {
  if (!document.hidden) emit();
  schedule();
}

function subscribe(listener: () => void) {
  if (!listeners.size) {
    document.addEventListener('visibilitychange', visibility);
  }
  // A newly live or newly visible display must not start from another display's old tick.
  now = Date.now();
  listeners.add(listener);
  if (!timer) schedule();
  return () => {
    listeners.delete(listener);
    if (listeners.size) return;
    document.removeEventListener('visibilitychange', visibility);
    window.clearTimeout(timer);
    timer = 0;
  };
}

/* The clock's time in milliseconds. With no subscriber it reads the time once per task,
 * so every read in one render sees the same moment. */
export function clockNow() {
  if (!listeners.size && !fresh) {
    now = Date.now();
    fresh = true;
    queueMicrotask(() => { fresh = false; });
  }
  return now;
}

const idle = () => () => {};

/* The value a display shows at the clock's time. `select` must return a string, number or
 * boolean, so an unchanged value does not render. With `ticking` false the display reads
 * the time when it renders for another reason, and subscribes to nothing. */
export function useClock<T extends string | number | boolean>(select: (now: number) => T, ticking = true): T {
  return useSyncExternalStore(ticking ? subscribe : idle, () => select(clockNow()), () => select(clockNow()));
}

/* True while the element is laid out and in the viewport, so a panel that is closed,
 * collapsed or scrolled away does not tick. Without IntersectionObserver it is always true. */
export function useOnScreen<E extends Element>(): [(element: E | null) => void, boolean] {
  const [element, setElement] = useState<E | null>(null);
  const [shown, setShown] = useState(false);
  useEffect(() => {
    if (!element) { setShown(false); return; }
    if (typeof IntersectionObserver !== 'function') { setShown(true); return; }
    const observer = new IntersectionObserver(entries => {
      const entry = entries[entries.length - 1];
      if (entry) setShown(entry.isIntersecting);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [element]);
  return [setElement, shown];
}
