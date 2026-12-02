// Run the real UI handler with a virtual clock; server decisions remain authority.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

async function scenario({readyAt = Infinity, pending = true, status = 503, cancelAt = Infinity} = {}) {
    let now = 0, nextTimer = 0, finished = false;
    const timers = new Map(), elements = new Map(), attempts = [], handlers = {};
    for (const id of ['connect-desktop', 'watch-bot', 'desktop-frame', 'desktop-placeholder',
        'desktop-status', 'desktop-error', 'desktop-note', 'desktop-shortcuts']) {
        elements.set(id, {disabled: false, hidden: true, handlers: {},
            addEventListener(name, handler) {
                const previous = this.handlers[name];
                this.handlers[name] = previous
                    ? (...args) => Promise.all([previous(...args), handler(...args)])
                    : handler;
            },
            querySelectorAll() { return []; }, removeAttribute(name) { delete this[name]; }});
    }
    const context = {
        document: {getElementById: id => elements.get(id), querySelector: () => ({value: 'fixture'}),
            querySelectorAll: () => [], addEventListener() {}},
        window: {addEventListener(name, handler) { handlers[name] = handler; },
            dispatchEvent(event) { handlers[event.type]?.(event); return true; }}, performance: {now: () => now},
        setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, {at: now + delay, fn}); return id; },
        clearTimeout(id) { timers.delete(id); },
        async fetch(path) {
            if (path === '/desktop/authorize') return {ok: true, json: async () => ({csrf: 'fixture', eligibility_pending: pending})};
            if (path === '/desktop/api/release') return {ok: true, json: async () => ({})};
            if (path === '/desktop/api/watch') return {ok: true, json: async () => ({state: 'idle', generation: null, run: null})};
            assert.equal(path, '/desktop/api/ticket');
            attempts.push(now);
            return {ok: now >= readyAt, status,
                json: async () => now >= readyAt ? ({expires_in: 30}) : ({error: 'Waiting'})};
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
    const task = elements.get('connect-desktop').handlers.click().finally(() => {finished = true;});
    let cancelled = false;
    for (let step = 0; step < 1000 && !finished; step++) {
        for (let micro = 0; micro < 20; micro++) await Promise.resolve();
        if (finished) break;
        assert.ok(timers.size);
        const [id, timer] = [...timers].sort((a, b) => a[1].at-b[1].at)[0];
        now = timer.at;
        if (!cancelled && now >= cancelAt) {
            cancelled = true;
            await handlers.pagehide();
        }
        timers.delete(id); timer.fn();
    }
    assert.ok(finished, 'Admission polling must terminate');
    await task;
    return {now, attempts, frame: elements.get('desktop-frame'), status: elements.get('desktop-status')};
}
const ready = await scenario({readyAt: 31251});
assert.equal(ready.attempts.at(-1), 31500);
assert.equal(ready.frame.hidden, false);
assert.ok(ready.attempts.every((t, i) => i === 0 || t-ready.attempts[i-1] >= 250));
const denied = await scenario();
assert.equal(denied.now, 60000);
assert.equal(denied.attempts.length, 240);
assert.equal(denied.frame.hidden, true);
for (const options of [{pending: false}, {status: 401}, {status: 500}]) {
    const result = await scenario(options);
    assert.equal(result.attempts.length, 1);
    assert.equal(result.frame.hidden, true);
}
const cancelled = await scenario({readyAt: 500, cancelAt: 250});
assert.equal(cancelled.frame.hidden, true);
assert.equal(cancelled.attempts.length, 1);
console.log('Bounded desktop admission polling passed.');
