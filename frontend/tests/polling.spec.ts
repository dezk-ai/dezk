import {test, expect, type Page} from '@playwright/test';
import {readFileSync} from 'node:fs';
import {build, transformWithOxc} from 'vite';
import {resolve} from 'node:path';
const transformed = await transformWithOxc(readFileSync(resolve(import.meta.dirname, '../src/polling.ts'), 'utf8'), 'polling.ts');
const source = transformed.code.replace(/^export /gm, '') + '\nwindow.pollVisible = pollVisible; window.poll = poll;';
/** A paused test clock, a settable document.hidden, and counts of live timers and listeners. */
async function instrument(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.setContent('<section class="panel">Panel</section>');
  await page.addScriptTag({content: source});
  await page.evaluate(() => {
    const w = window as any;
    w.reads = 0; w.hidden = false; w.pending = false; w.timers = new Set(); w.listeners = new Set();
    Object.defineProperty(document, 'hidden', {get: () => w.hidden, configurable: true});
    const set = window.setTimeout.bind(window), clear = window.clearTimeout.bind(window);
    window.setTimeout = ((callback: () => void, delay: number) => {
      const id = set(() => {w.timers.delete(id); callback();}, delay); w.timers.add(id); return id;
    }) as typeof window.setTimeout;
    window.clearTimeout = ((id: number) => {w.timers.delete(id); clear(id);}) as typeof window.clearTimeout;
    for (const target of [window, document]) {
      const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
      target.addEventListener = ((name: string, listener: any) => {w.listeners.add(listener); add(name, listener);}) as any;
      target.removeEventListener = ((name: string, listener: any) => {w.listeners.delete(listener); remove(name, listener);}) as any;
    }
  });
}
async function setup(page: Page) {
  await instrument(page);
  await page.evaluate(() => {
    const w = window as any;
    w.start = () => w.stop = w.pollVisible(async () => {
      ++w.reads;
      if (w.pending) await new Promise<void>((resolve, reject) => {w.resolve = resolve; w.reject = reject;});
    }, {selector: '.panel', intervalMs: 15000});
    w.start();
  });
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toBe(1);
}
async function burst(page: Page) {
  await page.evaluate(() => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    window.dispatchEvent(new Event('platform:drawer-opened'));
  });
  await page.clock.runFor(60);
}
test('event bursts coalesce, hidden tabs stop timers, and return refreshes', async ({page}) => {
  await setup(page); await burst(page);
  expect(await page.evaluate(() => (window as any).reads)).toBe(2);
  await page.evaluate(() => { (window as any).hidden = true; document.dispatchEvent(new Event('visibilitychange')); });
  expect(await page.evaluate(() => (window as any).timers.size)).toBe(0);
  await page.clock.runFor(45000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(2);
  await page.evaluate(() => { (window as any).hidden = false; }); await burst(page);
  expect(await page.evaluate(() => (window as any).reads)).toBe(3);
  await page.evaluate(() => (window as any).stop());
  expect(await page.evaluate(() => ({timers: (window as any).timers.size, listeners: (window as any).listeners.size})))
    .toEqual({timers: 0, listeners: 0});
  await burst(page);
  expect(await page.evaluate(() => (window as any).reads)).toBe(3);
});
test('slow and failed reads do not overlap and keep their retry', async ({page}) => {
  await setup(page); await page.evaluate(() => { (window as any).pending = true; });
  await burst(page); await burst(page); await page.clock.runFor(45000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(2);
  await page.evaluate(() => {const w = window as any; w.pending = false; w.reject(new Error('offline'));});
  await page.clock.runFor(15000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(3);
});
test('closed panels stop periodic reads and drawer opens repeat discovery', async ({page}) => {
  await setup(page);
  await page.evaluate(() => { (document.querySelector('.panel') as HTMLElement).hidden = true; window.dispatchEvent(new Event('focus')); });
  await page.clock.runFor(60);
  expect(await page.evaluate(() => (window as any).timers.size)).toBe(0);
  await page.clock.runFor(45000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(1);
  await page.evaluate(() => { (document.querySelector('.panel') as HTMLElement).hidden = false; }); await burst(page);
  expect(await page.evaluate(() => (window as any).reads)).toBe(2);
});
test('disposing a pending read cannot schedule work in a new context', async ({page}) => {
  await setup(page); await page.evaluate(() => { (window as any).pending = true; }); await burst(page);
  await page.evaluate(() => { const w = window as any; w.stop(); w.pending = false; w.start(); });
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toBe(3);
  await page.evaluate(() => (window as any).resolve());
  expect(await page.evaluate(() => (window as any).timers.size)).toBe(1);
  await page.clock.runFor(15000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(4);
});

test('a discovery read can render its panel after the read completes', async ({page}) => {
  await page.clock.install(); await page.setContent('<main></main>');
  await page.addScriptTag({content: source});
  await page.evaluate(() => {
    const w=window as any; w.reads=0;
    w.stop=w.pollVisible(async()=>{
      if(++w.reads===1)setTimeout(()=>{document.querySelector('main')!.innerHTML='<section class="panel">Loaded</section>';},0);
    },{selector:'.panel',intervalMs:15000});
  });
  await page.clock.runFor(15010);
  expect(await page.evaluate(()=>(window as any).reads)).toBe(2);
});

test('drawer discovery can reveal a newly configured panel and keep polling', async ({page}) => {
  await page.clock.install(); await page.setContent('<main></main>');
  await page.addScriptTag({content: source});
  await page.evaluate(() => {
    const w=window as any;w.reads=0;
    w.stop=w.pollVisible(async()=>{
      if(++w.reads===2)setTimeout(()=>{document.querySelector('main')!.innerHTML='<section class="panel">Configured</section>';},0);
    },{selector:'.panel',intervalMs:15000});
  });
  await page.clock.runFor(15010);
  expect(await page.evaluate(()=>(window as any).reads)).toBe(1);
  await burst(page); await page.clock.runFor(15010);
  expect(await page.evaluate(()=>(window as any).reads)).toBe(3);
});

for (const event of ['platform:drawer-opened', 'focus', 'visibilitychange']) {
  test(`a ${event} wake during a read refreshes within 50ms after completion`, async ({page}) => {
    await setup(page);
    await page.evaluate(() => { (window as any).pending = true; });
    await page.clock.runFor(15000);
    expect(await page.evaluate(() => (window as any).reads)).toBe(2);
    await page.evaluate(event => {
      (event === 'visibilitychange' ? document : window).dispatchEvent(new Event(event));
    }, event);
    await page.clock.runFor(5000);
    expect(await page.evaluate(() => (window as any).reads)).toBe(2);
    await page.evaluate(() => {const w = window as any; w.pending = false; w.resolve();});
    await page.clock.runFor(49);
    expect(await page.evaluate(() => (window as any).reads)).toBe(2);
    await page.clock.runFor(1);
    expect(await page.evaluate(() => (window as any).reads)).toBe(3);
    await page.clock.runFor(14999);
    expect(await page.evaluate(() => (window as any).reads)).toBe(3);
  });
}

for (const box of ['bordered', 'empty']) test(`known ${box} elements resume with a zero content box${box === 'empty' ? ' on focus' : ' after display:none'}`, async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.setContent(`<section hidden style="width:0;height:0;${box === 'bordered' ? 'padding:10px;border:1px solid' : ''}"></section>`);
  await page.addScriptTag({content: source});
  await page.evaluate(() => {
    const w = window as any; w.reads = 0; w.observed = 0;
    const Native = window.ResizeObserver;
    window.ResizeObserver = class extends Native {constructor(callback: ResizeObserverCallback) {super((entries, observer) => {w.observed++; callback(entries, observer);});}};
    w.stop = w.pollVisible(async () => {w.reads++;}, {selector: document.querySelector('section'), discover: false, intervalMs: 15000});
  });
  await expect.poll(() => page.evaluate(() => (window as any).observed)).toBeGreaterThan(0);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await page.locator('section').evaluate(element => (element as HTMLElement).hidden = false);
  if (box === 'empty') await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await expect.poll(async () => {await page.clock.runFor(60); return page.evaluate(() => (window as any).reads);}).toBe(1);
  await page.evaluate(() => (window as any).stop());
});

test('known hidden panels without ResizeObserver retain a bounded eligibility check', async ({page}) => {
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.setContent('<section hidden>Panel</section>');
  await page.addScriptTag({content: source});
  await page.evaluate(() => {
    const w = window as any; w.ResizeObserver = undefined; w.reads = 0;
    w.stop = w.pollVisible(async () => {w.reads++;}, {selector: document.querySelector('section'), discover: false, intervalMs: 15000});
  });
  await page.clock.runFor(30000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await page.locator('section').evaluate(element => (element as HTMLElement).hidden = false);
  await page.clock.runFor(14999);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await page.clock.runFor(1);
  expect(await page.evaluate(() => (window as any).reads)).toBe(1);
  await page.evaluate(() => (window as any).stop());
});

/* The shared poll primitive: interval, hidden pause or slow-down, wake, backoff, and stop. */
async function startPoll(page: Page, options: Record<string, unknown>, fn: string = '', hidden = false) {
  await instrument(page);
  await page.evaluate(({options, fn, hidden}) => {
    const w = window as any;
    w.hidden = hidden;
    w.at = []; w.fail = 0; w.signal = null;
    const extra = fn ? (0, eval)(fn) : {};
    w.poller = w.poll(async (signal: AbortSignal) => {
      w.at.push(Date.now() - Date.parse('2030-01-01T00:00:01Z')); w.signal = signal;
      if (w.pending) await new Promise<void>((resolve, reject) => {w.resolve = resolve; w.reject = reject;});
      if (w.fail > 0) {w.fail--; throw new Error('unavailable');}
    }, {...options, ...extra});
  }, {options, fn, hidden});
  await expect.poll(() => reads(page)).toBe((options as any).firstMs === undefined && !hidden ? 1 : 0);
}
const reads = (page: Page) => page.evaluate(() => (window as any).at.length as number);
const times = (page: Page) => page.evaluate(() => (window as any).at as number[]);
const live = (page: Page) => page.evaluate(() => ({timers: (window as any).timers.size, listeners: (window as any).listeners.size}));
async function hide(page: Page, hidden: boolean) {
  await page.evaluate(hidden => { (window as any).hidden = hidden; document.dispatchEvent(new Event('visibilitychange')); }, hidden);
}

test('poll reads after each completed interval and stops with no timer or listener', async ({page}) => {
  await startPoll(page, {intervalMs: 15000});
  await page.clock.runFor(14999);
  expect(await reads(page)).toBe(1);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([0, 15000]);
  await page.evaluate(() => (window as any).poller.stop());
  expect(await live(page)).toEqual({timers: 0, listeners: 0});
  expect(await page.evaluate(() => (window as any).signal.aborted)).toBe(true);
  await page.clock.runFor(60000);
  await page.evaluate(() => { window.dispatchEvent(new Event('focus')); (window as any).poller.wake(); });
  await page.clock.runFor(100);
  expect(await reads(page)).toBe(2);
});

test('a hidden tab pauses a poll with no timer, and showing it reads once for a burst', async ({page}) => {
  await startPoll(page, {intervalMs: 15000});
  await hide(page, true);
  expect(await live(page)).toEqual({timers: 0, listeners: 2});
  await page.clock.runFor(60000);
  expect(await reads(page)).toBe(1);
  await hide(page, false);
  await page.evaluate(() => { window.dispatchEvent(new Event('focus')); (window as any).poller.wake(); });
  await page.clock.runFor(49);
  expect(await reads(page)).toBe(1);
  await page.clock.runFor(1);
  expect(await reads(page)).toBe(2);
  await page.clock.runFor(14999);
  expect(await reads(page)).toBe(2);
  await page.clock.runFor(1);
  expect(await reads(page)).toBe(3);
});

test('a hidden delay slows the poll down instead of pausing it, and hiding reads nothing extra', async ({page}) => {
  await startPoll(page, {intervalMs: 2000, hiddenMs: 30000, wakeOnShow: false, wakeOnFocus: false});
  expect(await live(page)).toEqual({timers: 1, listeners: 0});
  await page.clock.runFor(2000);
  expect(await times(page)).toEqual([0, 2000]);
  await hide(page, true);
  // The read already scheduled keeps its visible delay; later reads use the hidden delay.
  await page.clock.runFor(2000 + 30000);
  expect(await times(page)).toEqual([0, 2000, 4000, 34000]);
  await hide(page, false);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  await page.clock.runFor(29999);
  expect(await reads(page)).toBe(4);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([0, 2000, 4000, 34000, 64000]);
  await page.clock.runFor(2000);
  expect(await reads(page)).toBe(6);
  await page.evaluate(() => (window as any).poller.stop());
  expect(await live(page)).toEqual({timers: 0, listeners: 0});
});

test('failed reads back off through the retry delays, and a success returns to the interval', async ({page}) => {
  await startPoll(page, {intervalMs: 15000, retryMs: [1000, 2000, 4000]});
  await page.evaluate(() => { (window as any).fail = 4; });
  await page.clock.runFor(15000);
  for (const step of [1000, 2000, 4000, 4000, 15000]) await page.clock.runFor(step);
  expect(await times(page)).toEqual([0, 15000, 16000, 18000, 22000, 26000, 41000]);
});

test('without retry delays a failed read retries after the interval', async ({page}) => {
  await startPoll(page, {intervalMs: 15000});
  await page.evaluate(() => { (window as any).fail = 1; });
  await page.clock.runFor(30000);
  expect(await times(page)).toEqual([0, 15000, 30000]);
});

test('a wake during a slow read queues one read after it, and reads never overlap', async ({page}) => {
  await startPoll(page, {intervalMs: 15000});
  await page.evaluate(() => { (window as any).pending = true; });
  await page.clock.runFor(15000);
  for (let i = 0; i < 3; i++) await page.evaluate(() => (window as any).poller.wake());
  await page.clock.runFor(30000);
  expect(await reads(page)).toBe(2);
  await page.evaluate(() => { const w = window as any; w.pending = false; w.resolve(); });
  await page.clock.runFor(50);
  expect(await times(page)).toEqual([0, 15000, 45050]);
});

test('a first delay waits before the first read, and a show without wake resumes the timer at its due time', async ({page}) => {
  await startPoll(page, {intervalMs: 30000, firstMs: 30000, wakeOnShow: false, wakeOnFocus: false});
  expect(await live(page)).toEqual({timers: 1, listeners: 1});
  await page.clock.runFor(30000);
  expect(await times(page)).toEqual([30000]);
  await hide(page, true);
  expect(await live(page)).toEqual({timers: 0, listeners: 1});
  await page.clock.runFor(20000);
  await hide(page, false);
  await page.evaluate(() => window.dispatchEvent(new Event('focus')));
  // The read stays due 30 s after the last one, not 30 s after the show.
  await page.clock.runFor(9999);
  expect(await reads(page)).toBe(1);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([30000, 60000]);
  // A show after the due time reads at once.
  await hide(page, true);
  await page.clock.runFor(60000);
  await hide(page, false);
  await page.clock.runFor(0);
  expect(await times(page)).toEqual([30000, 60000, 120000]);
});

test('an interval function sets each next delay from what the last read found', async ({page}) => {
  await startPoll(page, {}, '({intervalMs: () => window.at.length < 3 ? 1000 : 5000})');
  await page.clock.runFor(1000 + 1000 + 5000);
  expect(await times(page)).toEqual([0, 1000, 2000, 7000]);

  // The computer icon: with the change stream on, its timer is only a safety net of two minutes.
  const src = resolve(import.meta.dirname, '../src');
  const built = await build({configFile: false, logLevel: 'silent', define: {'process.env.NODE_ENV': '"production"'},
    plugins: [{name: 'entry', resolveId: id => id.endsWith('computer-entry') ? '\0computer-entry' : null, load: id => id === '\0computer-entry'
      ? `export {watchComputer, computerState} from '${src}/computer-state'; export {noteFeed, notePush} from '${src}/feed';` : null}],
    build: {write: false, lib: {entry: 'computer-entry', name: 'Computer', formats: ['iife']}}});
  const chunk = (Array.isArray(built) ? built[0] : built as {output: {type: string; code?: string}[]}).output.find(item => item.type === 'chunk') as {code: string};
  let answer: string | null = 'asleep', reads = 0, held: Promise<void> | null = null;
  await page.route('https://computer.test/**', async route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/workspace/files/status') { reads++; const value = answer; await held; return value ? route.fulfill({json: {state: value}}) : route.fulfill({status: 503, json: {}}); }
    return path === '/' ? route.fulfill({contentType: 'text/html', body: '<button id="computer-chip">Computer</button>'}) : route.fulfill({json: {csrf: 'files'}});
  });
  await page.goto('https://computer.test/');
  await page.addScriptTag({content: chunk.code});
  const state = () => page.evaluate(() => (window as any).Computer.computerState().status?.state);
  const desktop = (phase: string) => page.evaluate(value => {
    window.dispatchEvent(new CustomEvent('platform-desktop-state', {detail: {phase: value}}));
  }, phase);
  await page.evaluate(() => {
    const w = window as any;
    w.Computer.noteFeed(); w.Computer.notePush('push'); setInterval(w.Computer.noteFeed, 5000); w.Computer.watchComputer(() => {});
  });
  await expect.poll(state).toBe('asleep');
  // A desktop that connects started the computer: the icon reads at once, and once for each phase.
  await desktop('starting'); await desktop('starting');
  answer = 'awake';
  await page.clock.runFor(30000);
  expect([await state(), reads]).toEqual(['asleep', 1]);
  await desktop('ready'); await desktop('ready');
  await expect.poll(state).toBe('awake');
  expect(reads).toBe(2);
  // A failed read is tried again after the usual 15 seconds, not after the safety net.
  answer = null;
  await desktop('ended');
  await expect.poll(state).toBe('unavailable');
  answer = 'asleep';
  await page.clock.runFor(15000);
  await expect.poll(state).toBe('asleep');
  // A desktop that connects during a read is read again after it, because that read can hold the state from before.
  let release = () => {};
  held = new Promise<void>(done => {release = done;});
  await desktop('off');
  await expect.poll(() => reads).toBe(5);
  answer = 'awake';
  await desktop('ready');
  release();
  await expect.poll(state).toBe('awake');
  expect(reads).toBe(6);
});

test('a poll that does not wake on show keeps its due time across frequent tab switches', async ({page}) => {
  await startPoll(page, {intervalMs: 30000, wakeOnShow: false, wakeOnFocus: false});
  for (let i = 0; i < 3; i++) {
    await page.clock.runFor(20000);
    await hide(page, true);
    expect(await live(page)).toEqual({timers: 0, listeners: 1});
    await page.clock.runFor(5000);
    await hide(page, false);
  }
  expect(await times(page)).toEqual([0, 30000, 60000]);
});

for (const firstMs of [undefined, 1500]) test(`a poll mounted in a hidden tab makes its first read ${firstMs ? 'after its first delay' : 'at once'} when shown`, async ({page}) => {
  await startPoll(page, {intervalMs: 60000, firstMs, wakeOnShow: false}, '', true);
  expect(await live(page)).toEqual({timers: 0, listeners: 2});
  await page.clock.runFor(120000);
  expect(await reads(page)).toBe(0);
  await hide(page, false);
  const delay = firstMs ?? 0;
  if (delay) {
    await page.clock.runFor(delay - 1);
    expect(await reads(page)).toBe(0);
    await page.clock.runFor(1);
  } else await page.clock.runFor(0);
  expect(await times(page)).toEqual([120000 + delay]);
});

test('a show waits at most the current interval, which can shorten while the tab is hidden', async ({page}) => {
  await startPoll(page, {wakeOnShow: false, wakeOnFocus: false}, '({intervalMs: () => window.fast ? 3000 : 30000})');
  await page.clock.runFor(5000);
  await hide(page, true);
  await page.evaluate(() => { (window as any).fast = true; });
  await page.clock.runFor(1000);
  await hide(page, false);
  await page.clock.runFor(2999);
  expect(await reads(page)).toBe(1);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([0, 9000]);
});

test('a read that completes in a hidden tab is next due one interval after it completes', async ({page}) => {
  await startPoll(page, {intervalMs: 30000, wakeOnShow: false, wakeOnFocus: false});
  await page.evaluate(() => { (window as any).pending = true; });
  await page.clock.runFor(30000);
  await hide(page, true);
  await page.evaluate(() => { const w = window as any; w.pending = false; w.resolve(); });
  await page.clock.runFor(5000);
  expect(await live(page)).toEqual({timers: 0, listeners: 1});
  await hide(page, false);
  await page.clock.runFor(24999);
  expect(await reads(page)).toBe(2);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([0, 30000, 60000]);
});

test('a show does not cut a retry back-off short to the interval', async ({page}) => {
  await startPoll(page, {intervalMs: 1000, retryMs: [10000], wakeOnShow: false, wakeOnFocus: false});
  await page.evaluate(() => { (window as any).fail = 1; });
  await page.clock.runFor(1000);
  await hide(page, true);
  await page.clock.runFor(2000);
  await hide(page, false);
  await page.clock.runFor(7999);
  expect(await reads(page)).toBe(2);
  await page.clock.runFor(1);
  expect(await times(page)).toEqual([0, 1000, 11000]);
});

test('pollVisible honors firstMs before running its initial read', async ({page}) => {
  await instrument(page);
  await page.evaluate(() => {
    const w = window as any;
    w.stop = w.pollVisible(async () => { ++w.reads; }, {selector: '.panel', intervalMs: 15000, firstMs: 5000});
  });
  await page.clock.runFor(4999);
  expect(await page.evaluate(() => (window as any).reads)).toBe(0);
  await page.clock.runFor(1);
  expect(await page.evaluate(() => (window as any).reads)).toBe(1);
  await page.clock.runFor(15000);
  expect(await page.evaluate(() => (window as any).reads)).toBe(2);
  await page.evaluate(() => (window as any).stop());
});
