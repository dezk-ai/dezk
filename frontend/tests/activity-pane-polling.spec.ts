import {test, expect, type Page} from '@playwright/test';
import {build} from 'vite';
import {resolve} from 'node:path';
import {extensionModules} from '../vite.extensions';
// docs/editions.md: the fixture reaches turn.tsx, which imports the extension entry of its bundle.
const built = await build({configFile: false, logLevel: 'silent', plugins: [extensionModules()], define: {'process.env.NODE_ENV': JSON.stringify('production'),
  __MERMAID_ENTRY__: JSON.stringify('unused-fixture'), __OFFICE_WORKER__: JSON.stringify('unused-fixture'),
  __CODE_WORKER__: JSON.stringify('unused-fixture')},
  build: {write: false, lib: {entry: resolve(import.meta.dirname, 'harness/activity-pane-polling.tsx'), name: 'PanePollingFixture', formats: ['iife']}}});
const output = Array.isArray(built) ? built[0] : built;
if (!('output' in output)) throw new Error('No fixture output.');
const chunk = output.output.find(item => item.type === 'chunk');
if (!chunk || chunk.type !== 'chunk') throw new Error('No fixture script.');
const script = chunk.code;
async function setup(page: Page) {
  await page.clock.install({time: new Date('2030-01-01T12:00:00Z')});
  await page.clock.pauseAt(new Date('2030-01-01T12:00:01Z'));
  await page.route('https://pane.test/**', route => route.request().url().includes('/company/activity-view/people')
    ? route.fulfill({json: {schema: 1, at: 1893499200, presence: false, rules: {}, update_seconds: 300, people: [{subject: 'member', name: 'Fixture person'}]}})
    : route.fulfill({contentType: 'text/html', body: '<main id="view"></main>'}));
  await page.goto('https://pane.test/'); await page.addScriptTag({content: script});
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
  await setup(page); await page.getByRole('combobox', {name: 'Range'}).selectOption('86400');
  await expect.poll(() => page.evaluate(() => (window as any).reads)).toBe(1);
  await chatUpdates(page);
  expect(await page.evaluate(() => ({reads: (window as any).reads, canceled: (window as any).readStops}))).toEqual({reads: 1, canceled: 0});
  await page.evaluate(() => (window as any).release[0]());
  await expect(page.locator('.activity-bot')).toContainText('Range 86400');
});
test('streaming chat renders do not reopen the live Activity pane stream', async ({page}) => {
  await setup(page); await chatUpdates(page);
  expect(await page.evaluate(() => ({streams: (window as any).streams, canceled: (window as any).streamStops}))).toEqual({streams: 1, canceled: 0});
});
