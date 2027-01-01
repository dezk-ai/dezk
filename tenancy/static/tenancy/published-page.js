/* ADR 0224 amendment: run a published page in the platform page frame.
 * The frame is sandboxed with scripts alone, so the page has an opaque origin, no cookie,
 * no storage and no network. This document sends it the kept module and data after the
 * frame says it is ready, reads back only its height and a short failure, and removes the
 * frame when the page starts a navigation or loads a second document. These are
 * application guards; the sandbox and the policy are the browser's. */
(function () {
  'use strict';
  var status = document.getElementById('published-page-status');
  var host = document.getElementById('published-page');
  var page = JSON.parse(document.getElementById('published-page-data').textContent);
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var ID_RE = /^[A-Za-z0-9_.:«»-]{1,128}$/;
  var DATA_IMG_RE = /^data:image\/(png|jpeg|gif|webp|avif);base64,[A-Za-z0-9+/=]+$/;
  var LOCAL_URL_RE = /^url\(\s*#([A-Za-z0-9_.:«»-]{1,128})\s*\)$/;
  var UNSAFE_STYLE_RE = /url\s*\(|image-set\s*\(|-webkit-image-set\s*\(|cross-fade\s*\(|element\s*\(|paint\s*\(|src\s*\(|expression\s*\(|@import|javascript:|behavior\s*:|-moz-binding|["'<>{}\\]/i;
  var UNSAFE_CSS_FONT_OR_SUPP = /url\s*\(|expression\s*\(|javascript:|@import/i;
  var UNSAFE_SELECTOR_RE = /[{};@<\\]|url\s*\(|:(?:host|slotted|part)\b/i;
  var SAFE_CUSTOM_PROP_RE = /^--(?:pk-flow-[a-z0-9-]{1,32}|(?!pk-)[a-z0-9-]{1,48})$/;
  var SAFE_INLINE_CUSTOM_PROP_RE = /^--[a-z0-9-]{1,48}$/;
  var SAFE_MEDIA_QUERY_RE = /^[a-z0-9\s(),.:/-]{1,256}$/i;
  var SAFE_POSITION_RE = /^(?:static|relative|absolute|inherit|initial|unset)$/i;
  var SAFE_CONTENT_RE = /^(?:none|normal|"[^"'\\<>]{0,32}"|'[^"'\\<>]{0,32}')$/;
  var SAFE_GRID_AREAS_RE = /^(?:none|(?:\s*"[A-Za-z0-9_.\s-]{1,128}"|\s*'[A-Za-z0-9_.\s-]{1,128}'){1,32})$/;
  var SAFE_FONT_FAMILY_RE = /^[A-Za-z0-9\s,._'"-]{1,256}$/;
  var MAX_CSS_BYTES = 512 * 1024;
  var MAX_CSS_RULES = 2000;
  var MAX_CSS_DEPTH = 4;
  var BLOCKED = {script: 1, style: 1, iframe: 1, object: 1, embed: 1, form: 1, input: 1, textarea: 1, select: 1, option: 1, noscript: 1, template: 1, foreignobject: 1};
  var HTML_TAGS = {main: 1, section: 1, article: 1, header: 1, footer: 1, nav: 1, aside: 1, div: 1, span: 1, p: 1, h1: 1, h2: 1, h3: 1, h4: 1, h5: 1, h6: 1, ul: 1, ol: 1, li: 1, dl: 1, dt: 1, dd: 1, table: 1, thead: 1, tbody: 1, tfoot: 1, tr: 1, th: 1, td: 1, caption: 1, colgroup: 1, col: 1, figure: 1, figcaption: 1, blockquote: 1, pre: 1, code: 1, strong: 1, b: 1, em: 1, i: 1, small: 1, sub: 1, sup: 1, mark: 1, br: 1, hr: 1, time: 1, abbr: 1, kbd: 1, a: 1, button: 1, label: 1, details: 1, summary: 1, img: 1};
  var SVG_TAGS = {svg: 'svg', g: 'g', path: 'path', rect: 'rect', circle: 'circle', ellipse: 'ellipse', line: 'line', polyline: 'polyline', polygon: 'polygon', text: 'text', tspan: 'tspan', defs: 'defs', marker: 'marker', clippath: 'clipPath', lineargradient: 'linearGradient', radialgradient: 'radialGradient', stop: 'stop', title: 'title', desc: 'desc'};
  var HTML_ATTRS = {'class': 1, colspan: 1, rowspan: 1, scope: 1, 'aria-selected': 1, 'aria-pressed': 1, 'aria-label': 1, role: 1, open: 1, datetime: 1, title: 1};
  var SVG_ATTRS = {viewbox: 'viewBox', width: 'width', height: 'height', x: 'x', y: 'y', x1: 'x1', y1: 'y1', x2: 'x2', y2: 'y2', cx: 'cx', cy: 'cy', r: 'r', rx: 'rx', ry: 'ry', dx: 'dx', dy: 'dy', d: 'd', points: 'points', transform: 'transform', fill: 'fill', 'fill-opacity': 'fill-opacity', 'fill-rule': 'fill-rule', stroke: 'stroke', 'stroke-width': 'stroke-width', 'stroke-dasharray': 'stroke-dasharray', 'stroke-linecap': 'stroke-linecap', 'stroke-linejoin': 'stroke-linejoin', 'stroke-opacity': 'stroke-opacity', opacity: 'opacity', 'text-anchor': 'text-anchor', 'dominant-baseline': 'dominant-baseline', 'font-size': 'font-size', 'font-weight': 'font-weight', 'font-family': 'font-family', 'marker-end': 'marker-end', 'marker-start': 'marker-start', markerwidth: 'markerWidth', markerheight: 'markerHeight', refx: 'refX', refy: 'refY', orient: 'orient', 'class': 'class', 'clip-path': 'clip-path', offset: 'offset', 'stop-color': 'stop-color', 'stop-opacity': 'stop-opacity', preserveaspectratio: 'preserveAspectRatio', gradientunits: 'gradientUnits', gradienttransform: 'gradientTransform', clippathunits: 'clipPathUnits', 'aria-label': 'aria-label', role: 'role'};
  var URL_REF_ATTRS = {'marker-end': 1, 'marker-start': 1, 'clip-path': 1, fill: 1, stroke: 1};
  var STYLE_PROPS = {'align-content': 1, 'align-items': 1, 'align-self': 1, 'aspect-ratio': 1, background: 1, 'background-clip': 1, 'background-color': 1, 'background-image': 1, 'background-origin': 1, 'background-position': 1, 'background-repeat': 1, 'background-size': 1, border: 1, 'border-collapse': 1, 'border-spacing': 1, 'border-top': 1, 'border-right': 1, 'border-bottom': 1, 'border-left': 1, 'border-top-width': 1, 'border-right-width': 1, 'border-bottom-width': 1, 'border-left-width': 1, 'border-top-style': 1, 'border-right-style': 1, 'border-bottom-style': 1, 'border-left-style': 1, 'border-top-color': 1, 'border-right-color': 1, 'border-bottom-color': 1, 'border-left-color': 1, 'border-color': 1, 'border-radius': 1, 'border-style': 1, 'border-width': 1, 'border-top-left-radius': 1, 'border-top-right-radius': 1, 'border-bottom-right-radius': 1, 'border-bottom-left-radius': 1, bottom: 1, 'box-shadow': 1, 'box-sizing': 1, 'break-after': 1, 'break-before': 1, 'break-inside': 1, 'caption-side': 1, clear: 1, 'clip-path': 1, color: 1, 'column-gap': 1, content: 1, cursor: 1, display: 1, 'empty-cells': 1, fill: 1, 'fill-opacity': 1, 'fill-rule': 1, flex: 1, 'flex-basis': 1, 'flex-direction': 1, 'flex-flow': 1, 'flex-grow': 1, 'flex-shrink': 1, 'flex-wrap': 1, float: 1, font: 1, 'font-family': 1, 'font-size': 1, 'font-style': 1, 'font-variant-numeric': 1, 'font-weight': 1, gap: 1, 'grid-area': 1, 'grid-auto-columns': 1, 'grid-auto-flow': 1, 'grid-auto-rows': 1, 'grid-column': 1, 'grid-column-start': 1, 'grid-column-end': 1, 'grid-row': 1, 'grid-row-start': 1, 'grid-row-end': 1, 'grid-template': 1, 'grid-template-areas': 1, 'grid-template-columns': 1, 'grid-template-rows': 1, height: 1, hyphens: 1, inset: 1, 'inset-block': 1, 'inset-inline': 1, isolation: 1, 'justify-content': 1, 'justify-items': 1, 'justify-self': 1, left: 1, 'letter-spacing': 1, 'line-height': 1, 'list-style': 1, 'list-style-type': 1, 'list-style-position': 1, margin: 1, 'margin-top': 1, 'margin-right': 1, 'margin-bottom': 1, 'margin-left': 1, 'max-height': 1, 'max-width': 1, 'min-height': 1, 'min-width': 1, 'object-fit': 1, 'object-position': 1, opacity: 1, order: 1, orphans: 1, outline: 1, 'outline-color': 1, 'outline-offset': 1, 'outline-style': 1, 'outline-width': 1, overflow: 1, 'overflow-wrap': 1, 'overflow-x': 1, 'overflow-y': 1, padding: 1, 'padding-top': 1, 'padding-right': 1, 'padding-bottom': 1, 'padding-left': 1, 'page-break-after': 1, 'page-break-before': 1, 'page-break-inside': 1, 'place-content': 1, 'place-items': 1, 'place-self': 1, position: 1, right: 1, 'row-gap': 1, 'scroll-margin': 1, 'scroll-margin-bottom': 1, 'scroll-margin-left': 1, 'scroll-margin-right': 1, 'scroll-margin-top': 1, 'stop-color': 1, 'stop-opacity': 1, stroke: 1, 'stroke-dasharray': 1, 'stroke-linecap': 1, 'stroke-linejoin': 1, 'stroke-opacity': 1, 'stroke-width': 1, 'table-layout': 1, 'text-align': 1, 'text-decoration': 1, 'text-decoration-color': 1, 'text-decoration-line': 1, 'text-decoration-style': 1, 'text-decoration-thickness': 1, 'text-transform': 1, 'text-underline-offset': 1, top: 1, transform: 1, 'transform-origin': 1, 'vertical-align': 1, visibility: 1, 'white-space': 1, widows: 1, width: 1, 'word-break': 1, 'word-wrap': 1, 'z-index': 1};
  function isSafeDeclVal(prop, val) {
    if (!val || val.length > 512 || /[;{}\\]/.test(val)) return false;
    if (prop === 'position') return SAFE_POSITION_RE.test(val);
    if (prop === 'content') return SAFE_CONTENT_RE.test(val);
    if (prop === 'grid-template-areas') return SAFE_GRID_AREAS_RE.test(val);
    if (prop === 'font-family') return SAFE_FONT_FAMILY_RE.test(val) && !UNSAFE_CSS_FONT_OR_SUPP.test(val);
    return !UNSAFE_STYLE_RE.test(val);
  }
  function parseSafeDecls(raw, inline) {
    var parts = [], start = 0, quote = '', depth = 0;
    for (var i = 0; i < raw.length; i++) {
      var ch = raw.charAt(i);
      if (quote) {
        if (ch === '\\' && i + 1 < raw.length) i++;
        else if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'") quote = ch;
      else if (ch === '(') depth++;
      else if (ch === ')') { if (depth === 0) return []; depth--; }
      else if (ch === ';' && depth === 0) { parts.push(raw.slice(start, i)); start = i + 1; }
    }
    if (quote || depth !== 0) return [];
    parts.push(raw.slice(start));
    var out = [];
    for (var j = 0; j < parts.length; j++) {
      var colon = parts[j].indexOf(':');
      if (colon <= 0) continue;
      var rp = parts[j].slice(0, colon).trim();
      var prop = rp.indexOf('--') === 0 ? rp : rp.toLowerCase();
      if (prop === 'content' && inline) continue;
      var customRe = inline ? SAFE_INLINE_CUSTOM_PROP_RE : SAFE_CUSTOM_PROP_RE;
      if (!STYLE_PROPS[prop] && !customRe.test(prop)) continue;
      var val = parts[j].slice(colon + 1).replace(/\s*!\s*important\s*$/i, '').trim();
      if (isSafeDeclVal(prop, val)) out.push([prop, val]);
    }
    return out;
  }
  function copyStyle(src, dst) {
    if (!dst.style) return;
    var decls = parseSafeDecls(src.getAttribute('style') || '', true);
    for (var i = 0; i < decls.length; i++) dst.style.setProperty(decls[i][0], decls[i][1]);
  }
  function stripCssComments(raw) {
    var out = '', quote = '';
    for (var i = 0; i < raw.length; i++) {
      var ch = raw.charAt(i);
      if (quote) {
        out += ch;
        if (ch === '\\' && i + 1 < raw.length) out += raw.charAt(++i);
        else if (ch === quote) quote = '';
        continue;
      }
      if (ch === '"' || ch === "'") { quote = ch; out += ch; }
      else if (ch === '/' && raw.charAt(i + 1) === '*') {
        var end = raw.indexOf('*/', i + 2);
        if (end < 0) return out;
        out += ' ';
        i = end + 1;
      } else out += ch;
    }
    return out;
  }
  function sanitizeSelector(raw) {
    var sel = raw.trim();
    if (!sel || sel.length > 1024 || UNSAFE_SELECTOR_RE.test(sel)) return null;
    var out = '', quote = '', bracket = 0, i = 0;
    while (i < sel.length) {
      var ch = sel.charAt(i);
      if (quote) { out += ch; if (ch === quote) quote = ''; i++; continue; }
      if (ch === '"' || ch === "'") { quote = ch; out += ch; i++; continue; }
      if (ch === '[') { bracket++; out += ch; i++; continue; }
      if (ch === ']') { if (bracket === 0) return null; bracket--; out += ch; i++; continue; }
      if (bracket === 0) {
        if (sel.indexOf(':root', i) === i) {
          var prevR = i > 0 ? sel.charAt(i - 1) : '', nextR = sel.charAt(i + 5);
          if ((!prevR || !/[A-Za-z0-9_-]/.test(prevR)) && (!nextR || !/[A-Za-z0-9_-]/.test(nextR))) {
            out += '#dezk-snap-html'; i += 5; continue;
          }
        }
        if (ch === '#') {
          var idM = sel.slice(i + 1).match(/^[A-Za-z0-9_-]{1,128}/);
          if (idM) { out += idM[0] === 'page' ? '#page' : '#pkp-' + idM[0]; i += 1 + idM[0].length; continue; }
        }
        var lw = sel.slice(i, i + 4).toLowerCase();
        if (lw === 'html' || lw === 'body') {
          var prevT = i > 0 ? sel.charAt(i - 1) : '', nextT = sel.charAt(i + 4);
          if ((!prevT || !/[A-Za-z0-9_.:#-]/.test(prevT)) && (!nextT || !/[A-Za-z0-9_-]/.test(nextT))) {
            out += lw === 'html' ? '#dezk-snap-html' : '#dezk-snap-body'; i += 4; continue;
          }
        }
      }
      out += ch; i++;
    }
    if (quote || bracket !== 0) return null;
    return out.trim() || null;
  }
  function parseCssBlocks(src, depth, state) {
    var out = [], i = 0;
    while (i < src.length && !state.truncated) {
      while (i < src.length && /\s/.test(src.charAt(i))) i++;
      if (i >= src.length) break;
      var hs = i, quote = '', paren = 0, found = '';
      while (i < src.length) {
        var ch = src.charAt(i);
        if (quote) { if (ch === '\\' && i + 1 < src.length) i++; else if (ch === quote) quote = ''; }
        else if (ch === '"' || ch === "'") quote = ch;
        else if (ch === '(') paren++;
        else if (ch === ')') { if (paren === 0) return out.join('\n'); paren--; }
        else if (ch === ';' && paren === 0) { found = ';'; break; }
        else if (ch === '{' && paren === 0) { found = '{'; break; }
        else if (ch === '}' && paren === 0) return out.join('\n');
        i++;
      }
      if (!found || quote || paren !== 0) return out.join('\n');
      var header = src.slice(hs, i).trim();
      i++;
      if (found === ';') continue;
      var bs = i, brace = 1; quote = '';
      while (i < src.length && brace > 0) {
        var bc = src.charAt(i);
        if (quote) { if (bc === '\\' && i + 1 < src.length) i++; else if (bc === quote) quote = ''; }
        else if (bc === '"' || bc === "'") quote = bc;
        else if (bc === '{') brace++;
        else if (bc === '}') { brace--; if (brace === 0) break; }
        i++;
      }
      if (brace !== 0 || quote) return out.join('\n');
      var body = src.slice(bs, i);
      i++;
      if (header.charAt(0) === '@') {
        var mm = header.match(/^@media\s+([\s\S]+)$/i);
        if (mm) {
          var mc = mm[1].trim();
          if (!SAFE_MEDIA_QUERY_RE.test(mc) || /prefers-color-scheme/i.test(mc)) continue;
          if (depth >= MAX_CSS_DEPTH || state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
          state.rules++;
          var mi = parseCssBlocks(body, depth + 1, state);
          if (state.truncated) break;
          if (mi) out.push('@media ' + mc + ' {\n' + mi + '\n}');
          continue;
        }
        var sm = header.match(/^@supports\s+([\s\S]+)$/i);
        if (sm) {
          var sc = sm[1].trim();
          if (!sc || sc.length > 256 || /[{};@\\<>"']/.test(sc) || UNSAFE_CSS_FONT_OR_SUPP.test(sc)) continue;
          if (depth >= MAX_CSS_DEPTH || state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
          state.rules++;
          var si = parseCssBlocks(body, depth + 1, state);
          if (state.truncated) break;
          if (si) out.push('@supports ' + sc + ' {\n' + si + '\n}');
          continue;
        }
        continue;
      }
      if (state.rules >= MAX_CSS_RULES) { state.truncated = true; break; }
      state.rules++;
      var sel = sanitizeSelector(header);
      if (!sel) continue;
      var decls = parseSafeDecls(body, false);
      if (!decls.length) continue;
      var rendered = [];
      for (var d = 0; d < decls.length; d++) rendered.push(decls[d][0] + ': ' + decls[d][1] + ';');
      out.push(sel + ' { ' + rendered.join(' ') + ' }');
    }
    return out.join('\n');
  }
  function sanitizeCss(css) {
    if (!css) return {css: '', truncated: false};
    if (css.length > MAX_CSS_BYTES) return {css: '', truncated: true};
    var state = {rules: 0, truncated: false};
    var out = parseCssBlocks(stripCssComments(css), 0, state);
    return state.truncated ? {css: '', truncated: true} : {css: out, truncated: false};
  }
  var MAX_DEPTH = 48;
  var MAX_NODES = 25000;
  function cloneSafe(node, depth, state, inSvg) {
    if (node.nodeType === 3) {
      if (depth > MAX_DEPTH || state.n >= MAX_NODES) { state.truncated = true; return null; }
      state.n++;
      return document.createTextNode(node.nodeValue || '');
    }
    if (node.nodeType !== 1) return null;
    var tag = node.tagName.toLowerCase();
    if (BLOCKED[tag]) return null;
    var isSvg = inSvg || tag === 'svg' || node.namespaceURI === SVG_NS;
    var target;
    if (isSvg) {
      var svgTag = SVG_TAGS[tag];
      if (!svgTag) return null;
      if (depth > MAX_DEPTH || state.n >= MAX_NODES) { state.truncated = true; return null; }
      state.n++;
      target = document.createElementNS(SVG_NS, svgTag);
      for (var i = 0; i < node.attributes.length; i++) {
        var a = node.attributes[i], lower = a.name.toLowerCase();
        if (lower === 'id') { if (ID_RE.test(a.value)) target.setAttribute('id', 'pkp-' + a.value); continue; }
        if (lower === 'style') { copyStyle(node, target); continue; }
        var canon = SVG_ATTRS[lower];
        if (!canon) continue;
        if (URL_REF_ATTRS[canon]) {
          var m = a.value.trim().match(LOCAL_URL_RE);
          if (m) { target.setAttribute(canon, 'url(#pkp-' + m[1] + ')'); continue; }
          if (/url\s*\(/i.test(a.value)) continue;
        }
        target.setAttribute(canon, a.value);
      }
    } else {
      if (!HTML_TAGS[tag]) return null;
      if (depth > MAX_DEPTH || state.n >= MAX_NODES) { state.truncated = true; return null; }
      state.n++;
      target = document.createElement(tag);
      for (var j = 0; j < node.attributes.length; j++) {
        var ha = node.attributes[j], hl = ha.name.toLowerCase();
        if (hl === 'id') { if (ID_RE.test(ha.value)) target.setAttribute('id', 'pkp-' + ha.value); continue; }
        if (hl === 'style') { copyStyle(node, target); continue; }
        if (tag === 'a' && hl === 'href') {
          var href = safeHref(ha.value);
          if (href) { target.setAttribute('href', href); target.setAttribute('rel', 'noopener noreferrer'); }
          continue;
        }
        if (tag === 'img' && hl === 'src') { if (DATA_IMG_RE.test(ha.value.trim())) target.setAttribute('src', ha.value.trim()); continue; }
        if (tag === 'img' && hl === 'alt') { target.setAttribute('alt', ha.value); continue; }
        if (HTML_ATTRS[hl]) target.setAttribute(hl, ha.value);
      }
    }
    for (var k = 0; k < node.childNodes.length; k++) {
      var child = cloneSafe(node.childNodes[k], depth + 1, state, isSvg && tag !== 'foreignobject');
      if (child) target.appendChild(child);
      if (state.truncated) break;
    }
    return target;
  }
  function sanitize(html) {
    var frag = document.createDocumentFragment();
    if (!html) return {fragment: frag, truncated: false};
    var doc = new DOMParser().parseFromString(html, 'text/html');
    var state = {n: 0, truncated: false};
    for (var i = 0; i < doc.body.childNodes.length; i++) {
      var c = cloneSafe(doc.body.childNodes[i], 0, state, false);
      if (c) frag.appendChild(c);
      if (state.truncated) break;
    }
    return {fragment: frag, truncated: state.truncated};
  }
  function safeHref(raw) {
    var v = String(raw || '').trim();
    if (!v) return null;
    if (v.charAt(0) === '#') return ID_RE.test(v.slice(1)) ? '#pkp-' + v.slice(1) : '#';
    try {
      var u = new URL(v);
      return u.protocol === 'https:' && !u.username && !u.password ? u.href : null;
    } catch (e) { return null; }
  }
  var SHADOW_TOKENS = ':host{color-scheme:light!important;--pk-bg:#ffffff;--pk-panel:#ffffff;--pk-surface:#f7f7f5;--pk-surface-hover:#f0f1f4;--pk-surface-active:#e6e8ec;--pk-line:#d4d7dc;--pk-line-soft:#e6e8ec;--pk-text:#111827;--pk-muted:#4b5563;--pk-accent:#0f6282;--pk-accent-bg:#eef7fa;--pk-on-accent:#ffffff;--pk-good:#166534;--pk-good-bg:#ecfdf3;--pk-warning:#92400e;--pk-warning-bg:#fef7ec;--pk-bad:#991b1b;--pk-bad-bg:#fef2f2;--pk-shadow:none;--pk-s0:#0f6282;--pk-s0-bg:#eef7fa;--pk-s1:#92400e;--pk-s1-bg:#fef7ec;--pk-s2:#5b21b6;--pk-s2-bg:#f5f3ff;--pk-s3:#166534;--pk-s3-bg:#ecfdf3;--pk-s4:#9d174d;--pk-s4-bg:#fdf2f8;--pk-s5:#4d5f1e;--pk-s5-bg:#f5f7ec;--pk-s6:#3730a3;--pk-s6-bg:#eef2ff;--pk-sans:ui-sans-serif,system-ui,sans-serif;--pk-mono:ui-monospace,SFMono-Regular,Menlo,monospace;background:#ffffff;color:#111827;font:14px/1.55 var(--pk-sans)}*,*::before,*::after{box-sizing:border-box;-webkit-print-color-adjust:exact!important;print-color-adjust:exact!important}#dezk-snap-html,#dezk-snap-body,#page{max-width:none;margin:0;padding:0}';
  var SHADOW_OVERRIDES = '@media print{#dezk-snap-html,#dezk-snap-body,#page{max-width:none;padding:0;margin:0}.pk-flow-scroll,.pk-table-scroll{overflow:visible!important;max-height:none!important}.pk-flow svg{width:100%;max-width:100%;height:auto}.pk-jump-nav,.pk-search,.pk-tabs button[aria-selected=false],.pk-segmented-btn[aria-pressed=false]{display:none!important}h1,h2,h3,h4{break-after:avoid;page-break-after:avoid}.pk-flow,.pk-card,.pk-callout,.pk-chart,.pk-stat,.pk-table tr,figure{break-inside:avoid;page-break-inside:avoid}.pk-table thead{display:table-header-group}}';
  function readPageKitCss() {
    var link = document.getElementById('published-page-kit-css');
    try {
      var sheet = link && link.sheet;
      if (!sheet || !sheet.cssRules) return '';
      var out = [];
      for (var i = 0; i < sheet.cssRules.length; i++) out.push(sheet.cssRules[i].cssText);
      return out.join('\n');
    } catch (e) { return ''; }
  }
  var activePrintCleanup = null;
  // The browser's print dialog also offers Save as PDF.
  document.getElementById('published-print').addEventListener('click', function () {
    status.textContent = '';
    if (!sent || closed || !frame.contentWindow) { window.print(); return; }
    var id = String(Date.now()) + '-' + Math.random().toString(36).slice(2);
    var done = false;
    var timer = window.setTimeout(function () {
      if (done) return;
      done = true;
      window.removeEventListener('message', onSnapshot);
      window.print();
    }, 2000);
    function onSnapshot(event) {
      if (event.source !== frame.contentWindow || event.origin !== 'null') return;
      var msg = event.data || {};
      if (msg.type !== 'page-print-snapshot' || msg.id !== id) return;
      window.removeEventListener('message', onSnapshot);
      if (done) return;
      done = true;
      window.clearTimeout(timer);
      if (msg.truncated) { status.textContent = 'This page is too large to export as a complete PDF.'; return; }
      if (typeof msg.html !== 'string' || !msg.html.trim()) { window.print(); return; }
      var sanitized = sanitize(msg.html);
      var sanitizedCss = sanitizeCss(typeof msg.css === 'string' ? msg.css : '');
      if (sanitized.truncated || sanitizedCss.truncated) { status.textContent = 'This page is too large to export as a complete PDF.'; return; }
      if (activePrintCleanup) activePrintCleanup();
      var oldRoot = document.getElementById('dezk-page-print-root');
      if (oldRoot) oldRoot.remove();
      var root = document.createElement('div');
      root.id = 'dezk-page-print-root';
      var shadow = root.attachShadow({mode: 'open'});
      var inlinePageKit = readPageKitCss();
      var linkClone = null;
      if (!inlinePageKit) {
        var linkEl = document.getElementById('published-page-kit-css');
        var linkHref = linkEl ? linkEl.getAttribute('href') : null;
        if (linkHref) {
          linkClone = document.createElement('link');
          linkClone.rel = 'stylesheet';
          linkClone.href = linkHref;
          shadow.appendChild(linkClone);
        }
      }
      var shadowStyle = document.createElement('style');
      shadowStyle.textContent = [inlinePageKit, SHADOW_TOKENS, sanitizedCss.css, SHADOW_OVERRIDES].filter(Boolean).join('\n');
      var snapHtml = document.createElement('div');
      snapHtml.id = 'dezk-snap-html';
      var snapBody = document.createElement('div');
      snapBody.id = 'dezk-snap-body';
      var main = document.createElement('main');
      main.id = 'page';
      main.appendChild(sanitized.fragment);
      var prevTitle = document.title;
      var snapTitle = typeof msg.title === 'string' ? msg.title.trim() : '';
      if (!main.querySelector('h1') && (snapTitle || prevTitle)) {
        var header = document.createElement('header');
        header.className = 'pk-page-head';
        var h1 = document.createElement('h1');
        h1.textContent = snapTitle || prevTitle;
        header.appendChild(h1);
        main.insertBefore(header, main.firstChild);
      }
      snapBody.appendChild(main);
      snapHtml.appendChild(snapBody);
      shadow.appendChild(shadowStyle);
      shadow.appendChild(snapHtml);
      document.body.appendChild(root);
      if (snapTitle) document.title = snapTitle;
      document.documentElement.classList.add('printing-page');
      var printStarted = false;
      var fallbackTimer = 0;
      function cleanup() {
        window.clearTimeout(fallbackTimer);
        window.removeEventListener('afterprint', cleanup);
        activePrintCleanup = null;
        root.remove();
        document.documentElement.classList.remove('printing-page');
        document.title = prevTitle;
      }
      function startPrint() {
        if (printStarted || activePrintCleanup !== cleanup) return;
        printStarted = true;
        window.clearTimeout(fallbackTimer);
        window.print();
      }
      activePrintCleanup = cleanup;
      window.addEventListener('afterprint', cleanup);
      if (linkClone) {
        linkClone.addEventListener('load', startPrint, {once: true});
        linkClone.addEventListener('error', startPrint, {once: true});
        fallbackTimer = window.setTimeout(startPrint, 1500);
      } else {
        startPrint();
      }
    }
    window.addEventListener('message', onSnapshot);
    frame.contentWindow.postMessage({type: 'page-print-request', id: id}, '*');
  });
  var dark = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches;
  var tokens = dark
    ? {'--pk-bg': '#15181d', '--pk-panel': '#1b1f25', '--pk-line': '#2c313a', '--pk-text': '#eef1f4', '--pk-muted': '#a2a9b4', '--pk-accent': '#5cc8e8', '--pk-on-accent': '#0b1014'}
    : {'--pk-bg': '#f7f7f5', '--pk-panel': '#ffffff', '--pk-line': '#d8dbe0', '--pk-text': '#1d2128', '--pk-muted': '#5d6470', '--pk-accent': '#0a6f8c', '--pk-on-accent': '#ffffff'};
  var frame = document.createElement('iframe');
  frame.src = '/pages/frame/';
  frame.title = document.title;
  frame.setAttribute('sandbox', 'allow-scripts');
  frame.setAttribute('referrerpolicy', 'no-referrer');
  frame.setAttribute('allow', '');
  var loads = 0, sent = false, closed = false;
  var LINK_LIMIT = 2048;
  var CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
  var IPV4_LIKE = /^(?:\d{1,3}|0x[0-9a-f]+)(?:\.(?:\d{1,3}|0x[0-9a-f]+)){0,3}$/i;
  var DEFAULT_LINK_POLICY = {mode: 'blocked', allow: [], deny: [], copy_allowed: false, reason: 'External links are blocked by your company policy.'};
  function isStringArray(items) {
    if (!Array.isArray(items)) return false;
    for (var i = 0; i < items.length; i++) {
      if (typeof items[i] !== 'string') return false;
    }
    return true;
  }
  function normalizeList(items) {
    var out = [];
    for (var i = 0; i < items.length; i++) {
      var cleaned = items[i].trim().toLowerCase().replace(/\.+$/, '');
      if (cleaned) out.push(cleaned);
    }
    return out;
  }
  function normalizeLinkPolicy(raw) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return DEFAULT_LINK_POLICY;
    if (raw.mode !== 'allow-all' && raw.mode !== 'allowlist' && raw.mode !== 'confirm' && raw.mode !== 'blocked') {
      return DEFAULT_LINK_POLICY;
    }
    if (!isStringArray(raw.allow) || !isStringArray(raw.deny)) return DEFAULT_LINK_POLICY;
    if (typeof raw.copy_allowed !== 'boolean' || typeof raw.reason !== 'string') return DEFAULT_LINK_POLICY;
    return {
      mode: raw.mode,
      allow: normalizeList(raw.allow),
      deny: normalizeList(raw.deny),
      copy_allowed: raw.mode === 'blocked' ? false : raw.copy_allowed,
      reason: raw.reason.slice(0, 300)
    };
  }
  var linkPolicy = normalizeLinkPolicy(page.links);
  function hostMatches(hostname, pattern) {
    var host = String(hostname || '').trim().toLowerCase().replace(/\.+$/, '');
    var pat = String(pattern || '').trim().toLowerCase().replace(/\.+$/, '');
    if (!host || !pat) return false;
    if (pat.indexOf('*.') === 0) {
      var suffix = pat.slice(1);
      var bare = pat.slice(2);
      return bare.length > 0 && host.slice(-suffix.length) === suffix && host !== bare;
    }
    return host === pat;
  }
  function isIpOrLocal(hostname) {
    var clean = String(hostname || '').trim().toLowerCase().replace(/\.+$/, '');
    if (!clean || clean === 'localhost' || clean.slice(-10) === '.localhost') return true;
    if (clean.charAt(0) === '[' || clean.indexOf(':') >= 0) return true;
    return IPV4_LIKE.test(clean);
  }
  var MAX_DATA_DEPTH = 16, MAX_DATA_NODES = 50000, MAX_DATA_URLS = 5000;
  function extractDataUrls(root) {
    var urls = Object.create(null), count = 0, visited = 0;
    var stack = [{value: root, depth: 0}];
    while (stack.length > 0 && visited < MAX_DATA_NODES && count < MAX_DATA_URLS) {
      var cur = stack.pop();
      visited += 1;
      var val = cur.value;
      if (typeof val === 'string') {
        if (val.indexOf('https://') === 0 && val.length <= LINK_LIMIT && !CONTROL_CHARS.test(val)) {
          try {
            var parsed = new URL(val);
            if (parsed.protocol === 'https:' && !parsed.username && !parsed.password && !isIpOrLocal(parsed.hostname)) {
              if (!urls[parsed.href]) { urls[parsed.href] = true; count += 1; }
            }
          } catch (e) {}
        }
        continue;
      }
      if (cur.depth >= MAX_DATA_DEPTH || !val || typeof val !== 'object') continue;
      if (Array.isArray(val)) {
        for (var i = 0; i < val.length; i++) stack.push({value: val[i], depth: cur.depth + 1});
      } else {
        var keys = Object.keys(val);
        for (var k = 0; k < keys.length; k++) stack.push({value: val[keys[k]], depth: cur.depth + 1});
      }
    }
    return urls;
  }
  var dataUrls = extractDataUrls(page.data);
  function evaluateLink(value) {
    if (typeof value !== 'string' || !value.trim()) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'This link is empty or invalid.'};
    }
    if (value.length > LINK_LIMIT) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'This link exceeds the ' + LINK_LIMIT + '-character limit.'};
    }
    if (CONTROL_CHARS.test(value)) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'This link contains invalid control characters.'};
    }
    var url;
    try { url = new URL(value); } catch (e) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'This link is not a valid address.'};
    }
    if (url.protocol !== 'https:') {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'Only https:// links can be opened from dashboards.'};
    }
    if (url.username || url.password) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'Links with embedded credentials are not allowed.'};
    }
    var hostname = url.hostname.trim().toLowerCase().replace(/\.+$/, '');
    if (isIpOrLocal(hostname)) {
      return {action: 'blocked', copyAllowed: false, href: null, reason: 'Links to local or IP-literal addresses are not allowed.'};
    }
    if (linkPolicy.mode === 'blocked') {
      return {action: 'blocked', copyAllowed: false, href: url.href,
        reason: linkPolicy.reason || 'Your company policy blocks external links from dashboards.'};
    }
    for (var d = 0; d < linkPolicy.deny.length; d++) {
      if (hostMatches(hostname, linkPolicy.deny[d])) {
        return {action: 'blocked', copyAllowed: false, href: url.href,
          reason: 'Your company security policy blocks ' + hostname + '.'};
      }
    }
    if (linkPolicy.mode === 'confirm') {
      return {action: 'confirm', copyAllowed: !!linkPolicy.copy_allowed, href: url.href,
        reason: 'This page asks to open this address in a new tab:'};
    }
    var trusted = false;
    for (var a = 0; a < linkPolicy.allow.length; a++) {
      if (hostMatches(hostname, linkPolicy.allow[a])) { trusted = true; break; }
    }
    if (linkPolicy.mode === 'allowlist' && !trusted) {
      return {action: 'blocked', copyAllowed: !!linkPolicy.copy_allowed, href: url.href,
        reason: hostname + " is not on your company's allowed network list."};
    }
    if (trusted && dataUrls[url.href]) {
      return {action: 'open', copyAllowed: !!linkPolicy.copy_allowed, href: url.href, reason: ''};
    }
    return {action: 'confirm', copyAllowed: !!linkPolicy.copy_allowed, href: url.href,
      reason: 'This page asks to open this address in a new tab:'};
  }
  function activationState() {
    if (!navigator.userActivation || typeof navigator.userActivation.isActive !== 'boolean') return null;
    return navigator.userActivation.isActive;
  }
  var linkBanner = null;
  function clearLinkBanner() {
    if (linkBanner) { linkBanner.remove(); linkBanner = null; }
  }
  function showLinkBanner(kind, href, reason, copyAllowed) {
    if (linkBanner) return;
    var box = document.createElement('div');
    box.className = 'published-link-banner';
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', kind === 'blocked' ? 'Blocked dashboard link' : kind === 'copy' ? 'Copy a link from this page' : 'Open a link from this page');
    var p = document.createElement('p');
    p.className = 'note';
    p.textContent = reason;
    box.appendChild(p);
    if (href) {
      var code = document.createElement('code');
      code.className = 'published-link-code';
      code.textContent = href;
      box.appendChild(code);
    }
    var actions = document.createElement('div');
    actions.className = 'published-link-actions';
    if (kind === 'confirm' && href) {
      var open = document.createElement('a');
      open.className = 'published-print';
      open.href = href;
      open.target = '_blank';
      open.rel = 'noopener noreferrer';
      open.textContent = 'Open in new tab';
      open.addEventListener('click', clearLinkBanner);
      actions.appendChild(open);
    }
    if (copyAllowed && href) {
      var copy = document.createElement('button');
      copy.type = 'button';
      copy.className = 'published-print';
      copy.textContent = 'Copy link';
      copy.addEventListener('click', function () {
        if (!navigator.clipboard || !navigator.clipboard.writeText) { copy.textContent = 'Copy failed'; return; }
        navigator.clipboard.writeText(href).then(function () {
          copy.textContent = 'Copied';
        }).catch(function () {
          copy.textContent = 'Copy failed';
        });
      });
      actions.appendChild(copy);
    }
    var dismiss = document.createElement('button');
    dismiss.type = 'button';
    dismiss.className = 'published-print';
    dismiss.textContent = 'Dismiss';
    dismiss.addEventListener('click', clearLinkBanner);
    actions.appendChild(dismiss);
    box.appendChild(actions);
    host.parentNode.insertBefore(box, host.nextSibling);
    linkBanner = box;
  }
  function close(message) {
    if (closed) return;
    closed = true;
    clearLinkBanner();
    frame.remove();
    status.textContent = message;
  }
  frame.addEventListener('load', function () {
    loads += 1;
    if (loads > 1) close('This page tried to open another address, so it was closed.');
    else frame.contentWindow.postMessage({type: 'page-ping'}, '*');
  });
  window.addEventListener('message', function (event) {
    if (closed || event.source !== frame.contentWindow || event.origin !== 'null') return;
    var data = event.data || {};
    if (data.type === 'page-ready' && !sent) {
      sent = true;
      status.textContent = '';
      frame.contentWindow.postMessage({type: 'page-init', module: page.module, data: page.data, tokens: tokens, scheme: dark ? 'dark' : 'light', copyAllowed: linkPolicy.copy_allowed}, '*');
    } else if (data.type === 'page-height' && isFinite(data.height)) {
      frame.style.height = Math.min(2400, Math.max(160, Math.ceil(data.height))) + 'px';
    } else if (data.type === 'page-failed' && typeof data.message === 'string') {
      status.textContent = 'The page stopped with an error: ' + data.message.slice(0, 300);
    } else if (data.type === 'page-open') {
      var active = activationState();
      if (active === false || document.activeElement !== frame) return;
      var decision = evaluateLink(data.href);
      if (decision.action === 'open' && decision.href) {
        if (active === true) {
          // HTML spec mandates window.open(..., 'noopener,noreferrer') returns null even on success.
          window.open(decision.href, '_blank', 'noopener,noreferrer');
          return;
        }
        showLinkBanner('confirm', decision.href, 'This page asks to open this address in a new tab:', decision.copyAllowed);
      } else if (decision.action === 'confirm' && decision.href) {
        showLinkBanner('confirm', decision.href, decision.reason, decision.copyAllowed);
      } else {
        showLinkBanner('blocked', decision.href, decision.reason, decision.copyAllowed);
      }
    } else if (data.type === 'page-copy') {
      var copyActive = activationState();
      if (copyActive === false || document.activeElement !== frame) return;
      var copyDecision = evaluateLink(data.href);
      if (copyDecision.href && copyDecision.copyAllowed) {
        if (copyActive === null) {
          showLinkBanner('copy', copyDecision.href, 'Copy this link below:', true);
          return;
        }
        if (!navigator.clipboard || !navigator.clipboard.writeText) {
          showLinkBanner('copy', copyDecision.href, 'Clipboard access is unavailable. Copy this link manually:', true);
          return;
        }
        navigator.clipboard.writeText(copyDecision.href).then(function () {
          if (!closed && frame.contentWindow) frame.contentWindow.postMessage({type: 'page-copy-result', href: copyDecision.href, ok: true}, '*');
          status.textContent = 'Link copied.';
          window.setTimeout(function () { if (status.textContent === 'Link copied.') status.textContent = ''; }, 1500);
        }).catch(function () {
          if (!closed && frame.contentWindow) frame.contentWindow.postMessage({type: 'page-copy-result', href: copyDecision.href, ok: false}, '*');
          showLinkBanner('copy', copyDecision.href, 'Could not copy automatically. Copy this link manually:', true);
        });
      } else {
        showLinkBanner('blocked', copyDecision.href, copyDecision.reason, false);
      }
    } else if (data.type === 'page-left') {
      close('This page tried to open another address, so it was closed.');
    }
  });
  host.appendChild(frame);
  // A page that follows its file asks for its version every 30 seconds while the tab shows.
  // A new version does not reset the running page; the reader reloads it.
  if (typeof page.check === 'string' && typeof page.version === 'string') {
    var updated = document.createElement('p');
    updated.className = 'note';
    updated.setAttribute('role', 'status');
    host.parentNode.insertBefore(updated, host);
    var timer = window.setInterval(function () {
      if (document.hidden) return;
      fetch(page.check, {cache: 'no-store', headers: {Accept: 'application/json'}}).then(function (response) {
        if (response.status === 404) {
          window.clearInterval(timer);
          updated.textContent = 'This page is no longer shared.';
          return null;
        }
        return response.ok ? response.json() : null;
      }).then(function (value) {
        if (!value || typeof value.version !== 'string' || value.version === page.version) return;
        window.clearInterval(timer);
        updated.textContent = 'This page was updated. ';
        var reload = document.createElement('button');
        reload.type = 'button';
        reload.textContent = 'Reload';
        reload.addEventListener('click', function () { window.location.reload(); });
        updated.appendChild(reload);
      }).catch(function () {});
    }, 30000);
  }
}());
