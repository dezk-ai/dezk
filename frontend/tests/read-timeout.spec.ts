import {test, expect, type Page} from '@playwright/test';
import {build} from 'vite';
import {resolve} from 'node:path';
let script = '';
test.beforeAll(async () => {
  const built = await build({configFile: false, logLevel: 'silent', build: {write: false,
    lib: {entry: resolve(import.meta.dirname, '../src/read-timeout.ts'), name: 'ReadTimeoutFixture', formats: ['iife']}}});
  const output = Array.isArray(built) ? built[0] : built;
  if (!('output' in output)) throw new Error('No timeout fixture output.');
  const chunk = output.output.find(item => item.type === 'chunk');
  if (!chunk || chunk.type !== 'chunk') throw new Error('No timeout fixture script.');
  script = chunk.code;
});
async function setup(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  await page.setContent('<main>Metadata timeout fixture</main>'); await page.addScriptTag({content: script});
}
test('a metadata deadline aborts its active read', async ({page}) => {
  await setup(page);
  await page.evaluate(() => {const w = window as any; w.state = 'pending'; w.aborted = false;
    w.ReadTimeoutFixture.readWithTimeout((signal: AbortSignal) => new Promise(() => {
      signal.addEventListener('abort', () => {w.aborted = true;});
    })).catch((error: Error) => {w.state = error.name;});
  });
  await page.clock.runFor(14999); expect(await page.evaluate(() => (window as any).state)).toBe('pending');
  await page.clock.runFor(1);
  expect(await page.evaluate(() => ({state: (window as any).state, aborted: (window as any).aborted}))).toEqual({state: 'TimeoutError', aborted: true});
});
test('canceling one authorization wait does not cancel the shared flight or another waiter', async ({page}) => {
  await setup(page);
  await page.evaluate(() => {const w = window as any; w.first = 'pending'; w.second = 'pending'; w.completed = false;
    const shared = new Promise<string>(resolve => {w.finish = () => {w.completed = true; resolve('ready');};});
    const caller = new AbortController();
    w.ReadTimeoutFixture.readWithTimeout(() => shared, caller.signal).then((value: string) => w.first = value, (error: Error) => w.first = error.name);
    w.ReadTimeoutFixture.readWithTimeout(() => shared).then((value: string) => w.second = value);
    caller.abort();
  });
  expect(await page.evaluate(() => ({first: (window as any).first, second: (window as any).second, completed: (window as any).completed})))
    .toEqual({first: 'AbortError', second: 'pending', completed: false});
  await page.evaluate(() => (window as any).finish());
  expect(await page.evaluate(() => ({first: (window as any).first, second: (window as any).second, completed: (window as any).completed})))
    .toEqual({first: 'AbortError', second: 'ready', completed: true});
});
test('an already canceled caller starts no read', async ({page}) => {
  await setup(page);
  expect(await page.evaluate(async () => {
    const w = window as any, caller = new AbortController(); caller.abort(); let calls = 0;
    try {await w.ReadTimeoutFixture.readWithTimeout(async () => {calls++;}, caller.signal);} catch {}
    return calls;
  })).toBe(0);
});
