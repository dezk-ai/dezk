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
  // The browser's print dialog also offers Save as PDF.
  document.getElementById('published-print').addEventListener('click', function () { window.print(); });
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
