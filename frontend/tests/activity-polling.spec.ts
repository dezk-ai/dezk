import {test, expect, type Page} from '@playwright/test';
import {build} from 'vite';
import {resolve} from 'node:path';

import {extensionModules} from '../vite.extensions';

// Isolated browser fixture of the production component; no service or guest qualification.
let fixtureScript = '';
let paneScript = '';
test.beforeAll(async () => {
  const built = await build({configFile: false, logLevel: 'silent',
    define: {'process.env.NODE_ENV': JSON.stringify('production')},
    build: {write: false, lib: {entry: resolve(import.meta.dirname, '../src/activity-view.tsx'), name: 'ActivityPollingFixture', formats: ['iife']}}});
  const output = Array.isArray(built) ? built[0] : built;
  if (!('output' in output)) throw new Error('Activity fixture build returned no output.');
  const script = output.output.find(item => item.type === 'chunk');
  if (!script || script.type !== 'chunk') throw new Error('Activity fixture has no script.');
  fixtureScript = script.code;
  // docs/editions.md: the pane fixture reaches turn.tsx, which imports the extension entry of its bundle.
  const paneBuilt = await build({configFile: false, logLevel: 'silent', plugins: [extensionModules()],
    define: {'process.env.NODE_ENV': JSON.stringify('production'),
      __MERMAID_ENTRY__: JSON.stringify('unused-fixture'), __OFFICE_WORKER__: JSON.stringify('unused-fixture'),
      __CODE_WORKER__: JSON.stringify('unused-fixture')},
    build: {write: false, lib: {entry: resolve(import.meta.dirname, 'harness/activity-pane-polling.tsx'), name: 'PanePollingFixture', formats: ['iife']}}});
  const paneOutput = Array.isArray(paneBuilt) ? paneBuilt[0] : paneBuilt;
  if (!('output' in paneOutput)) throw new Error('No fixture output.');
  const paneChunk = paneOutput.output.find(item => item.type === 'chunk');
  if (!paneChunk || paneChunk.type !== 'chunk') throw new Error('No fixture script.');
  paneScript = paneChunk.code;
});

async function setup(page: Page, initiallyOffscreen = false) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  await page.route('https://activity.test/company/activity-view/people', route => route.fulfill({json: {
    schema: 1, at: 1893499200, presence: false, rules: {}, update_seconds: 300, people: [{subject: 'member', name: 'Fixture person'}]}}));
  await page.route('https://activity.test/', route => route.fulfill({contentType: 'text/html', body: `<main id="view"${initiallyOffscreen ? ' style="display:none"' : ''}></main>`}));
  await page.goto('https://activity.test/');
  await page.addScriptTag({content: fixtureScript});
  await page.evaluate(() => {
    const w = window as any;
    w.hiddenForActivity = false; w.historyReads = []; w.peopleReads = 0; w.streams = 0; w.streamStops = 0;
    w.hold = false; w.ignoreAbort = false; w.releases = []; w.historyAborts = 0; w.signals = []; w.fail = false;
    w.pollTimers = new Set(); w.pollCallbacks = 0; w.listeners = 0; w.resizeEvents = 0; w.resizeObservers = 0;
    const NativeResizeObserver = window.ResizeObserver;
    w.ResizeObserver = class extends NativeResizeObserver {
      active = true;
      constructor(callback: ResizeObserverCallback) {
        super((entries, observer) => {w.resizeEvents++; callback(entries, observer);});
        w.resizeObservers++;
      }
      disconnect() {if (this.active) {this.active = false; w.resizeObservers--;} super.disconnect();}
    };
    Object.defineProperty(document, 'hidden', {get: () => w.hiddenForActivity, configurable: true});
    const interval = window.setInterval.bind(window), timeout = window.setTimeout.bind(window);
    const clearInterval = window.clearInterval.bind(window), clearTimeout = window.clearTimeout.bind(window);
    const tracked = (ms: number) => ms === 30000 || ms === 60000;
    window.setInterval = ((handler: any, ms: number, ...args: any[]) => {
      const id = interval(tracked(ms) ? () => {w.pollCallbacks++; handler(...args);} : handler, ms, ...args);
      if (tracked(ms)) w.pollTimers.add(id); return id;
    }) as typeof window.setInterval;
    window.setTimeout = ((handler: any, ms: number, ...args: any[]) => {
      const id = timeout(tracked(ms) ? () => {w.pollTimers.delete(id); w.pollCallbacks++; handler(...args);} : handler, ms, ...args);
      if (tracked(ms)) w.pollTimers.add(id); return id;
    }) as typeof window.setTimeout;
    window.clearTimeout = ((id: number) => {w.pollTimers.delete(id); clearTimeout(id);}) as typeof window.clearTimeout;
    window.clearInterval = ((id: number) => {w.pollTimers.delete(id); clearInterval(id);}) as typeof window.clearInterval;
    for (const target of [window, document]) {
      const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
      const watched = (name: string) => ['focus', 'visibilitychange', 'platform:drawer-opened'].includes(name);
      target.addEventListener = ((name: string, listener: any) => {if (watched(name)) w.listeners++; add(name, listener);}) as any;
      target.removeEventListener = ((name: string, listener: any) => {if (watched(name)) w.listeners--; remove(name, listener);}) as any;
    }
    const fetch = window.fetch.bind(window);
    window.fetch = ((url: any, options?: any) => {if (String(url).includes('activity-view/people')) w.peopleReads++; return fetch(url, options);}) as typeof window.fetch;
    const feed = (range: number) => ({schema: 1, at: Date.now() / 1000, window_seconds: range, step_seconds: range / 60,
      lost_after_seconds: 300, rules: {}, reach_days: 30, bots: [{owner: 'member', bot: 'bot', name: `Range ${range}`, model: null,
        state: 'idle', since: null, last_signal: null, tool: null, next_run: null, runs: []}]});
    w.view = w.ActivityPollingFixture.mountActivityView(document.getElementById('view'), async (action: string, values: any, signal?: AbortSignal) => {
      if (action !== 'activity_state') throw new Error('Unexpected action.');
      w.historyReads.push(values.range); w.signals.push(signal);
      const answer = feed(values.range);
      if (w.fail) {w.fail = false; throw new Error('Metadata unavailable.');}
      if (w.hold) await new Promise<void>((resolve, reject) => {
        w.releases.push(resolve);
        signal?.addEventListener('abort', () => {w.historyAborts++; if (!w.ignoreAbort) reject(new DOMException('Disposed', 'AbortError'));}, {once: true});
      });
      return answer;
    }, async (onData: (data: unknown) => void, signal: AbortSignal) => {
      w.streams++; onData(feed(3600));
      await new Promise<void>(resolve => signal.addEventListener('abort', () => {w.streamStops++; resolve();}, {once: true}));
    });
  });
  await expect(page.locator('.activity-bot')).toContainText('Range 3600');
  if (initiallyOffscreen) return;
  await expect(page.locator('.activity-person')).toContainText('Fixture person');
  await page.getByRole('combobox', {name: 'Range'}).selectOption('86400');
  await expect(page.locator('.activity-bot')).toContainText('Range 86400');
}
/** Show the view and wait until its observers have seen it. An observer also reports the hidden view once, some
 * time after it starts, so the count starts again in the step that shows the view. */
async function showView(page: Page) {
  await page.evaluate(() => {(document.querySelector('#view') as HTMLElement).style.display = ''; (window as any).resizeEvents = 0;});
  await expect.poll(() => page.evaluate(() => (window as any).resizeEvents)).toBeGreaterThan(0);
}
async function wake(page: Page) {
  await page.evaluate(() => {for (let n = 0; n < 3; n++) {
    window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('platform:drawer-opened'));
  }});
  await page.clock.runFor(60);
}

test('Activity polling: slow history reads do not overlap', async ({page}) => {
  await setup(page); await page.evaluate(() => {(window as any).hold = true;});
  await page.clock.runFor(60000);
  expect(await page.evaluate(() => (window as any).historyReads.length)).toBe(2);
});

test('Activity polling: compare timers, listeners, and hidden metadata requests', async ({page}) => {
  await setup(page);
  const visible = await page.evaluate(() => ({timers: (window as any).pollTimers.size, listeners: (window as any).listeners}));
  await page.evaluate(() => {const w = window as any; w.hiddenForActivity = true; w.pollCallbacks = 0; document.dispatchEvent(new Event('visibilitychange'));});
  const before = await page.evaluate(() => ({history: (window as any).historyReads.length, people: (window as any).peopleReads}));
  await page.clock.runFor(60000);
  const hidden = await page.evaluate(before => ({timers: (window as any).pollTimers.size, callbacks: (window as any).pollCallbacks,
    history: (window as any).historyReads.length - before.history, people: (window as any).peopleReads - before.people}), before);
  expect(visible).toEqual({timers: 2, listeners: process.env.ACTIVITY_POLL_BASELINE ? 1 : 7});
  expect(hidden.timers).toBe(process.env.ACTIVITY_POLL_BASELINE ? 2 : 0);
  expect(hidden.callbacks).toBe(process.env.ACTIVITY_POLL_BASELINE ? 3 : 0);
  expect(hidden.history).toBe(process.env.ACTIVITY_POLL_BASELINE ? 2 : 0);
  expect(hidden.people).toBe(process.env.ACTIVITY_POLL_BASELINE ? 1 : 0);
  console.log(JSON.stringify({activityComparison: {visible, hidden}}));
});

test('Activity polling: a late old range cannot replace the current range', async ({page}) => {
  await setup(page); await page.evaluate(() => {const w = window as any; w.hold = true; w.ignoreAbort = true;});
  await page.clock.runFor(30000);
  await page.evaluate(() => {(window as any).hold = false;});
  await page.getByRole('combobox', {name: 'Range'}).selectOption('604800');
  await expect(page.locator('.activity-bot')).toContainText('Range 604800');
  await page.evaluate(() => (window as any).releases[0]()); await page.clock.runFor(100);
  await expect(page.locator('.activity-bot')).toContainText('Range 604800');
});

test('Activity polling: disposal cancels history and removes poll timers and listeners', async ({page}) => {
  await setup(page); await page.evaluate(() => {(window as any).hold = true;}); await page.clock.runFor(30000);
  await page.evaluate(() => (window as any).view.clear());
  expect(await page.evaluate(() => (window as any).historyAborts)).toBe(1);
  expect(await page.evaluate(() => ({timers: (window as any).pollTimers.size, listeners: (window as any).listeners, observers: (window as any).resizeObservers}))).toEqual({timers: 0, listeners: 0, observers: 0});
});

test('Activity polling: wake events coalesce and a failed history read retries', async ({page}) => {
  await setup(page);
  const before = await page.evaluate(() => ({history: (window as any).historyReads.length, people: (window as any).peopleReads}));
  await wake(page);
  expect(await page.evaluate(() => (window as any).historyReads.length)).toBe(before.history + 1);
  await expect.poll(() => page.evaluate(() => (window as any).peopleReads)).toBe(before.people + 1);
  await page.evaluate(() => {(window as any).fail = true;}); await page.clock.runFor(30000);
  await expect(page.getByText('Agent activity is unavailable. Retrying…')).toBeVisible();
  await page.clock.runFor(30000); await expect(page.getByText('Agent activity is unavailable. Retrying…')).toHaveCount(0);
});

test('Activity polling: returning to the live hour stops history and reuses the live stream contract', async ({page}) => {
  await setup(page); await page.getByRole('combobox', {name: 'Range'}).selectOption('3600');
  await expect(page.locator('.activity-bot')).toContainText('Range 3600');
  const history = await page.evaluate(() => (window as any).historyReads.length);
  await page.clock.runFor(60000);
  expect(await page.evaluate(() => (window as any).historyReads.length)).toBe(history);
  expect(await page.evaluate(() => ({opened: (window as any).streams, stopped: (window as any).streamStops}))).toEqual({opened: 2, stopped: 1});
});

test('Activity polling: the UTC display switch issues no metadata reads', async ({page}) => {
  await setup(page);
  const before = await page.evaluate(() => ({history: (window as any).historyReads.length, people: (window as any).peopleReads}));
  await page.getByRole('checkbox', {name: 'UTC', exact: true}).check();
  await page.clock.runFor(100);
  await page.getByRole('checkbox', {name: 'UTC', exact: true}).uncheck();
  expect(await page.evaluate(() => ({history: (window as any).historyReads.length, people: (window as any).peopleReads}))).toEqual(before);
});

test('Activity polling: disposal cancels an outstanding people request', async ({page}) => {
  await setup(page);
  await page.route('https://activity.test/company/activity-view/people', async () => {await new Promise(() => {});});
  const started = page.waitForRequest(request => request.url().endsWith('/company/activity-view/people'));
  await page.clock.runFor(60000); await started;
  const canceled = page.waitForEvent('requestfailed', request => request.url().endsWith('/company/activity-view/people'));
  await page.evaluate(() => (window as any).view.clear()); await canceled;
  const reads = await page.evaluate(() => (window as any).peopleReads);
  await page.clock.runFor(60000);
  expect(await page.evaluate(() => (window as any).peopleReads)).toBe(reads);
});

test('Activity polling: metadata works without AbortSignal.any', async ({page}) => {
  await page.addInitScript(() => {Object.defineProperty(AbortSignal, 'any', {value: undefined, configurable: true});});
  await setup(page);
  await expect(page.locator('.activity-bot')).toContainText('Range 86400');
  await expect(page.locator('.activity-person')).toContainText('Fixture person');
});

test('Activity polling: offscreen wakes do not read and layout recovery needs no wake', async ({page}) => {
  await setup(page);
  const before = await page.evaluate(() => {
    const other = document.createElement('div'); other.className = 'activity-view'; other.textContent = 'Another visible Activity view'; document.body.append(other);
    (document.querySelector('#view') as HTMLElement).style.display = 'none';
    return {history: (window as any).historyReads.length, people: (window as any).peopleReads};
  });
  await wake(page);
  await expect.poll(() => page.evaluate(() => (window as any).pollTimers.size)).toBe(0);
  await page.clock.runFor(60000);
  expect(await page.evaluate(() => ({history: (window as any).historyReads.length, people: (window as any).peopleReads}))).toEqual(before);
  await showView(page);
  await page.clock.runFor(60);
  expect(await page.evaluate(() => (window as any).historyReads.length)).toBe(before.history + 1);
  await expect.poll(() => page.evaluate(() => (window as any).peopleReads)).toBe(before.people + 1);
});

test('Activity polling: history staleness includes the read budget but is not reset by starting a read', async ({page}) => {
  await setup(page); await page.evaluate(() => {(window as any).hold = true;});
  await page.clock.runFor(90000);
  await expect(page.getByText('Agent activity is unavailable. Retrying…')).toBeVisible();
  await expect(page.locator('.activity-stale')).toHaveCount(0);
  await page.clock.runFor(16000);
  await expect(page.locator('.activity-stale')).toBeVisible();
});

test('Activity polling: a pane mounted offscreen reads people promptly when shown', async ({page}) => {
  await setup(page, true);
  expect(await page.evaluate(() => (window as any).peopleReads)).toBe(0);
  expect(await page.evaluate(() => (window as any).pollTimers.size)).toBe(0);
  await showView(page);
  await page.clock.runFor(60);
  await expect(page.locator('.activity-person')).toContainText('Fixture person');
  expect(await page.evaluate(() => (window as any).peopleReads)).toBe(1);
});

async function setupPane(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  await page.route('https://pane.test/**', route => route.request().url().includes('/company/activity-view/people')
    ? route.fulfill({json: {schema: 1, at: 1893499200, presence: false, rules: {}, update_seconds: 300, people: [{subject: 'member', name: 'Fixture person'}]}})
    : route.fulfill({contentType: 'text/html', body: '<main id="view"></main>'}));
  await page.goto('https://pane.test/'); await page.addScriptTag({content: paneScript});
  await page.evaluate(() => {
    const w = window as any; w.streams = 0; w.streamStops = 0; w.reads = 0; w.readStops = 0; w.release = [];
    const feed = (range: number) => ({schema: 1, at: Date.now() / 1000, window_seconds: range, step_seconds: range / 60,
      lost_after_seconds: 300, rules: {}, reach_days: 30, bots: [{owner: 'member', bot: 'bot', name: `Range ${range}`, model: null,
        state: 'idle', since: null, last_signal: null, tool: null, next_run: null, runs: []}]});
    w.platformWindowSubscribe = async (key: string, subscription: any, onData: (data: unknown) => void, signal: AbortSignal) => {
      w.streams++; onData(feed(3600));
      await new Promise<void>(resolve => signal.addEventListener('abort', () => {w.streamStops++; resolve();}, {once: true}));
    };
    w.platformPageRead = async (action: string, values: any, signal: AbortSignal) => {
      if (action !== 'activity_state') throw new Error('Unexpected action.');
      w.reads++;
      await new Promise<void>((resolve, reject) => {w.release.push(resolve);
        signal.addEventListener('abort', () => {w.readStops++; reject(new DOMException('Canceled', 'AbortError'));}, {once: true});});
      return feed(values.range);
    };
    w.fixture = w.PanePollingFixture.mount(document.getElementById('view'));
  });
  await expect(page.locator('.activity-bot')).toContainText('Range 3600');
}
async function chatUpdates(page: Page) {
  for (let n = 0; n < 5; n++) {
    await page.evaluate(() => (window as any).PanePollingFixture.publishTurns('chat', []));
    await page.clock.runFor(1);
  }
}
test('streaming chat renders do not cancel a pending pane history read', async ({page}) => {
  await setupPane(page); await page.getByRole('combobox', {name: 'Range'}).selectOption('86400');
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toBe(1);
  await chatUpdates(page);
  expect(await page.evaluate(() => ({reads: (window as any).reads, canceled: (window as any).readStops}))).toEqual({reads: 1, canceled: 0});
  await page.evaluate(() => (window as any).release[0]());
  await expect(page.locator('.activity-bot')).toContainText('Range 86400');
});
test('streaming chat renders do not reopen the live Activity pane stream', async ({page}) => {
  await setupPane(page); await chatUpdates(page);
  expect(await page.evaluate(() => ({streams: (window as any).streams, canceled: (window as any).streamStops}))).toEqual({streams: 1, canceled: 0});
});
