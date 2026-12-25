/// <reference types="vite/client" />
/* ADR 0224: sanitize and print an interactive page snapshot cleanly across pages.
 * Keeps the iframe sandboxed with allow-scripts only (no allow-modals or allow-same-origin),
 * strips active content with closed HTML/SVG allowlists via DOMParser, and applies light
 * editorial print tokens so exports from Dark mode stay sharp and high-contrast. */
import pageKitCss from './page-kit/page-kit.css?inline';

const PRINT_ROOT_ID = 'dezk-page-print-root';
const PRINT_STYLE_ID = 'dezk-page-print-style';
const SVG_NS = 'http://www.w3.org/2000/svg';
const MAX_DEPTH = 48;
const MAX_NODES = 25_000;
const ID_PATTERN = /^[A-Za-z0-9_.:«»-]{1,128}$/;
const DATA_IMAGE = /^data:image\/(png|jpeg|gif|webp|avif);base64,[A-Za-z0-9+/=]+$/;
const LOCAL_URL = /^url\(\s*#([A-Za-z0-9_.:«»-]{1,128})\s*\)$/;
const UNSAFE_STYLE_VALUE = /url\s*\(|image-set\s*\(|-webkit-image-set\s*\(|cross-fade\s*\(|element\s*\(|paint\s*\(|src\s*\(|expression\s*\(|@import|javascript:|behavior\s*:|-moz-binding|["'<>{}]/i;

const BLOCKED_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'textarea', 'select', 'option',
  'noscript', 'template', 'foreignobject',
]);

const HTML_TAGS = new Set([
  'main', 'section', 'article', 'header', 'footer', 'nav', 'aside', 'div', 'span', 'p',
  'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'dl', 'dt', 'dd',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'th', 'td', 'caption', 'colgroup', 'col',
  'figure', 'figcaption', 'blockquote', 'pre', 'code', 'strong', 'b', 'em', 'i', 'small',
  'sub', 'sup', 'mark', 'br', 'hr', 'time', 'abbr', 'kbd', 'a', 'button', 'label',
  'details', 'summary', 'img',
]);

const SVG_TAGS: Record<string, string> = {
  svg: 'svg', g: 'g', path: 'path', rect: 'rect', circle: 'circle', ellipse: 'ellipse',
  line: 'line', polyline: 'polyline', polygon: 'polygon', text: 'text', tspan: 'tspan',
  defs: 'defs', marker: 'marker', clippath: 'clipPath', lineargradient: 'linearGradient',
  radialgradient: 'radialGradient', stop: 'stop', title: 'title', desc: 'desc',
};

const HTML_ATTRS = new Set([
  'class', 'colspan', 'rowspan', 'scope', 'aria-selected', 'aria-pressed', 'aria-label',
  'role', 'open', 'datetime', 'title',
]);

const SVG_ATTRS: Record<string, string> = {
  viewbox: 'viewBox', width: 'width', height: 'height', x: 'x', y: 'y',
  x1: 'x1', y1: 'y1', x2: 'x2', y2: 'y2', cx: 'cx', cy: 'cy', r: 'r', rx: 'rx', ry: 'ry',
  dx: 'dx', dy: 'dy', d: 'd', points: 'points', transform: 'transform',
  fill: 'fill', 'fill-opacity': 'fill-opacity', 'fill-rule': 'fill-rule',
  stroke: 'stroke', 'stroke-width': 'stroke-width', 'stroke-dasharray': 'stroke-dasharray',
  'stroke-linecap': 'stroke-linecap', 'stroke-linejoin': 'stroke-linejoin', 'stroke-opacity': 'stroke-opacity',
  opacity: 'opacity', 'text-anchor': 'text-anchor', 'dominant-baseline': 'dominant-baseline',
  'font-size': 'font-size', 'font-weight': 'font-weight', 'font-family': 'font-family',
  'marker-end': 'marker-end', 'marker-start': 'marker-start',
  markerwidth: 'markerWidth', markerheight: 'markerHeight', refx: 'refX', refy: 'refY', orient: 'orient',
  class: 'class', 'clip-path': 'clip-path', offset: 'offset', 'stop-color': 'stop-color',
  'stop-opacity': 'stop-opacity', preserveaspectratio: 'preserveAspectRatio',
  gradientunits: 'gradientUnits', gradienttransform: 'gradientTransform',
  clippathunits: 'clipPathUnits', 'aria-label': 'aria-label', role: 'role',
};

const URL_REF_ATTRS = new Set(['marker-end', 'marker-start', 'clip-path', 'fill', 'stroke']);

const SAFE_STYLE_PROPS = new Set([
  'align-content', 'align-items', 'align-self', 'background-color',
  'border', 'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-color', 'border-radius', 'border-style', 'border-width',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'box-shadow',
  'color', 'column-gap', 'display', 'fill', 'fill-opacity',
  'flex', 'flex-basis', 'flex-direction', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-wrap',
  'font-family', 'font-size', 'font-style', 'font-variant-numeric', 'font-weight',
  'gap', 'grid-column', 'grid-column-start', 'grid-column-end', 'grid-row', 'grid-row-start', 'grid-row-end',
  'grid-template-columns', 'grid-template-rows',
  'height', 'justify-content', 'justify-items', 'justify-self', 'letter-spacing', 'line-height',
  'list-style', 'list-style-type', 'list-style-position',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'max-height', 'max-width', 'min-height', 'min-width', 'opacity', 'overflow',
  'overflow-wrap', 'overflow-x', 'overflow-y',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'place-items', 'row-gap', 'stop-color', 'stop-opacity', 'stroke', 'stroke-opacity', 'stroke-width',
  'text-align', 'text-decoration', 'text-decoration-line', 'text-transform', 'vertical-align',
  'visibility', 'white-space', 'width', 'word-break',
]);

const PRINT_OVERRIDE_CSS = `
@page { size: auto; margin: 14mm 12mm; }
#${PRINT_ROOT_ID} {
  display: none;
  color-scheme: light !important;
  --pk-bg: #ffffff;
  --pk-panel: #ffffff;
  --pk-surface: #f7f7f5;
  --pk-surface-hover: #f0f1f4;
  --pk-surface-active: #e6e8ec;
  --pk-line: #d4d7dc;
  --pk-line-soft: #e6e8ec;
  --pk-text: #111827;
  --pk-muted: #4b5563;
  --pk-accent: #0f6282;
  --pk-accent-bg: #eef7fa;
  --pk-on-accent: #ffffff;
  --pk-good: #166534;
  --pk-good-bg: #ecfdf3;
  --pk-warning: #92400e;
  --pk-warning-bg: #fef7ec;
  --pk-bad: #991b1b;
  --pk-bad-bg: #fef2f2;
  --pk-shadow: none;
  --pk-s0: #0f6282;
  --pk-s0-bg: #eef7fa;
  --pk-s1: #92400e;
  --pk-s1-bg: #fef7ec;
  --pk-s2: #5b21b6;
  --pk-s2-bg: #f5f3ff;
  --pk-s3: #166534;
  --pk-s3-bg: #ecfdf3;
  --pk-s4: #9d174d;
  --pk-s4-bg: #fdf2f8;
  --pk-s5: #4d5f1e;
  --pk-s5-bg: #f5f7ec;
  --pk-s6: #3730a3;
  --pk-s6-bg: #eef2ff;
  --pk-sans: ui-sans-serif, system-ui, sans-serif;
  --pk-mono: ui-monospace, SFMono-Regular, Menlo, monospace;
}
@media print {
  html.printing-page, html.printing-page body {
    height: auto !important;
    min-height: 0 !important;
    overflow: visible !important;
    background: #ffffff !important;
    color: #111827 !important;
    color-scheme: light !important;
    margin: 0 !important;
    padding: 0 !important;
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }
  html.printing-page body > :not(#${PRINT_ROOT_ID}) { display: none !important; }
  html.printing-page * {
    -webkit-print-color-adjust: exact !important;
    print-color-adjust: exact !important;
  }
  #${PRINT_ROOT_ID} {
    display: block !important;
    position: static !important;
    width: auto !important;
    height: auto !important;
    margin: 0 !important;
    padding: 0 !important;
    background: #ffffff !important;
    color: #111827 !important;
    font: 14px/1.55 var(--pk-sans);
  }
  #${PRINT_ROOT_ID} #page { max-width: none; padding: 0; margin: 0; }
  #${PRINT_ROOT_ID} .pk-flow-scroll, #${PRINT_ROOT_ID} .pk-table-scroll {
    overflow: visible !important;
    max-height: none !important;
  }
  #${PRINT_ROOT_ID} .pk-flow svg { width: 100%; max-width: 100%; height: auto; }
  #${PRINT_ROOT_ID} .pk-jump-nav,
  #${PRINT_ROOT_ID} .pk-search,
  #${PRINT_ROOT_ID} .pk-tabs button[aria-selected=false],
  #${PRINT_ROOT_ID} .pk-segmented-btn[aria-pressed=false] { display: none !important; }
  #${PRINT_ROOT_ID} h1, #${PRINT_ROOT_ID} h2, #${PRINT_ROOT_ID} h3, #${PRINT_ROOT_ID} h4 {
    break-after: avoid;
    page-break-after: avoid;
  }
  #${PRINT_ROOT_ID} .pk-flow,
  #${PRINT_ROOT_ID} .pk-card,
  #${PRINT_ROOT_ID} .pk-callout,
  #${PRINT_ROOT_ID} .pk-chart,
  #${PRINT_ROOT_ID} .pk-stat,
  #${PRINT_ROOT_ID} .pk-table tr,
  #${PRINT_ROOT_ID} figure {
    break-inside: avoid;
    page-break-inside: avoid;
  }
  #${PRINT_ROOT_ID} .pk-table thead { display: table-header-group; }
}
`;

function safeLinkHref(raw: string): string | null {
  const value = raw.trim();
  if (!value) return null;
  if (value.startsWith('#')) return ID_PATTERN.test(value.slice(1)) ? `#pkp-${value.slice(1)}` : '#';
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

function copySafeStyle(source: Element, target: Element) {
  const srcStyle = (source as Element & {style?: CSSStyleDeclaration}).style;
  const dstStyle = (target as Element & {style?: CSSStyleDeclaration}).style;
  if (!srcStyle || !dstStyle) return;
  for (let i = 0; i < srcStyle.length; i++) {
    const prop = srcStyle[i];
    if (!prop) continue;
    if (!SAFE_STYLE_PROPS.has(prop) && !/^--pk-[a-z0-9-]{1,32}$/.test(prop)) continue;
    const value = srcStyle.getPropertyValue(prop).trim();
    if (!value || value.length > 512 || UNSAFE_STYLE_VALUE.test(value)) continue;
    dstStyle.setProperty(prop, value, srcStyle.getPropertyPriority(prop));
  }
}

export type PagePrintResult = 'ok' | 'unavailable' | 'too-large';
export type SanitizeSnapshotResult = {fragment: DocumentFragment; truncated: boolean};

function cloneSafeNode(node: Node, depth: number, state: {n: number; truncated: boolean}, inSvg: boolean): Node | null {
  if (node.nodeType === Node.TEXT_NODE) {
    if (depth > MAX_DEPTH || state.n >= MAX_NODES) {
      state.truncated = true;
      return null;
    }
    state.n++;
    return document.createTextNode(node.nodeValue || '');
  }
  if (node.nodeType !== Node.ELEMENT_NODE) return null;
  const source = node as Element;
  const tag = source.tagName.toLowerCase();
  if (BLOCKED_TAGS.has(tag)) return null;

  const isSvgNode = inSvg || tag === 'svg' || source.namespaceURI === SVG_NS;
  let target: Element;
  if (isSvgNode) {
    const svgTag = SVG_TAGS[tag];
    if (!svgTag) return null;
    if (depth > MAX_DEPTH || state.n >= MAX_NODES) {
      state.truncated = true;
      return null;
    }
    state.n++;
    target = document.createElementNS(SVG_NS, svgTag);
    for (const attr of source.attributes) {
      const lower = attr.name.toLowerCase();
      if (lower === 'id') {
        if (ID_PATTERN.test(attr.value)) target.setAttribute('id', `pkp-${attr.value}`);
        continue;
      }
      if (lower === 'style') {
        copySafeStyle(source, target);
        continue;
      }
      const canonical = SVG_ATTRS[lower];
      if (!canonical) continue;
      if (URL_REF_ATTRS.has(canonical)) {
        const match = attr.value.trim().match(LOCAL_URL);
        if (match) { target.setAttribute(canonical, `url(#pkp-${match[1]})`); continue; }
        if (/url\s*\(/i.test(attr.value)) continue;
      }
      target.setAttribute(canonical, attr.value);
    }
  } else {
    if (!HTML_TAGS.has(tag)) return null;
    if (depth > MAX_DEPTH || state.n >= MAX_NODES) {
      state.truncated = true;
      return null;
    }
    state.n++;
    target = document.createElement(tag);
    for (const attr of source.attributes) {
      const lower = attr.name.toLowerCase();
      if (lower === 'id') {
        if (ID_PATTERN.test(attr.value)) target.setAttribute('id', `pkp-${attr.value}`);
        continue;
      }
      if (lower === 'style') {
        copySafeStyle(source, target);
        continue;
      }
      if (tag === 'a' && lower === 'href') {
        const safe = safeLinkHref(attr.value);
        if (safe) {
          target.setAttribute('href', safe);
          target.setAttribute('rel', 'noopener noreferrer');
        }
        continue;
      }
      if (tag === 'img' && lower === 'src') {
        if (DATA_IMAGE.test(attr.value.trim())) target.setAttribute('src', attr.value.trim());
        continue;
      }
      if (tag === 'img' && lower === 'alt') {
        target.setAttribute('alt', attr.value);
        continue;
      }
      if (HTML_ATTRS.has(lower)) target.setAttribute(lower, attr.value);
    }
  }

  for (const child of source.childNodes) {
    const safeChild = cloneSafeNode(child, depth + 1, state, isSvgNode && tag !== 'foreignobject');
    if (safeChild) target.appendChild(safeChild);
    if (state.truncated) break;
  }
  return target;
}

/** Parse and rebuild untrusted frame HTML using closed HTML/SVG allowlists, reporting limit truncation. */
export function sanitizePageSnapshotResult(html: string): SanitizeSnapshotResult {
  const fragment = document.createDocumentFragment();
  if (!html) return {fragment, truncated: false};
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  const state = {n: 0, truncated: false};
  for (const child of parsed.body.childNodes) {
    const safeChild = cloneSafeNode(child, 0, state, false);
    if (safeChild) fragment.appendChild(safeChild);
    if (state.truncated) break;
  }
  return {fragment, truncated: state.truncated};
}

/** Parse and rebuild untrusted frame HTML using closed HTML/SVG allowlists. */
export function sanitizePageSnapshot(html: string): DocumentFragment {
  return sanitizePageSnapshotResult(html).fragment;
}

type FrameSnapshotResponse =
  | {status: 'ok'; html: string; title: string}
  | {status: 'too-large' | 'unavailable'};

/** Ask a started /pages/frame/ iframe for its current rendered #page markup. */
export function requestPageSnapshot(frame: HTMLIFrameElement, timeoutMs = 2000): Promise<FrameSnapshotResponse> {
  const target = frame.contentWindow;
  if (!target) return Promise.resolve({status: 'unavailable'});
  const id = typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
    ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  return new Promise(resolve => {
    let settled = false;
    const finish = (value: FrameSnapshotResponse) => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      window.removeEventListener('message', onMessage);
      resolve(value);
    };
    const onMessage = (event: MessageEvent) => {
      if (event.source !== target || event.origin !== 'null') return;
      const data = event.data;
      if (data?.type !== 'page-print-snapshot' || data.id !== id) return;
      if (data.truncated) { finish({status: 'too-large'}); return; }
      if (typeof data.html !== 'string' || !data.html.trim()) { finish({status: 'unavailable'}); return; }
      const title = typeof data.title === 'string' ? data.title.trim().slice(0, 200) : '';
      finish({status: 'ok', html: data.html, title});
    };
    const timer = window.setTimeout(() => finish({status: 'unavailable'}), timeoutMs);
    window.addEventListener('message', onMessage);
    try { target.postMessage({type: 'page-print-request', id}, '*'); }
    catch { finish({status: 'unavailable'}); }
  });
}

let activePrintCleanup: (() => void) | null = null;

function clearPrintMount() {
  activePrintCleanup?.();
  activePrintCleanup = null;
  document.getElementById(PRINT_ROOT_ID)?.remove();
  document.getElementById(PRINT_STYLE_ID)?.remove();
  document.documentElement.classList.remove('printing-page');
}

/** Snapshot an interactive page frame, mount sanitized Light-mode print DOM, and invoke window.print(). */
export async function printPageFrame(frame: HTMLIFrameElement, fallbackTitle = ''): Promise<PagePrintResult> {
  const snapshot = await requestPageSnapshot(frame);
  if (snapshot.status !== 'ok') return snapshot.status;
  const {fragment, truncated} = sanitizePageSnapshotResult(snapshot.html);
  if (truncated) return 'too-large';
  clearPrintMount();

  const style = document.createElement('style');
  style.id = PRINT_STYLE_ID;
  style.media = 'print';
  style.textContent = `${pageKitCss}\n${PRINT_OVERRIDE_CSS}`;

  const root = document.createElement('div');
  root.id = PRINT_ROOT_ID;
  const page = document.createElement('main');
  page.id = 'page';
  page.appendChild(fragment);
  root.appendChild(page);

  document.head.appendChild(style);
  document.body.appendChild(root);

  const html = document.documentElement;
  const prevTitle = document.title;
  const printTitle = snapshot.title || fallbackTitle.trim();
  if (printTitle) document.title = printTitle;
  html.classList.add('printing-page');

  const cleanup = () => {
    window.removeEventListener('afterprint', cleanup);
    activePrintCleanup = null;
    root.remove();
    style.remove();
    html.classList.remove('printing-page');
    document.title = prevTitle;
  };
  activePrintCleanup = cleanup;
  window.addEventListener('afterprint', cleanup);
  try {
    window.print();
  } catch (exc) {
    cleanup();
    throw exc;
  }
  return 'ok';
}
