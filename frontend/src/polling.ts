/* The one polling primitive of the page.
 * A poll reads at once, then again after each read completes, so two automatic reads never overlap.
 * A hidden tab pauses the poll and keeps no timer, unless the caller sets a hidden delay.
 * Showing or focusing the tab wakes the poll, and a burst of wakes shares one read 50 ms later.
 * A failed read retries after the caller's retry delays, which can back off.
 * Each caller keeps its own interval, endpoint errors, and response guards.
 * Time comes only from the window timers, so a browser test clock controls every poll.
 * This is an application lifecycle helper. It is not an authorization boundary. */

/** The delay that lets a burst of wake events share one read. */
export const WAKE_MS = 50;

export type PollOptions = {
  /** The delay after a read that succeeded. */
  intervalMs: number | (() => number);
  /** The delay while the tab is hidden. Without it, a hidden tab pauses the poll. */
  hiddenMs?: number | (() => number);
  /** The delays after one, two, and more failed reads in a row; the last one repeats. Without it, the interval. */
  retryMs?: readonly number[];
  /** The delay before the first read. Without it, the first read starts at once. */
  firstMs?: number;
  /** Showing the tab reads again. Default true; false only resumes a paused timer. */
  wakeOnShow?: boolean;
  /** Focusing the window reads again. Default true. */
  wakeOnFocus?: boolean;
  /** A read may start only while this is true; pollVisible uses it for panels on screen. */
  ready?: () => boolean;
  /** Without a ready read, keep a timer to look again. `afterRead` is true when a read just completed. */
  recheck?: (afterRead: boolean) => boolean;
  /** Called at the start of each wake, before the poll checks `ready`. */
  onWake?: () => void;
};
export type Poll = {
  /** Read again soon. A wake during a read queues one read after it. */
  wake(): void;
  /** Stop for good: no timer, no listener, and the signal of the read aborts. */
  stop(): void;
};

const delayOf = (delay: number | (() => number)) => typeof delay === 'function' ? delay() : delay;

/** Poll `load` until stop. Its signal aborts when the poll stops, so a late reply can be dropped. */
export function poll(load: (signal: AbortSignal) => Promise<unknown>, options: PollOptions): Poll {
  const {intervalMs, hiddenMs, retryMs, firstMs, wakeOnShow = true, wakeOnFocus = true} = options;
  const background = hiddenMs !== undefined;
  const ready = () => (background || !document.hidden) && (options.ready?.() ?? true);
  const recheck = (afterRead: boolean) => options.recheck?.(afterRead) ?? false;
  const stopped = new AbortController();
  let running = false, wakeRequested = false, failures = 0;
  // When the next read is due, in performance.now() time. A hidden tab clears the timer and keeps
  // this time; a read that completes in a hidden tab sets it from its next delay.
  let due: number | undefined;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const clear = () => { clearTimeout(timer); timer = undefined; };
  const schedule = (delay: number) => {
    if (stopped.signal.aborted || !background && document.hidden) return;
    due = performance.now() + delay;
    timer = setTimeout(run, delay);
  };
  const next = () => {
    if (wakeRequested) return WAKE_MS;
    if (failures && retryMs?.length) return retryMs[Math.min(failures, retryMs.length) - 1];
    return document.hidden ? delayOf(hiddenMs ?? intervalMs) : delayOf(intervalMs);
  };
  const run = () => {
    clear();
    if (stopped.signal.aborted || running) return;
    if (!ready()) {if (recheck(false)) schedule(delayOf(intervalMs)); return;}
    running = true; wakeRequested = false;
    // The endpoint callback owns error presentation. A rejected read still retries.
    void Promise.resolve().then(() => load(stopped.signal)).then(() => { failures = 0; }, () => { failures++; }).finally(() => {
      running = false;
      // A caller may commit what the read found after this Promise completes.
      const delay = next();
      if (ready() || recheck(true)) schedule(delay);
      if (timer === undefined && !stopped.signal.aborted) due = performance.now() + delay;
    });
  };
  const wake = () => {
    clear();
    if (document.hidden && !background) wakeRequested = false;
    options.onWake?.();
    if (stopped.signal.aborted) return;
    if (!ready()) {if (!running && recheck(false)) schedule(delayOf(intervalMs)); return;}
    wakeRequested = true;
    if (!running) schedule(WAKE_MS);
  };
  // A paused poll stops its timer when the tab is hidden. When the tab is shown it resumes at the
  // time its read was due, so frequent tab switches cannot postpone it. The wait is at most the
  // current delay: the interval, which may have become shorter while the tab was hidden, or the
  // retry delay after a failed read, so a show cannot cut a back-off short. A poll that has had
  // no timer yet, such as one mounted in a hidden tab, waits only its first delay.
  const visibility = () => {
    if (document.hidden) { if (!background) wake(); return; }
    if (wakeOnShow) wake();
    else if (!running && timer === undefined) schedule(due === undefined ? firstMs ?? 0 : Math.min(Math.max(0, due - performance.now()), next()));
  };
  // A background poll that does not wake on show has nothing to do on a visibility change.
  const watchVisibility = wakeOnShow || !background;
  if (watchVisibility) document.addEventListener('visibilitychange', visibility);
  if (wakeOnFocus) window.addEventListener('focus', wake);
  if (firstMs === undefined) run(); else schedule(firstMs);
  return {
    wake,
    stop() {
      stopped.abort(); clear();
      if (watchVisibility) document.removeEventListener('visibilitychange', visibility);
      if (wakeOnFocus) window.removeEventListener('focus', wake);
    },
  };
}

/* Panels that are often closed ask only while the tab is shown and the panel is on screen,
 * and once more when a drawer opens (GUI sweep: closed panels polled every 15 s). */
export function onScreen(selector: string | Element) {
  if (document.hidden) return false;
  const elements = typeof selector === 'string' ? [...document.querySelectorAll(selector)] : [selector];
  return elements.some(element => element.getClientRects().length > 0);
}

export function onDrawerOpened(listener: () => void) {
  window.addEventListener('platform:drawer-opened', listener);
  return () => window.removeEventListener('platform:drawer-opened', listener);
}

/** Schedule passive panel reads with `poll`. Callers retain errors, identity, and response guards.
 * Initial and drawer discovery reads may render an unconfigured panel.
 * Periodic reads require the panel on screen.
 * Known elements use discover:false and observe layout visibility when available.
 * A null selector checks only document visibility, without an element layout read.
 */
export function pollVisible(load: () => Promise<void>, {selector, intervalMs, firstMs, discover = true, wakeOn}: {selector: string | Element | null;
  intervalMs: number | (() => number); firstMs?: number; discover?: boolean; wakeOn?: (wake: () => void) => () => void}) {
  let discovered = false, discoveryRequested = false, lastDiscovery = false;
  let observer: ResizeObserver | undefined, observedVisible = false, poller: Poll | undefined;
  const mayRecheck = () => !discover && (!observer || observedVisible);
  // The observer exists before the first read, so a known hidden element keeps no timer.
  if (!discover && selector !== null && typeof selector !== 'string' && typeof ResizeObserver !== 'undefined') {
    observedVisible = selector.getClientRects().length > 0;
    observer = new ResizeObserver(() => {
      const visible = selector.getClientRects().length > 0;
      if (visible === observedVisible) return;
      observedVisible = visible; poller?.wake();
    });
    observer.observe(selector, {box: 'border-box'});
  }
  // Recheck configuration on drawer opens even when no connection is configured.
  const off = onDrawerOpened(() => { if (discover) discoveryRequested = true; poller?.wake(); });
  poller = poll(() => {
    lastDiscovery = discover && (!discovered || discoveryRequested);
    discovered = true; discoveryRequested = false;
    return load();
  }, {
    intervalMs,
    ...(firstMs !== undefined ? {firstMs} : {}),
    ready: () => discover && (discoveryRequested || !discovered) || selector === null || onScreen(selector),
    // React may commit the discovered panel after its read completes.
    recheck: afterRead => afterRead && lastDiscovery || mayRecheck(),
    onWake: () => { if (document.hidden) discoveryRequested = false; },
  });
  // A change notice (ADR 0225) reads again, as a show of the tab does.
  const offWake = wakeOn?.(() => poller?.wake());
  return () => { poller?.stop(); off(); offWake?.(); observer?.disconnect(); };
}
