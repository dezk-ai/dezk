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
  var UNSAFE_STYLE_RE = /url\s*\(|image-set\s*\(|-webkit-image-set\s*\(|cross-fade\s*\(|element\s*\(|paint\s*\(|src\s*\(|expression\s*\(|@import|javascript:|behavior\s*:|-moz-binding|["'<>{}]/i;
  var BLOCKED = {script: 1, style: 1, iframe: 1, object: 1, embed: 1, form: 1, input: 1, textarea: 1, select: 1, option: 1, noscript: 1, template: 1, foreignobject: 1};
  var HTML_TAGS = {main: 1, section: 1, article: 1, header: 1, footer: 1, nav: 1, aside: 1, div: 1, span: 1, p: 1, h1: 1, h2: 1, h3: 1, h4: 1, h5: 1, h6: 1, ul: 1, ol: 1, li: 1, dl: 1, dt: 1, dd: 1, table: 1, thead: 1, tbody: 1, tfoot: 1, tr: 1, th: 1, td: 1, caption: 1, colgroup: 1, col: 1, figure: 1, figcaption: 1, blockquote: 1, pre: 1, code: 1, strong: 1, b: 1, em: 1, i: 1, small: 1, sub: 1, sup: 1, mark: 1, br: 1, hr: 1, time: 1, abbr: 1, kbd: 1, a: 1, button: 1, label: 1, details: 1, summary: 1, img: 1};
  var SVG_TAGS = {svg: 'svg', g: 'g', path: 'path', rect: 'rect', circle: 'circle', ellipse: 'ellipse', line: 'line', polyline: 'polyline', polygon: 'polygon', text: 'text', tspan: 'tspan', defs: 'defs', marker: 'marker', clippath: 'clipPath', lineargradient: 'linearGradient', radialgradient: 'radialGradient', stop: 'stop', title: 'title', desc: 'desc'};
  var HTML_ATTRS = {'class': 1, colspan: 1, rowspan: 1, scope: 1, 'aria-selected': 1, 'aria-pressed': 1, 'aria-label': 1, role: 1, open: 1, datetime: 1, title: 1};
  var SVG_ATTRS = {viewbox: 'viewBox', width: 'width', height: 'height', x: 'x', y: 'y', x1: 'x1', y1: 'y1', x2: 'x2', y2: 'y2', cx: 'cx', cy: 'cy', r: 'r', rx: 'rx', ry: 'ry', dx: 'dx', dy: 'dy', d: 'd', points: 'points', transform: 'transform', fill: 'fill', 'fill-opacity': 'fill-opacity', 'fill-rule': 'fill-rule', stroke: 'stroke', 'stroke-width': 'stroke-width', 'stroke-dasharray': 'stroke-dasharray', 'stroke-linecap': 'stroke-linecap', 'stroke-linejoin': 'stroke-linejoin', 'stroke-opacity': 'stroke-opacity', opacity: 'opacity', 'text-anchor': 'text-anchor', 'dominant-baseline': 'dominant-baseline', 'font-size': 'font-size', 'font-weight': 'font-weight', 'font-family': 'font-family', 'marker-end': 'marker-end', 'marker-start': 'marker-start', markerwidth: 'markerWidth', markerheight: 'markerHeight', refx: 'refX', refy: 'refY', orient: 'orient', 'class': 'class', 'clip-path': 'clip-path', offset: 'offset', 'stop-color': 'stop-color', 'stop-opacity': 'stop-opacity', preserveaspectratio: 'preserveAspectRatio', gradientunits: 'gradientUnits', gradienttransform: 'gradientTransform', clippathunits: 'clipPathUnits', 'aria-label': 'aria-label', role: 'role'};
  var URL_REF_ATTRS = {'marker-end': 1, 'marker-start': 1, 'clip-path': 1, fill: 1, stroke: 1};
  var STYLE_PROPS = {'align-content': 1, 'align-items': 1, 'align-self': 1, 'background-color': 1, border: 1, 'border-top': 1, 'border-right': 1, 'border-bottom': 1, 'border-left': 1, 'border-top-width': 1, 'border-right-width': 1, 'border-bottom-width': 1, 'border-left-width': 1, 'border-top-style': 1, 'border-right-style': 1, 'border-bottom-style': 1, 'border-left-style': 1, 'border-top-color': 1, 'border-right-color': 1, 'border-bottom-color': 1, 'border-left-color': 1, 'border-color': 1, 'border-radius': 1, 'border-style': 1, 'border-width': 1, 'border-top-left-radius': 1, 'border-top-right-radius': 1, 'border-bottom-right-radius': 1, 'border-bottom-left-radius': 1, 'box-shadow': 1, color: 1, 'column-gap': 1, display: 1, fill: 1, 'fill-opacity': 1, flex: 1, 'flex-basis': 1, 'flex-direction': 1, 'flex-flow': 1, 'flex-grow': 1, 'flex-shrink': 1, 'flex-wrap': 1, 'font-family': 1, 'font-size': 1, 'font-style': 1, 'font-variant-numeric': 1, 'font-weight': 1, gap: 1, 'grid-column': 1, 'grid-column-start': 1, 'grid-column-end': 1, 'grid-row': 1, 'grid-row-start': 1, 'grid-row-end': 1, 'grid-template-columns': 1, 'grid-template-rows': 1, height: 1, 'justify-content': 1, 'justify-items': 1, 'justify-self': 1, 'letter-spacing': 1, 'line-height': 1, 'list-style': 1, 'list-style-type': 1, 'list-style-position': 1, margin: 1, 'margin-top': 1, 'margin-right': 1, 'margin-bottom': 1, 'margin-left': 1, 'max-height': 1, 'max-width': 1, 'min-height': 1, 'min-width': 1, opacity: 1, overflow: 1, 'overflow-wrap': 1, 'overflow-x': 1, 'overflow-y': 1, padding: 1, 'padding-top': 1, 'padding-right': 1, 'padding-bottom': 1, 'padding-left': 1, 'place-items': 1, 'row-gap': 1, 'stop-color': 1, 'stop-opacity': 1, stroke: 1, 'stroke-opacity': 1, 'stroke-width': 1, 'text-align': 1, 'text-decoration': 1, 'text-decoration-line': 1, 'text-transform': 1, 'vertical-align': 1, visibility: 1, 'white-space': 1, width: 1, 'word-break': 1};
  function safeHref(raw) {
    var v = String(raw || '').trim();
    if (!v) return null;
    if (v.charAt(0) === '#') return ID_RE.test(v.slice(1)) ? '#pkp-' + v.slice(1) : '#';
    try {
      var u = new URL(v);
      return u.protocol === 'https:' && !u.username && !u.password ? u.href : null;
    } catch (e) { return null; }
  }
  function copyStyle(src, dst) {
    if (!src.style || !dst.style) return;
    for (var i = 0; i < src.style.length; i++) {
      var prop = src.style[i];
      if (!prop || (!STYLE_PROPS[prop] && !/^--pk-[a-z0-9-]{1,32}$/.test(prop))) continue;
      var val = src.style.getPropertyValue(prop).trim();
      if (!val || val.length > 512 || UNSAFE_STYLE_RE.test(val)) continue;
      dst.style.setProperty(prop, val, src.style.getPropertyPriority(prop));
    }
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
  var activePrintCleanup = null;
  // The browser's print dialog also offers Save as PDF.
  document.getElementById('published-print').addEventListener('click', function () {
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
      if (sanitized.truncated) { status.textContent = 'This page is too large to export as a complete PDF.'; return; }
      if (activePrintCleanup) activePrintCleanup();
      var oldRoot = document.getElementById('dezk-page-print-root');
      if (oldRoot) oldRoot.remove();
      var root = document.createElement('div');
      root.id = 'dezk-page-print-root';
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
      root.appendChild(main);
      document.body.appendChild(root);
      if (snapTitle) document.title = snapTitle;
      document.documentElement.classList.add('printing-page');
      function cleanup() {
        window.removeEventListener('afterprint', cleanup);
        activePrintCleanup = null;
        root.remove();
        document.documentElement.classList.remove('printing-page');
        document.title = prevTitle;
      }
      activePrintCleanup = cleanup;
      window.addEventListener('afterprint', cleanup);
      window.print();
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
  function close(message) {
    if (closed) return;
    closed = true;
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
      frame.contentWindow.postMessage({type: 'page-init', module: page.module, data: page.data, tokens: tokens, scheme: dark ? 'dark' : 'light'}, '*');
    } else if (data.type === 'page-height' && isFinite(data.height)) {
      frame.style.height = Math.min(2400, Math.max(160, Math.ceil(data.height))) + 'px';
    } else if (data.type === 'page-failed' && typeof data.message === 'string') {
      status.textContent = 'The page stopped with an error: ' + data.message.slice(0, 300);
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
