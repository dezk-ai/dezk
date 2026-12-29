/* The installed application's service worker (ADR 0097).
 * It handles push and notificationclick only, and tells open pages that alerts
 * changed. It has no fetch handler and caches nothing, so it never sits in the
 * chat, stream, desktop or form path.
 * An alert shows fixed text for its kind and opens /?alert=<event>; the page
 * then resolves the event through the authenticated control plane.
 * An extension may add the texts of its own kinds after this file (``service_worker`` of the web registry). */
const TEXT = {
    'turn-finished': 'Your agent finished a reply.',
    'turn-failed': 'An agent turn could not finish.',
    'clarification-required': 'An agent has a question for you.',
    'reconnect-required': 'Reconnect a connection so your agents can keep working.',
    'bot-requested': 'Your agent sent you an alert.',
    'turn-paused': 'A scheduled run paused at its limits. Open the conversation to continue it.',
    'routine-paused': 'A routine that posts to a room is paused until you approve it again.',
    'routine-ended': 'A routine ended because its room was deleted.',
    'write-approval': 'An agent is waiting for your approval.',
    'write-approval-expired': 'A request expired before you approved it. Nothing was sent.',
    'admin-routine': 'An Admin assistant routine finished.',
    'sign-in-policy': 'Your company sign-in rule changed.',
};
const EVENT = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
// Open pages re-read their alert history; the message names no event or text.
async function tell() {
    const windows = await self.clients.matchAll({type: 'window'});
    for (const client of windows) client.postMessage({type: 'alerts-changed'});
}
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('push', event => {
    let data = {};
    try { data = event.data ? event.data.json() : {}; } catch (_) { data = {}; }
    const kind = typeof data?.kind === 'string' && Object.hasOwn(TEXT, data.kind) ? data.kind : null;
    const id = typeof data?.event === 'string' && EVENT.test(data.event) ? data.event : null;
    event.waitUntil(Promise.all([self.registration.showNotification('Dezk', {
        body: kind ? TEXT[kind] : 'Something changed in your workspace.',
        tag: id || 'agent-platform', data: {event: id}, icon: '/static/tenancy/icon-192.png',
        actions: [{action: 'open', title: 'Open'}, {action: 'dismiss', title: 'Dismiss'}],
    }), tell()]));
});
self.addEventListener('notificationclick', event => {
    event.notification.close();
    if (event.action === 'dismiss') return;
    const id = event.notification.data?.event;
    const url = new URL(id && EVENT.test(id) ? '/?alert=' + id : '/', self.location.origin).href;
    event.waitUntil((async () => {
        const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
        const open = windows.find(client => new URL(client.url).origin === self.location.origin);
        if (open) {
            await open.focus();
            if ('navigate' in open) { try { await open.navigate(url); return; } catch (_) { /* uncontrolled */ } }
        }
        await self.clients.openWindow(url);
    })());
});
