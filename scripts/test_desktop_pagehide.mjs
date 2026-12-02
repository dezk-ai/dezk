// Exercise the actual page lifecycle handler; keepalive dispatch is not a receipt.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

function deferred() {
    let resolve, reject;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return {promise, resolve, reject};
}
async function flush() { for (let i = 0; i < 20; i++) await Promise.resolve(); }
function fixture({token = 'bound-csrf', pendingTicket = false} = {}) {
    const elements = new Map(), handlers = {}, calls = [], timeouts = [];
    const released = deferred(), ticket = deferred();
    for (const id of ['connect-desktop', 'watch-bot', 'desktop-frame', 'desktop-placeholder',
        'desktop-status', 'desktop-error', 'desktop-note', 'desktop-shortcuts']) {
        elements.set(id, {disabled: false, hidden: true, handlers: {},
            addEventListener(name, fn) {
                const previous = this.handlers[name];
                this.handlers[name] = previous
                    ? (...args) => Promise.all([previous(...args), fn(...args)])
                    : fn;
            },
            querySelectorAll() { return []; }, removeAttribute(name) { delete this[name]; }});
    }
    const signal = {};
    const ok = data => ({ok: true, json: async () => data});
    const context = {
        document: {getElementById: id => elements.get(id), querySelector: () => ({value: 'unbound-page-csrf'}),
            querySelectorAll: () => [], addEventListener() {}},
        window: {addEventListener(name, fn) { handlers[name] = fn; },
            dispatchEvent(event) { handlers[event.type]?.(event); return true; }}, performance: {now: () => 0},
        setTimeout() { return 1; }, clearTimeout() {},
        AbortSignal: {timeout(ms) { timeouts.push(ms); return signal; }},
        async fetch(path, options) {
            calls.push({path, options});
            if (path === '/desktop/authorize') return ok({csrf: token});
            if (path === '/desktop/api/ticket') return pendingTicket ? ticket.promise : ok({expires_in: 30});
            if (path === '/desktop/api/watch') return ok({state: 'idle', generation: null, run: null});
            assert.equal(path, '/desktop/api/release');
            return released.promise;
        },
    };
    context.DOMException = DOMException;
    context.CustomEvent = CustomEvent;
    context.Event = Event;
    const fetch = context.fetch;
    context.fetch = async (...args) => ({headers: {get: () => 'application/json'}, ...(await fetch(...args))});
    const include = readFileSync('tenancy/templates/tenancy/chat_assets.html', 'utf8');
    const bundle = include.match(/chat-assets\/([^']+)/)[1];
    // The desktop controller lives in the bundle (ADR 0084 standalone entry).
    context.window.PlatformChatView = vm.runInNewContext(
        readFileSync('tenancy/static/tenancy/chat-assets/' + bundle, 'utf8') + ';PlatformChatView', context);
    vm.runInNewContext(readFileSync('frontend/tests/harness/home.js', 'utf8'), context);
    return {elements, handlers, calls, timeouts, released, ticket, signal, ok,
        connect: () => elements.get('connect-desktop').handlers.click()};
}
const empty = fixture();
await empty.handlers.pagehide();
assert.equal(empty.calls.filter(call => call.path === '/desktop/api/release').length, 0,
    'Page CSRF alone is not bound desktop authority');

const closing = fixture();
await closing.connect();
await closing.handlers.pagehide();
await closing.handlers.pagehide();
const releases = closing.calls.filter(call => call.path === '/desktop/api/release');
assert.equal(releases.length, 1);
const request = releases[0].options;
assert.deepEqual(Object.keys(request).sort(), ['body', 'credentials', 'headers', 'keepalive', 'method', 'signal']);
assert.equal(request.method, 'POST');
assert.equal(request.body, '{}');
assert.equal(request.credentials, 'same-origin');
// X-Client-Version names the loaded bundle and grants nothing (ADR 0084).
assert.deepEqual(JSON.parse(JSON.stringify(request.headers)), {'Content-Type': 'application/json', 'X-CSRFToken': 'bound-csrf', 'X-Client-Version': 'development'});
assert.equal(request.keepalive, true);
assert.equal(request.signal, closing.signal);
assert.deepEqual(closing.timeouts, [2000]);
assert.equal(closing.elements.get('desktop-frame').hidden, true);
assert.equal(closing.elements.get('desktop-status').textContent, 'Release not confirmed');
assert.equal(closing.calls.filter(call => call.path === '/desktop/api/ticket').length, 1);
closing.released.resolve(closing.ok({}));
await flush();
assert.equal(closing.elements.get('desktop-status').textContent, 'Release not confirmed');
closing.handlers.pageshow({persisted: true});
assert.equal(closing.elements.get('desktop-frame').hidden, true);
assert.equal(closing.calls.filter(call => call.path === '/desktop/api/ticket').length, 1);
await closing.handlers.pagehide();
assert.equal(closing.calls.filter(call => call.path === '/desktop/api/release').length, 1);

const pending = fixture({pendingTicket: true});
const connecting = pending.connect();
await flush();
await pending.handlers.pagehide();
pending.ticket.resolve(pending.ok({expires_in: 30}));
await connecting;
assert.equal(pending.elements.get('desktop-frame').hidden, true, 'Late old ticket cannot open a successor frame');
pending.released.reject(new Error('network failure'));
await flush();

const oversized = fixture({token: 'x'.repeat(257)});
await oversized.connect();
await oversized.handlers.pagehide();
assert.equal(oversized.calls.filter(call => call.path === '/desktop/api/release').length, 0);
assert.equal(oversized.elements.get('desktop-frame').hidden, true);
console.log('Best-effort authenticated pagehide release passed.');
