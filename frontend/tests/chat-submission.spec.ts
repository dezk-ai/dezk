import {expect, test, type Page} from '@playwright/test';
import {resolve} from 'node:path';
import {build} from 'vite';
import {extensionModules} from '../vite.extensions';

let fixtureScript = '';
test.beforeAll(async () => {
  const built = await build({
    configFile: false,
    logLevel: 'silent',
    plugins: [extensionModules()],
    define: {
      'process.env.NODE_ENV': JSON.stringify('production'),
      __MERMAID_ENTRY__: JSON.stringify('unused-fixture'),
      __OFFICE_WORKER__: JSON.stringify('unused-fixture'),
      __CODE_WORKER__: JSON.stringify('unused-fixture'),
    },
    build: {
      write: false,
      lib: {
        entry: resolve(import.meta.dirname, 'harness/submission-fixture.ts'),
        name: 'SubmissionFixture',
        formats: ['iife'],
      },
    },
  });
  const output = Array.isArray(built) ? built[0] : built;
  if (!('output' in output)) throw new Error('Submission fixture build returned no output.');
  const chunk = output.output.find(item => item.type === 'chunk');
  if (!chunk || chunk.type !== 'chunk') throw new Error('Submission fixture has no script chunk.');
  fixtureScript = chunk.code;
});

async function mount(page: Page) {
  await page.route('https://submission.test/', route =>
    route.fulfill({contentType: 'text/html', body: '<main id="app"></main>'}));
  await page.goto('https://submission.test/');
  await page.addScriptTag({content: fixtureScript});
}

test('switching chats while templateSkillsReady is pending cancels submission', async ({page}) => {
  await mount(page);
  const result = await page.evaluate(async () => {
    const h = (window as any).SubmissionFixture.makeHarness('conv-a');
    const promise = h.controller.submitText('hello agent A');
    h.switchConversation('conv-b', 'bot-b');
    h.resolveSkills();
    const ok = await promise;
    return {ok, submitted: h.submitted, requested: h.requested, pending: h.state.pending};
  });
  expect(result).toEqual({ok: false, submitted: [], requested: [], pending: null});
});

test('switching chats while file upload is pending cancels submission and leaves new chat untouched', async ({page}) => {
  await mount(page);
  const result = await page.evaluate(async () => {
    const h = (window as any).SubmissionFixture.makeHarness('conv-a');
    let resolveUpload!: (res: Response) => void;
    let signalStarted!: () => void;
    const uploadStarted = new Promise<void>(resolve => { signalStarted = resolve; });
    const nativeFetch = window.fetch;
    window.fetch = (() => {
      signalStarted();
      return new Promise<Response>(resolve => { resolveUpload = resolve; });
    }) as typeof fetch;
    try {
      h.resolveSkills();
      const file = new File(['abc'], 'note.txt', {type: 'text/plain'});
      const promise = h.controller.submitText('with file', [file]);
      await uploadStarted;
      h.switchConversation('conv-b', 'bot-b');
      h.state.dispatch({type: 'SUBMISSION_UPLOAD_START'});
      resolveUpload(new Response(JSON.stringify({id: 'att-1'}), {
        status: 200,
        headers: {'content-type': 'application/json'},
      }));
      const ok = await promise;
      return {
        ok,
        submitted: h.submitted,
        requested: h.requested,
        pending: h.state.pending,
        pendingFiles: h.state.pendingFiles.length,
        submissionPhase: h.state.machine.submission.phase,
      };
    } finally {
      window.fetch = nativeFetch;
    }
  });
  expect(result).toEqual({
    ok: false,
    submitted: [],
    requested: [],
    pending: null,
    pendingFiles: 0,
    submissionPhase: 'uploading',
  });
});

test('switching chats mid-upload stops queued files and suppresses stale status and toast', async ({page}) => {
  await mount(page);
  const result = await page.evaluate(async () => {
    const fixture = (window as any).SubmissionFixture;
    fixture.clearToasts();
    const h = fixture.makeHarness('conv-a');
    const pendingRejects: Array<(err: Error) => void> = [];
    let fetchCount = 0;
    let signalThreeStarted!: () => void;
    const threeStarted = new Promise<void>(resolve => { signalThreeStarted = resolve; });
    const nativeFetch = window.fetch;
    window.fetch = ((input: RequestInfo | URL) => {
      if (String(input) !== '/chat/attachments') return Promise.resolve(new Response('ok'));
      fetchCount++;
      if (fetchCount === 3) signalThreeStarted();
      return new Promise<Response>((_resolve, reject) => { pendingRejects.push(reject); });
    }) as typeof fetch;
    try {
      h.resolveSkills();
      const files = Array.from({length: 5}, (_, idx) =>
        new File([`data-${idx}`], `file-${idx}.txt`, {type: 'text/plain'}));
      const promise = h.controller.submitText('five files', files);
      await threeStarted;
      const statusesBeforeSwitch = h.statuses.length;
      h.switchConversation('conv-b', 'bot-b');
      for (const reject of pendingRejects) reject(new Error('upload failed'));
      const ok = await promise;
      return {
        ok,
        fetchCount,
        statusesAddedAfterSwitch: h.statuses.length - statusesBeforeSwitch,
        toasts: fixture.getToasts().length,
        submitted: h.submitted.length,
      };
    } finally {
      window.fetch = nativeFetch;
      fixture.clearToasts();
    }
  });
  expect(result).toEqual({
    ok: false,
    fetchCount: 3,
    statusesAddedAfterSwitch: 0,
    toasts: 0,
    submitted: 0,
  });
});

test('switching chats mid-upload stops queued files even when in-flight uploads resolve', async ({page}) => {
  await mount(page);
  const result = await page.evaluate(async () => {
    const fixture = (window as any).SubmissionFixture;
    fixture.clearToasts();
    const h = fixture.makeHarness('conv-a');
    const pendingResolves: Array<(res: Response) => void> = [];
    let fetchCount = 0;
    let signalThreeStarted!: () => void;
    const threeStarted = new Promise<void>(resolve => { signalThreeStarted = resolve; });
    const nativeFetch = window.fetch;
    window.fetch = ((input: RequestInfo | URL) => {
      if (String(input) !== '/chat/attachments') return Promise.resolve(new Response('ok'));
      fetchCount++;
      if (fetchCount === 3) signalThreeStarted();
      return new Promise<Response>(resolve => { pendingResolves.push(resolve); });
    }) as typeof fetch;
    try {
      h.resolveSkills();
      const files = Array.from({length: 5}, (_, idx) =>
        new File([`data-${idx}`], `file-${idx}.txt`, {type: 'text/plain'}));
      const promise = h.controller.submitText('five files', files);
      await threeStarted;
      const statusesBeforeSwitch = h.statuses.length;
      h.switchConversation('conv-b', 'bot-b');
      pendingResolves.forEach((resolve, idx) =>
        resolve(new Response(JSON.stringify({id: `att-${idx}`}), {
          status: 200,
          headers: {'content-type': 'application/json'},
        })));
      const ok = await promise;
      return {
        ok,
        fetchCount,
        statusesAddedAfterSwitch: h.statuses.length - statusesBeforeSwitch,
        submitted: h.submitted.length,
      };
    } finally {
      window.fetch = nativeFetch;
      fixture.clearToasts();
    }
  });
  expect(result).toEqual({
    ok: false,
    fetchCount: 3,
    statusesAddedAfterSwitch: 0,
    submitted: 0,
  });
});

test('submitText submits to initialConversation when no chat switch occurs', async ({page}) => {
  await mount(page);
  const result = await page.evaluate(async () => {
    const h = (window as any).SubmissionFixture.makeHarness('conv-a');
    h.resolveSkills();
    const ok = await h.controller.submitText('hello agent A');
    return {ok, submitted: h.submitted};
  });
  expect(result.ok).toBe(true);
  expect(result.submitted).toHaveLength(1);
  expect(result.submitted[0]).toMatchObject({conversation: 'conv-a', text: 'hello agent A'});
});
