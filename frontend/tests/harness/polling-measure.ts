/* The polling measurements of polling-callers.spec.ts and pill-document-polling.spec.ts.
 * docs/editions.md: the specs of an extension measure the callers and the pills of its modules with the same
 * code, so it is in the harness. An extension's spec gives its own callers, fetch answers and fixture mounts. */
import {expect, type Page, type TestInfo} from '@playwright/test';
import {build} from 'vite';
import {execFileSync} from 'node:child_process';
import {cpSync, mkdirSync, symlinkSync, writeFileSync} from 'node:fs';
import {dirname, join, resolve} from 'node:path';
import {extensionModules} from '../../vite.extensions';

const root = resolve(import.meta.dirname, '../../..');
const expose: Record<string, string> = {
  'assistant-bots.tsx': 'export {useRelay as measuredUseRelay, CardList as MeasuredCards};',
  'rooms.tsx': 'export {RoomShell as MeasuredRooms};',
  'computers.tsx': 'export {CloudComputer as MeasuredComputer};',
};
/** Build the caller fixture of each [label, ref] version in ``temporary``: a git ref, or the working tree when ``comparing`` is off. */
export async function buildCallers(temporary: string, versions: string[][], comparing = false) {
  const bundles = new Map<string, string>();
  for (const [label, ref] of versions) {
    const snapshot = join(temporary, label);
    mkdirSync(snapshot);
    if (comparing) {
      const archive = join(temporary, `${label}.tar`);
      execFileSync('git', ['archive', '--output', archive, ref, 'frontend', 'tenancy/static/tenancy/download-feedback.js'], {cwd: root});
      execFileSync('tar', ['-xf', archive, '-C', snapshot]);
    } else {
      mkdirSync(join(snapshot, 'frontend'));
      cpSync(join(root, 'frontend/src'), join(snapshot, 'frontend/src'), {recursive: true});
      cpSync(join(root, 'frontend/tsconfig.json'), join(snapshot, 'frontend/tsconfig.json'));
      mkdirSync(join(snapshot, 'tenancy/static/tenancy'), {recursive: true});
      cpSync(join(root, 'tenancy/static/tenancy/download-feedback.js'), join(snapshot, 'tenancy/static/tenancy/download-feedback.js'));
    }
    const frontend = join(snapshot, 'frontend');
    symlinkSync(join(root, 'frontend/node_modules'), join(frontend, 'node_modules'), 'dir');
    // The adapter imports ../src because its committed location is tests/.
    mkdirSync(join(frontend, 'tests'), {recursive: true});
    cpSync(join(root, 'frontend/tests/polling-caller-fixture.tsx'), join(frontend, 'tests/fixture.tsx'));
    const output = await build({root: frontend, configFile: false, logLevel: 'error', define: {'process.env.NODE_ENV': '"production"'},
      plugins: [extensionModules(), {name: 'measurement-open-modules', enforce: 'pre', resolveId(source, importer) {
        // docs/editions.md (amendment of 2026-11-26): a module outside the snapshot that reads the open modules reads those of
        // this snapshot, so an extension registers its slot entries in the slot registry that the fixture reads.
        const open = resolve(root, 'frontend/src') + '/';
        const target = importer && !importer.startsWith(snapshot + '/') && /^[.]/.test(source) ? resolve(dirname(importer), source) : '';
        return target.startsWith(open) ? this.resolve(join(frontend, 'src', target.slice(open.length)), importer, {skipSelf: true}) : null;
      }}, {name: 'measurement-private-exports', enforce: 'pre', transform(source, id) {
        const extra = expose[id.split('/').pop()!];
        return extra ? {code: source + '\n' + extra, map: null} : null;
      }}],
      build: {write: false, minify: false, lib: {entry: join(frontend, 'tests/fixture.tsx'), formats: ['iife'], name: 'CallerMeasurement'}},
    });
    const result = Array.isArray(output) && output.length === 1 ? output[0] : output;
    if (Array.isArray(result) || !('output' in result)) throw new Error('Unexpected fixture build');
    const chunk = result.output.find(item => item.type === 'chunk' && item.isEntry);
    if (!chunk || chunk.type !== 'chunk') throw new Error('Missing fixture bundle');
    bundles.set(label, chunk.code);
  }
  return bundles;
}

/** The options of one caller measurement: the fixture to mount and its options, the fetch answers by URL part (the
 * first part that the URL holds answers), and a step before the measurement starts. */
export type CallerOptions = {mount?: Record<string, unknown>; answers?: Record<string, unknown>; before?: (page: Page) => Promise<void>;
  offered?: Record<string, string[]>};

/** Measure the timers, listeners and reads of one polling caller. */
export async function measureCaller(page: Page, testInfo: TestInfo, bundle: string, label: string, ref: string, caller: string, interval: number,
  {mount = {}, answers = {}, before, offered = {}}: CallerOptions = {}) {
  const pageErrors: string[] = [];
  page.on('pageerror', error => pageErrors.push(error.stack || error.message));
  await page.route('**/*', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><div id="fixture"></div><div id="rail"></div><div id="main"></div><div id="panel"></div><div id="csrf-source"><input value="synthetic"></div><div id="write-approvals" data-list-url="/fixture/approvals"></div>'}));
  await page.goto('http://fixture.invalid/');
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.addScriptTag({content: bundle});
  expect(pageErrors).toEqual([]);
  await page.evaluate(({caller, offered, answers, mount}) => {
    const w = window as any;
    w.measure = {hidden: false, requests: [] as string[], timers: new Map(), listeners: new Map(), errors: []};
    const m = w.measure;
    Object.defineProperty(document, 'hidden', {get: () => m.hidden, configurable: true});
    for (const [setName, clearName, repeats] of [['setTimeout', 'clearTimeout', false], ['setInterval', 'clearInterval', true]] as const) {
      const set = window[setName].bind(window), clear = window[clearName].bind(window);
      (window as any)[setName] = (callback: (...args: any[]) => void, delay: number, ...args: any[]) => {
        const id = set(() => {if (!repeats) m.timers.delete(id); callback(...args);}, delay);
        m.timers.set(id, {kind: setName, delay}); return id;
      };
      (window as any)[clearName] = (id: number) => {m.timers.delete(id); clear(id);};
    }
    for (const [index, target] of [window, document].entries()) {
      const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
      target.addEventListener = ((type: string, listener: any, options: any) => {
        if (type !== 'selectionchange') {let values = m.listeners.get(index + ':' + type); if (!values) m.listeners.set(index + ':' + type, values = new Set()); values.add(listener);}
        add(type, listener, options);
      }) as any;
      target.removeEventListener = ((type: string, listener: any, options: any) => {m.listeners.get(index + ':' + type)?.delete(listener); remove(type, listener, options);}) as any;
    }
    const id = '20000000-0000-4000-8000-000000000001';
    const roomSnapshot = {rooms: [], colleagues: [], viewer: id, chat: true, sources: []};
    w.platformAssistantRelay = async () => {m.requests.push('assistant_calls'); return {calls: []};};
    w.platformPageRead = async () => {m.requests.push('room_reviews'); return [];};
    w.fetch = async (input: any) => {
      const url = String(input); m.requests.push(url);
      let body: any;
      const answered = Object.entries(answers).find(([part]) => url.includes(part));
      if (answered) body = answered[1];
      else if (url.includes('approvals')) body = {proposals: [], rules: []};
      else if (url.includes('/apps/')) body = {allowed: true, pending: [], active: [], stopped: []};
      else if (url.includes('/pages/published/api/')) body = {allowed: true, pages: []};
      else if (url.includes('snapshot')) body = roomSnapshot;
      else if (url.includes('bootstrap')) body = {bundle: 'chat-fixture.js'};
      else if (url.includes('feed')) body = {announcements: [], server_now: new Date().toISOString(), poll_after_seconds: 60};
      else if (url.includes('alerts')) body = {events: [], unread: 0};
      else if (url.includes('/computer')) body = {state: 'running', mode: 'restart'};
      else if (url.includes('bot-state')) body = {proposals: [], findings: []};
      else {m.errors.push('Unexpected fixture request: ' + url); body = {};}
      return new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
    };
    if (caller === 'release') {
      const script = document.createElement('script'); script.type = 'application/json';
      script.src = '/static/tenancy/chat-assets/chat-fixture.js'; document.head.appendChild(script);
    }
    w.callerFixture.mount(mount.fixture, offered, mount);
  }, {caller, offered, answers, mount: {fixture: caller, ...mount}});
  const settle = async () => { for (let n = 0; n < 5; ++n) await page.evaluate(async () => {for (let i = 0; i < 15; i++) await Promise.resolve();}); };
  await settle();
  if (before) {await before(page); await settle();}
  const snapshot = () => page.evaluate(() => {
    const m = (window as any).measure;
    return {requests: m.requests.length, timers: m.timers.size,
      listeners: [...m.listeners.values()].reduce((n: number, values: any) => n + values.size, 0),
      timerDelays: [...m.timers.values()], requestPaths: [...new Set(m.requests)], errors: m.errors};
  });
  // A resolved fetch can still await React's commit before its polling effect
  // starts (notably a restore operation). Fix the phase origin at that effect.
  const firstDelay = caller === 'reviews' ? 1500 : interval;
  await expect.poll(() => page.evaluate(delay =>
    [...(window as any).measure.timers.values()].some((timer: any) => timer.delay === delay), firstDelay),
  {message: 'The actual caller must install its first polling timer before measurement'}).toBe(true);
  const advance = async () => {for (let n = 0; n < 4; n++) {await page.clock.runFor(interval / 2); await settle();}};
  const mounted = await snapshot();
  await advance(); const visible = await snapshot();
  expect(visible.requests, 'The real caller must reach its generated read').toBeGreaterThan(0);
  await page.evaluate(() => {const m = (window as any).measure; m.hidden = true; document.dispatchEvent(new Event('visibilitychange'));});
  await settle(); const hiddenStart = await snapshot();
  await advance(); const hidden = await snapshot();
  if (label !== 'before' && caller !== 'relay') {
    expect(hidden.requests).toBe(hiddenStart.requests);
    // Announcements only run their 500 ms display clock while announcements are present
    // (the historical `after` baseline kept it running when empty).
    expect(hidden.timers).toBe(caller === 'announcements' && label === 'after' ? 1 : 0);
  }
  await page.evaluate(() => {const m = (window as any).measure; m.hidden = false; document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus')); window.dispatchEvent(new Event('focus'));});
  await page.clock.runFor(60); await settle(); const wake = await snapshot();
  if (label !== 'before') expect(wake.requests - hidden.requests).toBeLessThanOrEqual(1);
  await page.evaluate(() => (window as any).callerFixture.unmount()); await settle();
  const unmounted = await snapshot(); await advance(); const stopped = await snapshot();
  expect(stopped.errors).toEqual([]);
  expect(pageErrors).toEqual([]);
  expect(stopped.requests).toBe(unmounted.requests);
  expect(stopped.timers).toBe(0);
  expect(stopped.listeners).toBe(0);
  const result = {label, ref, caller, interval, mounted, visible, hiddenStart, hidden, wake, unmounted, stopped};
  await testInfo.attach('caller-measurement', {body: JSON.stringify(result, null, 2), contentType: 'application/json'});
  if (process.env.BW262_RESULTS) {
    mkdirSync(process.env.BW262_RESULTS, {recursive: true});
    writeFileSync(join(process.env.BW262_RESULTS, `${label}-${caller}-${testInfo.repeatEachIndex}.json`), JSON.stringify(result, null, 2) + '\n');
  }
}

/** Build the pill fixture of each version in ``temporary``: 'baseline' is the commit ``baseline``, 'current' the working tree. */
export async function buildPills(temporary: string, versions: string[], baseline: string) {
  const bundles = new Map<string, string>();
  for (const label of versions) {
    const snapshot = join(temporary, label);
    mkdirSync(join(snapshot, 'frontend'), {recursive: true});
    if (label === 'baseline') {
      const archive = join(temporary, 'baseline.tar');
      execFileSync('git', ['archive', '--output', archive, baseline, 'frontend/src', 'frontend/tsconfig.json'], {cwd: root});
      execFileSync('tar', ['-xf', archive, '-C', snapshot]);
    } else {
      // docs/editions.md (amendment of 2026-11-26): a link, so the fixture and the extension's modules share one slot registry.
      symlinkSync(join(root, 'frontend/src'), join(snapshot, 'frontend/src'), 'dir');
      cpSync(join(root, 'frontend/tsconfig.json'), join(snapshot, 'frontend/tsconfig.json'));
    }
    const frontend = join(snapshot, 'frontend');
    mkdirSync(join(frontend, 'tests'));
    cpSync(join(root, 'frontend/tests/pill-document-fixture.tsx'), join(frontend, 'tests/fixture.tsx'));
    symlinkSync(join(root, 'frontend/node_modules'), join(frontend, 'node_modules'), 'dir');
    const output = await build({root: frontend, configFile: false, logLevel: 'error', plugins: [extensionModules()],
      define: {'process.env.NODE_ENV': '"production"'},
      build: {write: false, minify: false, lib: {entry: join(frontend, 'tests/fixture.tsx'), formats: ['iife'], name: 'PillFixture'}},
    });
    const result = Array.isArray(output) ? output[0] : output;
    const entry = 'output' in result && result.output.find(item => item.type === 'chunk' && item.isEntry);
    if (!entry || entry.type !== 'chunk') throw new Error('Missing actual-pill bundle');
    bundles.set(label, entry.code);
  }
  return bundles;
}

/** What an extension's status pills add: the routes that each read asks, the answers of those routes, the
 * delays of their own timers and the count of their lifetime listeners. The open pills add nothing. */
export type PillExtra = {reads: string[]; answers: Record<string, unknown>; timers: number[]; listeners: number};

/** Measure the reads, timers and listeners of the actual global pill of ``kind``. */
export async function measurePill(page: Page, testInfo: TestInfo, bundle: string, label: string, kind: 'status' | 'model', baseline: string,
  offered: Record<string, string[]> = {}, extra: PillExtra = {reads: [], answers: {}, timers: [], listeners: 0}) {
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.fulfill({contentType: 'text/html', body: '<!doctype html><div id="fixture"></div>'}));
  await page.goto('http://fixture.invalid/');
  await page.clock.install({time: new Date('2030-01-01T00:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T00:00:01Z'));
  await page.addScriptTag({content: bundle});
  await page.evaluate(({kind, offered, reads, answers}) => {
    const w = window as any;
    const m = w.pillMeasure = {hidden: false, hold: false, pending: 0, releases: [] as (() => void)[],
      requests: [] as unknown[], timers: new Map(), listeners: new Map(), queries: 0, layouts: 0, unexpected: [] as string[]};
    Object.defineProperty(document, 'hidden', {get: () => m.hidden, configurable: true});
    const query = document.querySelectorAll.bind(document), rects = document.body.getClientRects.bind(document.body);
    document.querySelectorAll = ((selector: string) => {if (selector === 'body') m.queries++; return query(selector);}) as typeof document.querySelectorAll;
    document.body.getClientRects = () => {m.layouts++; return rects();};
    const set = window.setTimeout.bind(window), clear = window.clearTimeout.bind(window);
    window.setTimeout = ((callback: (...args: any[]) => void, delay: number, ...args: any[]) => {
      const id = set(() => {m.timers.delete(id); callback(...args);}, delay);
      m.timers.set(id, delay); return id;
    }) as typeof window.setTimeout;
    window.clearTimeout = ((id: number) => {m.timers.delete(id); clear(id);}) as typeof window.clearTimeout;
    for (const [index, target] of [window, document].entries()) {
      const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
      const tracked = (name: string) => ['focus', 'visibilitychange', 'platform:drawer-opened'].includes(name);
      target.addEventListener = ((name: string, listener: any, options: any) => {
        if (tracked(name)) {const key = index + ':' + name; if (!m.listeners.has(key)) m.listeners.set(key, new Set()); m.listeners.get(key).add(listener);}
        add(name, listener, options);
      }) as any;
      target.removeEventListener = ((name: string, listener: any, options: any) => {
        m.listeners.get(index + ':' + name)?.delete(listener); remove(name, listener, options);
      }) as any;
    }
    const bot = '30000000-0000-4000-8000-000000000001';
    w.platformPageRead = async () => ({schema: 1, subject: 'synthetic', members: {}});
    w.fetch = async (input: string, init: RequestInit = {}) => {
      const url = String(input), target = kind === 'model' ? url.startsWith('/account/model/api/?bot=')
        : ['/account/apps/api/', ...reads].includes(url);
      let body: unknown;
      if (url.startsWith('/account/model/api/?bot=')) body = {bot, current: 'a', default: 'a', choice: '', choice_dropped: false,
        choices: [{key: 'a', label: 'Alpha', rates: null}, {key: 'b', label: 'Beta', rates: null}]};
      else if (url === '/account/apps/api/') body = {active: [{id: 'synthetic', name: 'Generated app'}]};
      else if (url in answers) body = answers[url];
      else {m.unexpected.push(url); body = {};}
      if (target) {
        m.requests.push({url, method: init.method || 'GET', credentials: init.credentials, headers: [...new Headers(init.headers)]});
        m.pending++;
        if (m.hold) await new Promise<void>(resolve => m.releases.push(resolve));
        m.pending--;
      }
      return new Response(JSON.stringify(body), {status: 200, headers: {'Content-Type': 'application/json'}});
    };
    w.pillFixture.mount(kind, offered);
  }, {kind, offered, reads: kind === 'status' ? extra.reads : [], answers: extra.answers});
  const settle = async () => {
    for (let n = 0; n < 3; n++) await page.evaluate(() => new Promise<void>(resolve => {
      const channel = new MessageChannel(); channel.port1.onmessage = () => {channel.port1.close(); channel.port2.close(); resolve();};
      channel.port2.postMessage(null);
    }));
  };
  const snapshot = () => page.evaluate(() => {
    const m = (window as any).pillMeasure;
    return {requests: [...m.requests], pending: m.pending, timers: [...m.timers.values()].sort(),
      listeners: [...m.listeners.values()].reduce((n: number, values: any) => n + values.size, 0),
      queries: m.queries, layouts: m.layouts, unexpected: [...m.unexpected]};
  });
  const advance = async (ms: number) => {await page.clock.runFor(ms); await settle();};
  const burst = () => page.evaluate(() => {
    for (let n = 0; n < 3; n++) {
      window.dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange'));
      window.dispatchEvent(new Event('platform:drawer-opened'));
    }
  });
  await settle();
  await expect(page.getByText(kind === 'model' ? 'Alpha' : 'Generated app', {exact: false}).first()).toBeVisible();
  // docs/editions.md: an extension's status pills read their own routes and keep their own timers and listeners.
  const status = kind === 'status';
  const perRead = 1 + (status ? extra.reads.length : 0);
  const timers = status ? extra.timers : [], listeners = status ? extra.listeners : 0;
  const mounted = await snapshot();
  expect(mounted.requests).toHaveLength(perRead);
  expect(mounted.pending).toBe(0);
  expect(mounted.timers).toEqual([60000, ...timers].sort());
  expect(mounted.listeners).toBe(3 + listeners);
  // Separate completed wakes exceed one read per minute, with no new rate cap.
  for (let n = 0; n < 20; n++) {await burst(); await advance(50);}
  const wakes = await snapshot();
  expect(wakes.requests).toHaveLength(21 * perRead);
  await page.evaluate(() => {(window as any).pillMeasure.hold = true;});
  await burst(); await advance(50);
  const held = await snapshot(); expect(held.pending).toBe(perRead);
  expect(held.timers).toEqual(timers);
  for (let n = 0; n < 3; n++) {await burst(); await advance(1000);}
  expect((await snapshot()).requests).toHaveLength(22 * perRead);
  await page.evaluate(() => {const m = (window as any).pillMeasure; m.hold = false; m.releases.splice(0).forEach((release: () => void) => release());});
  await settle(); await advance(50);
  const followup = await snapshot(); expect(followup.requests).toHaveLength(23 * perRead);
  await advance(59999); expect((await snapshot()).requests).toHaveLength(23 * perRead);
  await advance(1); const periodic = await snapshot(); expect(periodic.requests).toHaveLength(24 * perRead);
  await page.evaluate(() => {const m = (window as any).pillMeasure; m.hidden = true; document.dispatchEvent(new Event('visibilitychange'));});
  await burst(); await advance(120000);
  const hidden = await snapshot(); expect(hidden.requests).toHaveLength(24 * perRead);
  // An extension's pill may retain its own timer and lifetime resume listeners.
  expect(hidden.timers).toEqual(timers);
  await page.evaluate(() => {(window as any).pillMeasure.hidden = false;});
  await burst(); await advance(50);
  const resumed = await snapshot(); expect(resumed.requests).toHaveLength(25 * perRead);
  await page.evaluate(() => {(window as any).pillMeasure.hold = true;});
  await burst(); await advance(50);
  const disposing = await snapshot(); expect(disposing.pending).toBe(perRead);
  await page.evaluate(() => (window as any).pillFixture.unmount()); await settle();
  const disposed = await snapshot();
  await page.evaluate(() => {const m = (window as any).pillMeasure; m.hold = false; m.releases.splice(0).forEach((release: () => void) => release());});
  await settle(); await burst(); await advance(120000);
  const stopped = await snapshot();
  expect(stopped.requests).toEqual(disposed.requests); expect(stopped.timers).toEqual([]);
  expect(stopped.listeners).toBe(listeners);
  expect(stopped.pending).toBe(0); await expect(page.locator('#fixture')).toBeEmpty();
  expect(stopped.unexpected).toEqual([]); expect(errors).toEqual([]);
  for (const request of stopped.requests) expect(request).toMatchObject({method: 'GET', credentials: 'same-origin', headers: [['accept', 'application/json']]});
  if (label === 'baseline') {expect(stopped.queries).toBeGreaterThan(0); expect(stopped.layouts).toBeGreaterThan(0);}
  else {expect(stopped.queries).toBe(0); expect(stopped.layouts).toBe(0);}
  await testInfo.attach('actual-pill-measurement', {body: JSON.stringify({label, kind, baseline, mounted, wakes, held, followup, periodic, hidden, resumed, disposing, disposed, stopped}, null, 2), contentType: 'application/json'});
}
