/* Visible alerts on this device (ADR 0097). The page asks for permission only
 * after the member's click, registers the push-only service worker, and sends
 * the browser's subscription with a random device identifier. The owner is the
 * session's on the server; nothing here grants access. */
import {registeredEntries} from './slots';
import {post} from './client';

const DEVICE_KEY = 'ap.alert-device';

export function alertsSupported() {
  return typeof window !== 'undefined' && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
}

function device() {
  let value: string | null = null;
  try { value = localStorage.getItem(DEVICE_KEY); } catch (_) { value = null; }
  if (!value || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value)) {
    value = crypto.randomUUID();
    try { localStorage.setItem(DEVICE_KEY, value); } catch (_) { /* a private window keeps no device */ }
  }
  return value;
}

function key(text: string) {
  const padded = text.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - text.length % 4) % 4);
  return Uint8Array.from(atob(padded), character => character.charCodeAt(0));
}

async function register(subscription: PushSubscription, csrf: string) {
  const value = subscription.toJSON();
  await post('/api/alerts/subscribe', csrf, {body: {device: device(), subscription: {
    endpoint: value.endpoint, keys: {p256dh: value.keys?.p256dh, auth: value.keys?.auth}}}});
}

async function current() {
  const registration = await navigator.serviceWorker.getRegistration('/');
  return registration ? registration.pushManager.getSubscription() : null;
}

/** Whether this device receives alerts now. */
export async function alertsEnabled() {
  if (!alertsSupported() || Notification.permission !== 'granted') return false;
  return !!(await current());
}

/** Turn alerts on after the member's click; returns a message for the page. */
export async function enableAlerts(csrf: string) {
  if (!alertsSupported()) return 'This browser cannot show alerts. On iPhone, add the app to the Home Screen first.';
  const permission = await Notification.requestPermission();
  if (permission !== 'granted') return 'Alerts are blocked for this site. Allow notifications in the browser settings to turn them on.';
  const registration = await navigator.serviceWorker.register('/sw.js', {scope: '/'});
  await navigator.serviceWorker.ready;
  const response = await fetch('/api/alerts/key', {credentials: 'same-origin', headers: {Accept: 'application/json'}});
  if (!response.ok) return 'Alerts are unavailable right now.';
  const {public_key: publicKey} = await response.json();
  const subscription = await registration.pushManager.getSubscription()
    || await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key(publicKey)});
  await register(subscription, csrf);
  return '';
}

/** Turn alerts off on this device. */
export async function disableAlerts(csrf: string) {
  const subscription = alertsSupported() ? await current() : null;
  await subscription?.unsubscribe();
  await post('/api/alerts/unsubscribe', csrf, {body: {device: device()}});
}

/** Renew this device's registration on each load while alerts stay on. */
export async function renewAlerts(csrf: string) {
  if (!alertsSupported() || Notification.permission !== 'granted') return;
  const subscription = await current();
  if (subscription) await register(subscription, csrf);
}

/** The route an alert link opens, resolved for the session's member; null otherwise.
 * A bot-requested alert opens its full content in Alerts, a turn
 * opens its conversation, and an expired connection opens Connections. */
export async function resolveAlert(search: string) {
  const id = new URLSearchParams(search).get('alert');
  if (!id || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)) return null;
  try {
    const response = await fetch(`/api/alerts/${id}`, {credentials: 'same-origin', headers: {Accept: 'application/json'}});
    if (!response.ok) return null;
    const value = await response.json();
    if (value.kind === 'reconnect-required') return 'drawer=connectors';
    if (value.kind === 'bot-requested') return 'drawer=alerts';
    // An assistant routine's alert opens Alerts, where it links to the routine. docs/editions.md: so does a
    // kind of an extension (the identifier of its `alert.kind` entry); the name grants nothing.
    if (value.kind === 'admin-routine' || value.kind === 'sign-in-policy'
      || registeredEntries('alert.kind').some(entry => entry.id === value.kind)) return 'drawer=alerts';
    return typeof value.conversation === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value.conversation)
      ? 'conversation=' + value.conversation : null;
  } catch (_) { return null; }
}
