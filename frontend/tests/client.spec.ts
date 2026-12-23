import {test, expect} from '@playwright/test';
import {clearSharedChatToken, getSharedChatToken, rejectSharedChatToken, sharedChatAuthorize} from '../src/chat-token';
import {post, retry, singleFlight} from '../src/client';

// Shared connection helpers in Node, with a synthetic fetch. These check the
// request shape and retry policy; they are not an authorization boundary.
async function withFetch<T>(fake: typeof fetch, body: () => Promise<T>) {
  const original = globalThis.fetch;
  globalThis.fetch = fake;
  try { return await body(); } finally { globalThis.fetch = original; }
}

test('chat and desktop authorizations coalesce independently and retain their own tokens', async () => {
  let chats = 0, desktops = 0;
  const chat = singleFlight(async () => { chats++; return 'chat-token'; });
  const desktop = singleFlight(async () => { desktops++; return 'desktop-token'; });
  expect(await Promise.all([chat(), desktop(), chat(), desktop()]))
    .toEqual(['chat-token', 'desktop-token', 'chat-token', 'desktop-token']);
  expect([chats, desktops]).toEqual([1, 1]);
  await chat();
  expect(chats).toBe(2);
});

test('failed authorization does not poison a later attempt', async () => {
  let calls = 0;
  const authorize = singleFlight(async () => {
    if (++calls === 1) throw new Error('unavailable');
    return 'new-token';
  });
  await expect(authorize()).rejects.toThrow('unavailable');
  expect(await authorize()).toBe('new-token');
});

test('requests carry only their supplied token and are never implicitly replayed', async () => {
  const calls: {url: string; options: RequestInit}[] = [];
  const error = await withFetch(async (url, options) => {
    calls.push({url: String(url), options: options!});
    return new Response('{}', {status: 503, headers: {'Content-Type': 'application/json'}});
  }, () => post('/chat/api/submit', 'chat-token', {body: {request: 'original'}}).catch(error => error));
  expect(error).toMatchObject({status: 503});
  expect(calls.filter(call => call.url === '/chat/api/submit')).toHaveLength(1);
  expect(calls.filter(call => call.url === '/api/service-health')).toHaveLength(1);
  expect((calls[0].options.headers as Record<string, string>)['X-CSRFToken']).toBe('chat-token');
  expect(JSON.parse(calls[0].options.body as string)).toEqual({request: 'original'});
  expect(calls[0].options.credentials).toBe('same-origin');
});

test('sign-in redirects end authorization; server error pages remain transient', async () => {
  const unavailable = await withFetch(async () => new Response('<html>unavailable</html>', {status: 503}),
    () => post('/chat/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(unavailable).toMatchObject({status: 503, signedOut: false});
  const rateLimited = await withFetch(async () => new Response('Too many parallel requests.', {status: 429, headers: {'Content-Type': 'text/plain'}}),
    () => post('/chat/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(rateLimited).toMatchObject({status: 429, signedOut: false});
  const csrfRefused = await withFetch(async () => new Response('This page is out of date.', {status: 403, headers: {'Content-Type': 'text/plain'}}),
    () => post('/chat/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(csrfRefused).toMatchObject({status: 403, signedOut: false});
  const htmlLogin = await withFetch(async () => new Response('<html>login</html>', {status: 200, headers: {'Content-Type': 'text/html'}}),
    () => post('/chat/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(htmlLogin).toMatchObject({status: 401, signedOut: true});
  const redirected = await withFetch(async () => ({status: 200, redirected: true, headers: new Headers()}) as Response,
    () => post('/desktop/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(redirected).toMatchObject({status: 401, signedOut: true});
});

test('sharedChatAuthorize coalesces concurrent calls and never returns a token from before a refusal or a sign-out', async () => {
  clearSharedChatToken();
  let calls = 0;
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const load = () => {
    const n = ++calls;
    return gate.then(() => ({csrf: `token-${n}`, scope: 'scope-a'}));
  };
  const first = sharedChatAuthorize(load);
  const second = sharedChatAuthorize(load);
  await Promise.resolve();
  expect(calls).toBe(1);
  release();
  expect(await Promise.all([first, second])).toEqual([
    {csrf: 'token-1', scope: 'scope-a'},
    {csrf: 'token-1', scope: 'scope-a'},
  ]);
  expect(getSharedChatToken()).toBe('token-1');
  clearSharedChatToken();
  expect(getSharedChatToken()).toBe('');
  const third = await sharedChatAuthorize(async () => ({csrf: `token-${++calls}`}));
  expect(third).toEqual({csrf: 'token-2'});
  expect(getSharedChatToken()).toBe('token-2');

  // The server refuses token-2 while an authorization that started before the refusal is still in flight.
  const releases: ((token: string) => void)[] = [];
  const held = () => new Promise<{csrf: string}>(resolve => { releases.push(csrf => resolve({csrf})); });
  const started = async (count: number) => { await expect.poll(() => releases.length).toBe(count); };
  const early = sharedChatAuthorize(held);
  await started(1);
  rejectSharedChatToken('token-2');
  const fresh = sharedChatAuthorize(held);
  await started(2);
  releases[1]('fresh');
  expect(await fresh).toEqual({csrf: 'fresh'});
  releases[0]('old');
  await started(3); // The early caller asks again; it does not get the old token.
  expect(getSharedChatToken()).toBe('fresh');
  // A late refusal of the replaced token does not disturb the authorization in flight.
  rejectSharedChatToken('token-2');
  releases[2]('newest');
  expect(await early).toEqual({csrf: 'newest'});
  expect(getSharedChatToken()).toBe('newest');

  // An authorization that fails after a refusal joins the newer one; its failure goes to no one.
  let failOld!: () => void;
  const failing = sharedChatAuthorize(() => new Promise((_, reject) => { failOld = () => reject(new Error('busy')); }));
  await expect.poll(() => typeof failOld).toBe('function');
  rejectSharedChatToken('newest');
  const replacement = sharedChatAuthorize(held);
  await started(4);
  failOld();
  releases[3]('replacement');
  expect(await Promise.all([failing, replacement])).toEqual([{csrf: 'replacement'}, {csrf: 'replacement'}]);

  // A sign-out ends the authorization in flight, and its token goes to no one.
  const ended = sharedChatAuthorize(held).catch(error => error);
  await started(5);
  clearSharedChatToken();
  releases[4]('signed-out');
  expect(await ended).toMatchObject({name: 'AbortError'});
  expect(getSharedChatToken()).toBe('');
});

test('only caller-selected failures retry and the retry count is bounded', async () => {
  let calls = 0;
  const busy = await retry(async () => { calls++; throw Object.assign(new Error('busy'), {status: 503}); }, {
    delay: (error, attempt) => error.status === 503 && attempt < 2 ? 0 : null,
  }).catch(error => error);
  expect(busy).toMatchObject({status: 503});
  expect(calls).toBe(3);
  calls = 0;
  const signedOut = await retry(async () => { calls++; throw Object.assign(new Error('signed out'), {status: 401}); }, {
    delay: error => error.status === 503 ? 0 : null,
  }).catch(error => error);
  expect(signedOut).toMatchObject({status: 401});
  expect(calls).toBe(1);
});

test('a retired connection never retries after its pending delay', async () => {
  let active = true, calls = 0;
  const ended = await retry(async () => { calls++; throw new Error('busy'); }, {
    active: () => active,
    delay: () => { setTimeout(() => { active = false; }, 0); return 0; },
  }).catch(error => error);
  expect(ended).toMatchObject({name: 'AbortError'});
  expect(calls).toBe(1);
});
