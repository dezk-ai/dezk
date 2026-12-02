/* The bootstrap of the frame that runs an HTML file (ADR 0224). The frame is a fixed
 * platform document with an opaque origin and no network. Its guards start before the file
 * does, as in the page frame: `beforeunload` tells the chat page, which removes the frame,
 * and the WebRTC constructors go. It parses the file in this document, so `document.open`
 * does not erase the guard. It sends the parent only that it is ready, a short failure,
 * and that it tried to leave. These are application guards, not a boundary. */
'use strict';
(() => {
  const parent = window.parent;
  let started = false;
  window.addEventListener('beforeunload', () => parent.postMessage({type: 'page-left'}, '*'));
  for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection', 'RTCDataChannel', 'RTCSessionDescription', 'RTCIceCandidate']) {
    try { delete window[name]; } catch { /* a missing name is fine */ }
    try { Object.defineProperty(window, name, {value: undefined, configurable: false, writable: false}); } catch { /* already gone */ }
  }
  // DOMParser marks its scripts as already run, so each one is made again, in order, once
  // the whole file is in this document.
  function run(html) {
    const parsed = new DOMParser().parseFromString(html, 'text/html');
    for (const attribute of parsed.documentElement.attributes) document.documentElement.setAttribute(attribute.name, attribute.value);
    document.head.replaceWith(document.adoptNode(parsed.head));
    document.body.replaceWith(document.adoptNode(parsed.body));
    for (const old of [...document.querySelectorAll('script')]) {
      if (!old.isConnected) continue;
      const script = document.createElement('script');
      for (const attribute of old.attributes) script.setAttribute(attribute.name, attribute.value);
      script.text = old.text;
      old.replaceWith(script);
    }
    // The file's own document has finished loading by now, so a handler for these runs once.
    document.dispatchEvent(new Event('DOMContentLoaded', {bubbles: true}));
    window.dispatchEvent(new Event('load'));
  }
  window.addEventListener('message', event => {
    if (event.source !== parent) return;
    if (event.data?.type === 'page-ping' && !started) parent.postMessage({type: 'page-ready'}, '*');
    else if (event.data?.type === 'html-init' && !started && typeof event.data.html === 'string') {
      started = true;
      try { run(event.data.html); }
      catch { parent.postMessage({type: 'page-failed', message: 'The page could not start.'}, '*'); }
    }
  });
  parent.postMessage({type: 'page-ready'}, '*');
})();
