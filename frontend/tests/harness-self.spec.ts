import {test, expect} from '@playwright/test';
import {resolve} from 'node:path';
import {createServer, type ServerResponse} from 'node:http';
import {pendingFixtureReads, installAppTestAbort, type Page} from './harness/app-shell';

installAppTestAbort();

function pageWithoutFixtureRequestEvents(page: Page, prefix: string) {
  return new Proxy(page, {get(target, key) {
    if (key === 'on') return (event: string, listener: (...args: any[]) => void) => {
      if (event === 'request') return target.on('request', request => {
        if (!new URL(request.url()).pathname.startsWith(prefix)) listener(request);
      });
      return (target.on as any)(event, listener);
    };
    const member = Reflect.get(target, key, target);
    return typeof member === 'function' ? member.bind(target) : member;
  }});
}

test('finite fixture settling waits for page-side work before its request event arrives', async ({page}) => {
  const settle = await pendingFixtureReads(pageWithoutFixtureRequestEvents(page, '/fixture-settle'));
  await page.route('https://app.test/', route => route.fulfill({contentType: 'text/html', body: '<title>Finite fixture</title>'}));
  let release!: () => Promise<void>;
  let markStarted!: () => void;
  const requestStarted = new Promise<void>(resolve => {markStarted = resolve;});
  await page.route('https://app.test/fixture-settle', route => {
    release = () => route.fulfill({json: {done: true}});
    markStarted();
  });
  await page.goto('https://app.test/');
  await page.evaluate(() => {void fetch('/fixture-settle').then(response => response.json());});
  await requestStarted;
  let settled = false;
  const waiting = settle().then(() => {settled = true;});
  try {
    for (let turn = 0; turn < 20; turn++) {
      await page.evaluate(() => new Promise<void>(resolve => (window as any).fixtureTaskTurn(resolve)));
    }
    expect(settled).toBe(false);
  } finally {await release();}
  await waiting;
  expect(settled).toBe(true);
});

for (const [name, mode] of [
  ['waits through two quiet passes before a chained fetch', 'quiet'],
  ['restarts quiet passes after a completed chained fetch', 'total'],
] as const) test(`finite fixture settling ${name}`, async ({page}) => {
  const settle = await pendingFixtureReads(pageWithoutFixtureRequestEvents(page, '/fixture-chain-'));
  await page.route('https://app.test/', route => route.fulfill({contentType: 'text/html', body: '<title>Chained fixture</title>'}));
  let release: (() => Promise<void>) | undefined, markHeld!: () => void;
  const held = new Promise<void>(resolve => {markHeld = resolve;});
  await page.route('https://app.test/fixture-chain-*', route => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith('-1') || mode === 'total' && path.endsWith('-2')) return route.fulfill({json: {done: true}});
    release = () => route.fulfill({json: {done: true}});
    markHeld();
  });
  await page.goto('https://app.test/');
  await page.evaluate(mode => {
    const taskTurn = (window as any).fixtureTaskTurn, fixture = (window as any).finiteFixtureRequests;
    const read = (path: string) => {void fetch(path).then(response => response.json());};
    let quietTurns = 0;
    // Queue reply-handler work after the observer has captured an empty task-turn snapshot.
    (window as any).fixtureTaskTurn = (callback: () => void) => taskTurn(() => {
      const before = fixture.snapshot().pending;
      callback();
      if (!before && !fixture.snapshot().pending) {
        quietTurns++;
        if (mode === 'quiet' && quietTurns === 2) taskTurn(() => read('/fixture-chain-2'));
        if (mode === 'total' && quietTurns === 1) taskTurn(() => read('/fixture-chain-2'));
        if (mode === 'total' && quietTurns === 3) taskTurn(() => read('/fixture-chain-3'));
      }
    });
    read('/fixture-chain-1');
  }, mode);
  let settled = false;
  const waiting = settle().then(() => {settled = true;});
  const outcome = await Promise.race([held.then(() => 'request'), waiting.then(() => 'settled')]);
  try {
    expect(outcome).toBe('request');
    for (let turn = 0; turn < 20; turn++) {
      await page.evaluate(() => new Promise<void>(resolve => (window as any).fixtureTaskTurn(resolve)));
    }
    expect(settled).toBe(false);
  } finally {if (release) await release();}
  await waiting;
  expect(settled).toBe(true);
});

for (const [contentType, action] of [
  ['text/event-stream; charset=utf-8', 'cancel'],
  ['application/x-ndjson', 'cancel'],
  ['application/ndjson', 'cancel'],
  ['application/ndjson', 'body-cancel'],
  ['text/event-stream', 'read'],
  ['application/x-ndjson', 'text'],
] as const) test(`finite fixture stream ${contentType} tracks native ${action} without a clone`, async ({page}) => {
  const settle = await pendingFixtureReads(page);
  await page.addInitScript(() => {
    const clone = Response.prototype.clone;
    (window as any).fixtureCloneCalls = 0;
    Response.prototype.clone = function() {(window as any).fixtureCloneCalls++; return clone.call(this);};
  });
  await page.route('https://app.test/', route => route.fulfill({contentType: 'text/html', body: '<title>Stream fixture</title>'}));
  const body = contentType.startsWith('application/') ? '{"ready":true}\n' : 'data: {"ready":true}\n\n';
  await page.route('https://app.test/fixture-stream', route => route.fulfill({contentType, body}));
  const requests: import('@playwright/test').Request[] = [];
  page.on('request', request => {if (new URL(request.url()).pathname === '/fixture-stream') requests.push(request);});
  await page.goto('https://app.test/');
  const networkFinished = page.waitForEvent('requestfinished', {predicate: request => new URL(request.url()).pathname === '/fixture-stream'});
  await page.evaluate(() => {void fetch('/fixture-stream').then(response => {(window as any).fixtureStreamResponse = response;});});
  await networkFinished;
  await expect.poll(() => page.evaluate(() => !!(window as any).fixtureStreamResponse)).toBe(true);
  expect(requests).toHaveLength(1);
  expect(await page.evaluate(() => (window as any).fixtureCloneCalls)).toBe(0);
  let settled = false;
  const waiting = settle().then(() => {settled = true;});
  for (let turn = 0; turn < 20; turn++) {
    await page.evaluate(() => new Promise<void>(resolve => (window as any).fixtureTaskTurn(resolve)));
  }
  expect(settled).toBe(false); // Headers and network completion do not complete a stream reader.
  const result = await page.evaluate(async action => {
    const response = (window as any).fixtureStreamResponse as Response;
    if (action === 'text') return response.text();
    if (action === 'body-cancel') {await response.body!.cancel(); return 'cancelled';}
    const reader = response.body!.getReader();
    if (action === 'cancel') {await reader.cancel(); return 'cancelled';}
    const decoder = new TextDecoder();
    let text = '';
    for (;;) {const chunk = await reader.read(); if (chunk.done) break; text += decoder.decode(chunk.value, {stream: true});}
    return text + decoder.decode();
  }, action);
  expect(result).toBe(action === 'cancel' || action === 'body-cancel' ? 'cancelled' : body);
  await waiting;
  expect(settled).toBe(true);
  expect(await page.evaluate(() => (window as any).finiteFixtureRequests.snapshot())).toMatchObject({pending: 0, total: 1});
});

for (const action of ['release-and-reacquire', 'terminal-error'] as const)
test(`finite fixture stream preserves native ${action} while the body is held`, async ({page}) => {
  const settle = await pendingFixtureReads(pageWithoutFixtureRequestEvents(page, '/fixture-held-stream'));
  let response!: ServerResponse;
  const server = createServer((_request, reply) => {
    if (_request.url !== '/fixture-held-stream') {reply.end('<title>Held stream fixture</title>'); return;}
    response = reply;
    reply.writeHead(200, {'Content-Type': 'text/event-stream', 'Access-Control-Allow-Origin': '*'});
    reply.write('data: first\n\n');
  });
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve));
  const address = server.address();
  if (!address || typeof address === 'string') throw new Error('No private fixture server address.');
  try {
    await page.route('http://app.test/**', route => new URL(route.request().url()).pathname === '/fixture-held-stream'
      ? route.continue({url: `http://127.0.0.1:${address.port}/fixture-held-stream`})
      : route.fulfill({contentType: 'text/html', body: '<title>Held stream fixture</title>'}));
    await page.goto(`http://127.0.0.1:${address.port}/`);
    await page.evaluate(async action => {
      const response = await fetch('http://app.test/fixture-held-stream');
      const reader = response.body!.getReader();
      let first = '';
      while (first.length < 'data: first\n\n'.length) {
        const chunk = await reader.read();
        if (chunk.done) throw new Error('Held stream ended before its first event.');
        first += new TextDecoder().decode(chunk.value);
      }
      (window as any).fixtureFirstChunk = first;
      try {await response.text(); throw new Error('Locked body unexpectedly consumed.');}
      catch (error) {if (!(error instanceof TypeError)) throw error;}
      if (action === 'release-and-reacquire') {
        reader.releaseLock();
        // Acquire synchronously, before the old reader.closed rejection runs.
        (window as any).fixtureHeldReader = response.body!.getReader();
      } else (window as any).fixtureHeldReader = reader;
    }, action);
    let settled = false;
    const waiting = settle().then(() => {settled = true;});
    for (let turn = 0; turn < 20; turn++) {
      await page.evaluate(() => new Promise<void>(resolve => (window as any).fixtureTaskTurn(resolve)));
    }
    expect(await page.evaluate(() => (window as any).finiteFixtureRequests.snapshot().pending)).toBe(1);
    expect(settled).toBe(false);
    const read = page.evaluate(async () => {
      const reader = (window as any).fixtureHeldReader as ReadableStreamDefaultReader<Uint8Array>;
      let text = (window as any).fixtureFirstChunk as string;
      const decoder = new TextDecoder();
      try {
        for (;;) {const chunk = await reader.read(); if (chunk.done) break; text += decoder.decode(chunk.value, {stream: true});}
        return {text: text + decoder.decode(), error: false};
      } catch (error) {return {text, error: error instanceof TypeError};}
    });
    if (action === 'terminal-error') response.destroy();
    else response.end('data: last\n\n');
    expect(await read).toEqual(action === 'terminal-error'
      ? {text: 'data: first\n\n', error: true}
      : {text: 'data: first\n\ndata: last\n\n', error: false});
    await waiting;
    expect(await page.evaluate(() => (window as any).finiteFixtureRequests.snapshot())).toMatchObject({pending: 0, total: 1});
  } finally {
    server.closeAllConnections();
    await new Promise<void>((resolve, reject) => server.close(error => error ? reject(error) : resolve()));
  }
});
