import {test, expect} from '@playwright/test';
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
  const redirected = await withFetch(async () => ({status: 200, redirected: true, headers: new Headers()}) as Response,
    () => post('/desktop/authorize', 'csrf', {authorization: true}).catch(error => error));
  expect(redirected).toMatchObject({status: 401, signedOut: true});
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
