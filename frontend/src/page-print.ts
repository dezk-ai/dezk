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
const MAX_CSS_BYTES = 512 * 1024;
const MAX_CSS_RULES = 2_000;
const MAX_CSS_DEPTH = 4;
const ID_PATTERN = /^[A-Za-z0-9_.:«»-]{1,128}$/;
const DATA_IMAGE = /^data:image\/(png|jpeg|gif|webp|avif);base64,[A-Za-z0-9+/=]+$/;
const LOCAL_URL = /^url\(\s*#([A-Za-z0-9_.:«»-]{1,128})\s*\)$/;
const SAFE_CUSTOM_PROP = /^--(?:pk-flow-[a-z0-9-]{1,32}|(?!pk-)[a-z0-9-]{1,48})$/;
const SAFE_INLINE_CUSTOM_PROP = /^--[a-z0-9-]{1,48}$/;
const SAFE_MEDIA_QUERY = /^[a-z0-9\s(),.:/-]{1,256}$/i;
const SAFE_POSITION_VALUE = /^(?:static|relative|absolute|inherit|initial|unset)$/i;
const SAFE_CONTENT_VALUE = /^(?:none|normal|"[^"'\\<>]{0,32}"|'[^"'\\<>]{0,32}')$/;
const SAFE_GRID_AREAS_VALUE = /^(?:none|(?:\s*"[A-Za-z0-9_.\s-]{1,128}"|\s*'[A-Za-z0-9_.\s-]{1,128}'){1,32})$/;
const SAFE_FONT_FAMILY_VALUE = /^[A-Za-z0-9\s,._'"-]{1,256}$/;
const UNSAFE_STYLE_VALUE = /url\s*\(|image-set\s*\(|-webkit-image-set\s*\(|cross-fade\s*\(|element\s*\(|paint\s*\(|src\s*\(|expression\s*\(|@import|javascript:|behavior\s*:|-moz-binding|["'<>{}\\]/i;
const UNSAFE_CSS_FONT_OR_SUPP = /url\s*\(|expression\s*\(|javascript:|@import/i;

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

const SAFE_CSS_PROPS = new Set([
  'align-content', 'align-items', 'align-self', 'aspect-ratio',
  'background', 'background-clip', 'background-color', 'background-image',
  'background-origin', 'background-position', 'background-repeat', 'background-size',
  'border', 'border-collapse', 'border-spacing',
  'border-top', 'border-right', 'border-bottom', 'border-left',
  'border-top-width', 'border-right-width', 'border-bottom-width', 'border-left-width',
  'border-top-style', 'border-right-style', 'border-bottom-style', 'border-left-style',
  'border-top-color', 'border-right-color', 'border-bottom-color', 'border-left-color',
  'border-color', 'border-radius', 'border-style', 'border-width',
  'border-top-left-radius', 'border-top-right-radius', 'border-bottom-right-radius', 'border-bottom-left-radius',
  'bottom', 'box-shadow', 'box-sizing', 'break-after', 'break-before', 'break-inside',
  'caption-side', 'clear', 'clip-path', 'color', 'column-gap', 'content', 'cursor',
  'display', 'empty-cells', 'fill', 'fill-opacity', 'fill-rule',
  'flex', 'flex-basis', 'flex-direction', 'flex-flow', 'flex-grow', 'flex-shrink', 'flex-wrap', 'float',
  'font', 'font-family', 'font-size', 'font-style', 'font-variant-numeric', 'font-weight',
  'gap', 'grid-area', 'grid-auto-columns', 'grid-auto-flow', 'grid-auto-rows',
  'grid-column', 'grid-column-end', 'grid-column-start',
  'grid-row', 'grid-row-end', 'grid-row-start',
  'grid-template', 'grid-template-areas', 'grid-template-columns', 'grid-template-rows',
  'height', 'hyphens', 'inset', 'inset-block', 'inset-inline', 'isolation',
  'justify-content', 'justify-items', 'justify-self', 'left', 'letter-spacing', 'line-height',
  'list-style', 'list-style-position', 'list-style-type',
  'margin', 'margin-top', 'margin-right', 'margin-bottom', 'margin-left',
  'max-height', 'max-width', 'min-height', 'min-width',
  'object-fit', 'object-position', 'opacity', 'order', 'orphans',
  'outline', 'outline-color', 'outline-offset', 'outline-style', 'outline-width',
  'overflow', 'overflow-wrap', 'overflow-x', 'overflow-y',
  'padding', 'padding-top', 'padding-right', 'padding-bottom', 'padding-left',
  'page-break-after', 'page-break-before', 'page-break-inside',
  'place-content', 'place-items', 'place-self', 'position', 'right', 'row-gap',
  'scroll-margin', 'scroll-margin-bottom', 'scroll-margin-left', 'scroll-margin-right', 'scroll-margin-top',
  'stop-color', 'stop-opacity', 'stroke', 'stroke-dasharray', 'stroke-linecap', 'stroke-linejoin', 'stroke-opacity', 'stroke-width',
  'table-layout', 'text-align', 'text-decoration', 'text-decoration-color', 'text-decoration-line',
  'text-decoration-style', 'text-decoration-thickness', 'text-transform', 'text-underline-offset',
  'top', 'transform', 'transform-origin', 'vertical-align', 'visibility',
  'white-space', 'widows', 'width', 'word-break', 'word-wrap', 'z-index',
]);

const PRINT_HOST_CSS = `
@page { size: auto; margin: 14mm 12mm; }
#${PRINT_ROOT_ID} { display: none; }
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
  #${PRINT_ROOT_ID} {
    display: block !important;
    position: static !important;
    width: auto !important;
    height: auto !important;
    margin: 0 !important;
    padding: 0 !important;
    background: #ffffff !important;
    color: #111827 !important;
  }
}
`;

const PRINT_SHADOW_TOKENS_CSS = `
:host, #dezk-snap-html, #dezk-snap-body, #page {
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
*, *::before, *::after {
  box-sizing: border-box;
  -webkit-print-color-adjust: exact !important;
  print-color-adjust: exact !important;
}
#dezk-snap-html, #dezk-snap-body, #page {
  max-width: none;
  margin: 0;
  padding: 0;
  background: #ffffff;
  color: #111827;
  font: 14px/1.55 var(--pk-sans);
}
`;

const PRINT_SHADOW_OVERRIDES_CSS = `
@media print {
  #page { max-width: none; padding: 0; margin: 0; }
  .pk-flow-scroll, .pk-table-scroll {
    overflow: visible !important;
    max-height: none !important;
  }
  .pk-flow svg { width: 100%; max-width: 100%; height: auto; }
  .pk-jump-nav,
  .pk-search,
  .pk-tabs button[aria-selected=false],
  .pk-segmented-btn[aria-pressed=false] { display: none !important; }
  h1, h2, h3, h4 {
    break-after: avoid;
    page-break-after: avoid;
  }
  .pk-flow,
  .pk-card,
  .pk-callout,
  .pk-chart,
  .pk-stat,
  .pk-table tr,
  figure {
    break-inside: avoid;
    page-break-inside: avoid;
  }
  .pk-table thead { display: table-header-group; }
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

function stripCssComments(raw: string): string {
  let out = '';
  let quote = '';
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (quote) {
      out += ch;
      if (ch === '\\' && i + 1 < raw.length) {
        out += raw[++i];
      } else if (ch === quote) {
        quote = '';
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      out += ch;
    } else if (ch === '/' && raw[i + 1] === '*') {
      const end = raw.indexOf('*/', i + 2);
      if (end < 0) return out;
      out += ' ';
      i = end + 1;
    } else {
      out += ch;
    }
  }
  return out;
}

function isSafeCssDeclValue(prop: string, val: string): boolean {
  if (!val || val.length > 512 || /[;{}\\]/.test(val)) return false;
  if (prop === 'position') return SAFE_POSITION_VALUE.test(val);
  if (prop === 'content') return SAFE_CONTENT_VALUE.test(val);
  if (prop === 'grid-template-areas') return SAFE_GRID_AREAS_VALUE.test(val);
  if (prop === 'font-family') return SAFE_FONT_FAMILY_VALUE.test(val) && !UNSAFE_CSS_FONT_OR_SUPP.test(val);
  return !UNSAFE_STYLE_VALUE.test(val);
}

function parseSafeDeclarations(raw: string, allowContent: boolean): [string, string][] {
  const parts: string[] = [];
  let start = 0;
  let quote = '';
  let parenDepth = 0;
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i];
    if (quote) {
      if (ch === '\\' && i + 1 < raw.length) {
        i++;
      } else if (ch === quote) {
        quote = '';
      }
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
    } else if (ch === '(') {
      parenDepth++;
    } else if (ch === ')') {
      if (parenDepth === 0) return [];
      parenDepth--;
    } else if (ch === ';' && parenDepth === 0) {
      parts.push(raw.slice(start, i));
      start = i + 1;
    }
  }
  if (quote || parenDepth !== 0) return [];
  parts.push(raw.slice(start));

  const decls: [string, string][] = [];
  for (const part of parts) {
    const colon = part.indexOf(':');
    if (colon <= 0) continue;
    const rawProp = part.slice(0, colon).trim();
    const prop = rawProp.startsWith('--') ? rawProp : rawProp.toLowerCase();
    if (prop === 'content' && !allowContent) continue;
    const customRe = allowContent ? SAFE_CUSTOM_PROP : SAFE_INLINE_CUSTOM_PROP;
    if (!SAFE_CSS_PROPS.has(prop) && !customRe.test(prop)) continue;
    const val = part.slice(colon + 1).replace(/\s*!\s*important\s*$/i, '').trim();
    if (!isSafeCssDeclValue(prop, val)) continue;
    decls.push([prop, val]);
  }
  return decls;
}

const UNSAFE_SELECTOR_RE = /[{};@<\\]|url\s*\(|:(?:host|slotted|part)\b/i;

function sanitizeSelectorList(raw: string): string | null {
  const selector = raw.trim();
  if (!selector || selector.length > 1024 || UNSAFE_SELECTOR_RE.test(selector)) return null;
  let out = '';
  let quote = '';
  let bracketDepth = 0;
  for (let i = 0; i < selector.length; ) {
    const ch = selector[i];
    if (quote) {
      out += ch;
      if (ch === quote) quote = '';
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") {
      quote = ch;
      out += ch;
      i++;
      continue;
    }
    if (ch === '[') {
      bracketDepth++;
      out += ch;
      i++;
      continue;
    }
    if (ch === ']') {
      if (bracketDepth === 0) return null;
      bracketDepth--;
      out += ch;
      i++;
      continue;
    }
    if (bracketDepth === 0) {
      if (selector.startsWith(':root', i)) {
        const prev = i > 0 ? selector[i - 1] : '';
        const next = selector[i + 5] || '';
        if ((!prev || !/[A-Za-z0-9_-]/.test(prev)) && (!next || !/[A-Za-z0-9_-]/.test(next))) {
          out += '#dezk-snap-html';
          i += 5;
          continue;
        }
      }
      if (ch === '#') {
        const rest = selector.slice(i + 1);
        const match = rest.match(/^[A-Za-z0-9_-]{1,128}/);
        if (match) {
          out += match[0] === 'page' ? '#page' : `#pkp-${match[0]}`;
          i += 1 + match[0].length;
          continue;
        }
      }
      const lower4 = selector.slice(i, i + 4).toLowerCase();
      if (lower4 === 'html' || lower4 === 'body') {
        const prev = i > 0 ? selector[i - 1] : '';
        const next = selector[i + 4] || '';
        if ((!prev || !/[A-Za-z0-9_.:#-]/.test(prev)) && (!next || !/[A-Za-z0-9_-]/.test(next))) {
          out += lower4 === 'html' ? '#dezk-snap-html' : '#dezk-snap-body';
          i += 4;
          continue;
        }
      }
    }
    out += ch;
    i++;
  }
  if (quote || bracketDepth !== 0) return null;
  return out.trim() || null;
}

function parseCssBlocks(src: string, depth: number, state: {rules: number; truncated: boolean}): string {
  const out: string[] = [];
  let i = 0;
  while (i < src.length && !state.truncated) {
    while (i < src.length && /\s/.test(src[i])) i++;
    if (i >= src.length) break;

    const headerStart = i;
    let quote = '';
    let parenDepth = 0;
    let found = '';
    while (i < src.length) {
      const ch = src[i];
      if (quote) {
        if (ch === '\\' && i + 1 < src.length) i++;
        else if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '(') {
        parenDepth++;
      } else if (ch === ')') {
        if (parenDepth === 0) return out.join('\n');
        parenDepth--;
      } else if (ch === ';' && parenDepth === 0) {
        found = ';';
        break;
      } else if (ch === '{' && parenDepth === 0) {
        found = '{';
        break;
      } else if (ch === '}' && parenDepth === 0) {
        return out.join('\n');
      }
      i++;
    }
    if (!found || quote || parenDepth !== 0) return out.join('\n');
    const header = src.slice(headerStart, i).trim();
    i++; // consume ';' or '{'
    if (found === ';') continue;

    const bodyStart = i;
    let braceDepth = 1;
    quote = '';
    while (i < src.length && braceDepth > 0) {
      const ch = src[i];
      if (quote) {
        if (ch === '\\' && i + 1 < src.length) i++;
        else if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '{') {
        braceDepth++;
      } else if (ch === '}') {
        braceDepth--;
        if (braceDepth === 0) break;
      }
      i++;
    }
    if (braceDepth !== 0 || quote) return out.join('\n');
    const body = src.slice(bodyStart, i);
    i++; // consume closing '}'

    if (header.startsWith('@')) {
      const mediaMatch = header.match(/^@media\s+([\s\S]+)$/i);
      if (mediaMatch) {
        const cond = mediaMatch[1].trim();
        if (!SAFE_MEDIA_QUERY.test(cond) || /prefers-color-scheme/i.test(cond)) continue;
        if (depth >= MAX_CSS_DEPTH || state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
        state.rules++;
        const inner = parseCssBlocks(body, depth + 1, state);
        if (state.truncated) break;
        if (inner) out.push(`@media ${cond} {\n${inner}\n}`);
        continue;
      }
      const supportsMatch = header.match(/^@supports\s+([\s\S]+)$/i);
      if (supportsMatch) {
        const cond = supportsMatch[1].trim();
        if (!cond || cond.length > 256 || /[{};@\\<>"']/.test(cond) || UNSAFE_CSS_FONT_OR_SUPP.test(cond)) continue;
        if (depth >= MAX_CSS_DEPTH || state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
        state.rules++;
        const inner = parseCssBlocks(body, depth + 1, state);
        if (state.truncated) break;
        if (inner) out.push(`@supports ${cond} {\n${inner}\n}`);
        continue;
      }
      continue;
    }

    if (state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
    state.rules++;
    const selector = sanitizeSelectorList(header);
    if (!selector) continue;
    const decls = parseSafeDeclarations(body, true);
    if (!decls.length) continue;
    out.push(`${selector} { ${decls.map(([p, v]) => `${p}: ${v};`).join(' ')} }`);
  }
  return out.join('\n');
}

export type SanitizeCssResult = {css: string; truncated: boolean};

/** Sanitize untrusted interactive-page CSS using a fail-closed rule, selector, and property allowlist. */
export function sanitizePageCssResult(css: string): SanitizeCssResult {
  if (!css) return {css: '', truncated: false};
  if (css.length > MAX_CSS_BYTES) return {css: '', truncated: true};
  const stripped = stripCssComments(css);
  const state = {rules: 0, truncated: false};
  const sanitized = parseCssBlocks(stripped, 0, state);
  return state.truncated ? {css: '', truncated: true} : {css: sanitized, truncated: false};
}

function copySafeStyle(source: Element, target: Element) {
  const dstStyle = (target as Element & {style?: CSSStyleDeclaration}).style;
  if (!dstStyle) return;
  const raw = source.getAttribute('style') || '';
  for (const [prop, value] of parseSafeDeclarations(raw, false)) {
    dstStyle.setProperty(prop, value);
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
  | {status: 'ok'; html: string; css: string; title: string}
  | {status: 'too-large' | 'unavailable'};

/** Ask a started /pages/frame/ iframe for its current rendered #page markup and styles. */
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
      const css = typeof data.css === 'string' ? data.css : '';
      const title = typeof data.title === 'string' ? data.title.trim().slice(0, 200) : '';
      finish({status: 'ok', html: data.html, css, title});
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

/** Snapshot an interactive page frame, mount sanitized Shadow DOM print view, and invoke window.print(). */
export async function printPageFrame(frame: HTMLIFrameElement, fallbackTitle = ''): Promise<PagePrintResult> {
  const snapshot = await requestPageSnapshot(frame);
  if (snapshot.status !== 'ok') return snapshot.status;
  const {fragment, truncated} = sanitizePageSnapshotResult(snapshot.html);
  const {css: safeCss, truncated: cssTruncated} = sanitizePageCssResult(snapshot.css);
  if (truncated || cssTruncated) return 'too-large';
  clearPrintMount();

  const hostStyle = document.createElement('style');
  hostStyle.id = PRINT_STYLE_ID;
  hostStyle.media = 'print';
  hostStyle.textContent = PRINT_HOST_CSS;

  const root = document.createElement('div');
  root.id = PRINT_ROOT_ID;
  const shadow = root.attachShadow({mode: 'open'});
  const shadowStyle = document.createElement('style');
  shadowStyle.textContent = [pageKitCss, PRINT_SHADOW_TOKENS_CSS, safeCss, PRINT_SHADOW_OVERRIDES_CSS].filter(Boolean).join('\n');
  const snapHtml = document.createElement('div');
  snapHtml.id = 'dezk-snap-html';
  const snapBody = document.createElement('div');
  snapBody.id = 'dezk-snap-body';
  const page = document.createElement('main');
  page.id = 'page';
  page.appendChild(fragment);
  snapBody.appendChild(page);
  snapHtml.appendChild(snapBody);
  shadow.appendChild(shadowStyle);
  shadow.appendChild(snapHtml);

  document.head.appendChild(hostStyle);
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
    hostStyle.remove();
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
