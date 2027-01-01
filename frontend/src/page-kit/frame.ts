/* ADR 0224: the page frame's bootstrap. The frame is a fixed platform document
 * with an opaque origin and no network. It says it is ready, takes one message
 * from its parent with the compiled module, the data and the colour tokens,
 * imports the module from a blob: URL of its own origin, and renders it. The
 * bootstrap is a classic script, and the runtime that a page imports also comes
 * from blob: URLs, so no script of this frame needs a CORS header. It
 * sends the parent only its height, a short failure message, that it tried to
 * leave, and (page-kit's Link) an address that it asks the member to open. */
/// <reference types="vite/client" />
import {Component, createElement, type ErrorInfo, type ReactNode} from 'react';
import {createRoot} from 'react-dom/client';
import {parse} from 'es-module-lexer/minimal/js';
import * as pageKit from './index';
import * as react from './react';
import * as jsxRuntime from './jsx-runtime';
import './page-kit.css';

const MESSAGE_LIMIT = 300;
const SNAPSHOT_LIMIT = 4 * 1024 * 1024;
const CSS_SNAPSHOT_LIMIT = 512 * 1024;
const TOKENS = /^--pk-[a-z0-9-]{1,32}$/;
const parent = window.parent;
let started = false;

function fail(message: string) {
  parent.postMessage({type: 'page-failed', message: String(message).slice(0, MESSAGE_LIMIT)}, '*');
}

class Boundary extends Component<{children: ReactNode}, {failed: boolean}> {
  state = {failed: false};
  static getDerivedStateFromError() { return {failed: true}; }
  componentDidCatch(error: Error, _info: ErrorInfo) { fail(error?.message || 'The page stopped with an error.'); }
  render() { return this.state.failed ? null : this.props.children; }
}

const applied = new Set<string>();

function theme(tokens: unknown, scheme: unknown) {
  const next = new Set<string>();
  if (tokens && typeof tokens === 'object') {
    for (const [name, value] of Object.entries(tokens as Record<string, unknown>)) {
      if (TOKENS.test(name) && typeof value === 'string' && value.length <= 200 && !/[;{}<>]/.test(value)) {
        document.documentElement.style.setProperty(name, value);
        next.add(name);
      }
    }
  }
  for (const name of applied) {
    if (!next.has(name)) document.documentElement.style.removeProperty(name);
  }
  applied.clear();
  for (const name of next) applied.add(name);
  document.documentElement.style.colorScheme = scheme === 'light' ? 'light' : 'dark';
}

/* What a page imports, by its import name. A blob: module of each one exports the same instance to the page. */
const RUNTIME: Record<string, Record<string, unknown>> = {'react': react, 'react/jsx-runtime': jsxRuntime, 'page-kit': pageKit};
const SHARED = '__pageRuntime';
Object.defineProperty(window, SHARED, {value: RUNTIME});
const runtimeUrls = new Map<string, string>();

const blobUrl = (code: string) => URL.createObjectURL(new Blob([code], {type: 'text/javascript'}));

function runtimeUrl(name: string) {
  let url = runtimeUrls.get(name);
  if (!url) {
    const named = Object.keys(RUNTIME[name]).filter(key => key !== 'default');
    url = blobUrl(`const runtime = window.${SHARED}[${JSON.stringify(name)}];\nexport const {${named.join(', ')}} = runtime;\n`
      + ('default' in RUNTIME[name] ? 'export default runtime.default;\n' : ''));
    runtimeUrls.set(name, url);
  }
  return url;
}

/** The module with each runtime import name replaced by its blob: address. The rest of the text stays as it is. */
function linked(module: string) {
  let imports;
  // The browser reports a module that does not parse, with its own message.
  try { [imports] = parse(module); } catch { return module; }
  let text = '', from = 0;
  for (const {n: name, s: start, e: end, d: dynamic} of imports) {
    if (name === undefined || !Object.hasOwn(RUNTIME, name)) continue;
    const url = runtimeUrl(name);
    text += module.slice(from, start) + (dynamic > -1 ? JSON.stringify(url) : url);
    from = end;
  }
  return text + module.slice(from);
}

async function start(module: string, data: unknown, copyAllowed: boolean) {
  const url = blobUrl(linked(module));
  let page: {default?: unknown};
  try { page = await import(/* @vite-ignore */ url); }
  finally { URL.revokeObjectURL(url); }
  if (typeof page.default !== 'function') throw new Error('The page module has no default component.');
  createRoot(document.getElementById('page')!).render(
    createElement(Boundary, null, createElement(pageKit.__PageRoot, {data, copyAllowed}, createElement(page.default as () => ReactNode))));
}

/* ADR 0224: no browser control stops a frame from navigating itself, and a
 * destination that answers 204 leaves this document in place with no new load.
 * `beforeunload` fires when a navigation starts, so the frame tells the chat page,
 * which removes it; requests that leave first are the record's stated residual.
 * ICE requests do not pass connect-src, so the WebRTC constructors go before the
 * page runs. */
window.addEventListener('beforeunload', () => parent.postMessage({type: 'page-left'}, '*'));
for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel', 'RTCSessionDescription', 'RTCIceCandidate']) {
  try { delete (window as unknown as Record<string, unknown>)[name]; } catch { /* a missing name is fine */ }
  try { Object.defineProperty(window, name, {value: undefined, configurable: false, writable: false}); } catch { /* already gone */ }
}

window.addEventListener('message', event => {
  if (event.source !== parent) return;
  if (started) {
    if (event.data?.type === 'page-theme') theme(event.data.tokens, event.data.scheme);
    else if (event.data?.type === 'page-copy-result' && typeof event.data.href === 'string') {
      pageKit.__notifyLinkCopied(event.data.href, Boolean(event.data.ok));
    }
    else if (event.data?.type === 'page-print-request' && typeof event.data.id === 'string' && event.data.id.length <= 64) {
      const main = document.getElementById('page');
      const html = main ? main.innerHTML : '';
      const title = (main?.querySelector('h1')?.textContent || '').trim().slice(0, 200);
      let css = '';
      let cssTruncated = false;
      for (const styleEl of document.querySelectorAll('style')) {
        if (styleEl.hasAttribute('data-vite-dev-id')) continue;
        const text = styleEl.textContent || '';
        if (!text) continue;
        if (css.length + text.length + 1 > CSS_SNAPSHOT_LIMIT) { cssTruncated = true; break; }
        css += (css ? '\n' : '') + text;
      }
      if (html.length <= SNAPSHOT_LIMIT && !cssTruncated) {
        parent.postMessage({type: 'page-print-snapshot', id: event.data.id, html, css, title}, '*');
      } else {
        parent.postMessage({type: 'page-print-snapshot', id: event.data.id, html: '', css: '', title, truncated: true}, '*');
      }
    }
    return;
  }
  // The chat asks again when its listener came after this frame's first ready.
  if (event.data?.type === 'page-ping') { parent.postMessage({type: 'page-ready'}, '*'); return; }
  if (event.data?.type !== 'page-init') return;
  const {module, data, tokens, scheme, copyAllowed} = event.data;
  if (typeof module !== 'string' || !data || typeof data !== 'object' || Array.isArray(data)) return;
  started = true;
  theme(tokens, scheme);
  start(module, data, copyAllowed !== false).catch(error => fail(error?.message || 'The page could not start.'));
});
const EXTENSION_ORIGIN = /(?:chrome|moz|safari|safari-web|edge)-extension:\/\//i;
function topStackFrame(stack: string): string {
  for (const line of stack.split('\n')) {
    const trimmed = line.trim();
    if (trimmed.startsWith('at ') || /@.*:\d+:\d+$/.test(trimmed)) return trimmed;
  }
  return '';
}
function isExtensionError(filename: unknown, reason: unknown): boolean {
  if (typeof filename === 'string' && EXTENSION_ORIGIN.test(filename)) return true;
  if (reason && typeof reason === 'object') {
    const err = reason as {stack?: unknown; fileName?: unknown};
    if (typeof err.fileName === 'string' && EXTENSION_ORIGIN.test(err.fileName)) return true;
    if (typeof err.stack === 'string' && EXTENSION_ORIGIN.test(topStackFrame(err.stack))) return true;
  }
  return false;
}

window.addEventListener('error', event => {
  if (isExtensionError(event.filename, event.error)) return;
  fail(event.message || 'The page stopped with an error.');
});
window.addEventListener('unhandledrejection', event => {
  if (isExtensionError('', event.reason)) return;
  fail((event.reason as Error)?.message || 'The page stopped with an error.');
});

let reported = 0;
new ResizeObserver(() => {
  const height = Math.ceil(document.documentElement.scrollHeight);
  if (height !== reported) { reported = height; parent.postMessage({type: 'page-height', height}, '*'); }
}).observe(document.documentElement);
parent.postMessage({type: 'page-ready'}, '*');
