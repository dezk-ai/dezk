// Exercise the actual UI handler with a slow admission and a virtual clock.
// This checks presentation behavior, not server authority or a browser boundary.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';

let now = 0, nextTimer = 0;
const timers = new Map(), elements = new Map();
for (const id of ['connect-desktop', 'release-desktop', 'desktop-frame', 'desktop-placeholder',
    'desktop-status', 'desktop-error', 'desktop-note', 'desktop-shortcuts']) {
    elements.set(id, {disabled: false, hidden: true, handlers: {},
        addEventListener(name, handler) { this.handlers[name] = handler; },
        querySelectorAll() { return []; }, removeAttribute(name) { delete this[name]; }});
}
const context = {
    document: {getElementById: id => elements.get(id), querySelector: () => ({value: 'synthetic-csrf'}),
        querySelectorAll: () => [], addEventListener() {}},
    window: {addEventListener() {}}, performance: {now: () => now},
    setTimeout(fn, delay) { const id = ++nextTimer; timers.set(id, {at: now + delay, fn}); return id; },
    clearTimeout(id) { timers.delete(id); },
    async fetch(path) {
        if (path === '/desktop/authorize') return {ok: true, json: async () => ({csrf: 'synthetic-csrf'})};
        assert.equal(path, '/desktop/api/ticket');
        // The server spends twelve seconds preparing the guest, then reports
        // five seconds still remaining. Preparation must not be subtracted twice.
        now += 12000;
        return {ok: true, json: async () => ({ready: true, expires_in: 5})};
    },
};
context.DOMException = DOMException;
const fetch = context.fetch;
context.fetch = async (...args) => ({headers: {get: () => 'application/json'}, ...(await fetch(...args))});
vm.runInNewContext(readFileSync(process.argv[2] || 'frontend/tests/harness/home.js', 'utf8'), context);
await elements.get('connect-desktop').handlers.click();
function advance(milliseconds) {
    now += milliseconds;
    for (const [id, timer] of [...timers]) {
        if (timer.at <= now) { timers.delete(id); timer.fn(); }
    }
}
advance(0);
assert.equal(elements.get('desktop-frame').hidden, false, 'Slow preparation must not immediately close an admitted desktop');
advance(4999);
assert.equal(elements.get('desktop-frame').hidden, false);
advance(1);
assert.equal(elements.get('desktop-frame').hidden, true);
assert.equal(elements.get('desktop-status').textContent, 'Session expired');
console.log('Slow-admission UI expiry passed.');
