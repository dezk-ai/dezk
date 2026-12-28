/* The opaque-origin desktop frame. The build bundles it with noVNC into one classic script, because a module
 * script of a sandboxed frame loads with CORS and so needs an Access-Control-Allow-Origin header. */
import RFB from '@novnc/novnc';
import {h264Checked} from '@novnc/novnc/core/util/browser.js';

const LIMIT = 4 * 1024 * 1024;
let initialized = false;
window.addEventListener('message', async event => {
    if (initialized || event.source !== parent || event.data?.type !== 'desktop-channel' || event.ports.length !== 1) return;
    initialized = true;
    const port = event.ports[0];
    const raw = {
        readyState: 0, binaryType: 'arraybuffer', protocol: '',
        onopen: null, onmessage: null, onerror: null, onclose: null,
        send(value) {
            const bytes = value instanceof ArrayBuffer ? value.slice(0) : value.buffer.slice(value.byteOffset, value.byteOffset + value.byteLength);
            if (bytes.byteLength > LIMIT || raw.readyState !== 1) return raw.close();
            port.postMessage({type: 'input', bytes}, [bytes]);
        },
        close() {
            if (raw.readyState === 3) return;
            raw.readyState = 3;
            port.postMessage({type: 'close'});
        },
    };
    const screen = document.getElementById('screen');
    const watching = event.data.view_only === true;
    // The port keeps its messages until its handler is set, so nothing is lost during this check.
    await h264Checked;
    const rfb = new RFB(screen, raw, {shared: watching});
    rfb.viewOnly = watching;
    let pointer = null, shape = null;
    let cleanupCursor = () => {};
    const cursor = watching ? document.createElement('img') : null;
    const canvas = screen.querySelector('canvas');
    // One-shot pixelation reveal when live framebuffer pixels first paint.
    // All sampling canvases stay detached so locator('canvas') stays strict (1 node).
    const REVEAL_WIDTHS = [24, 40, 68, 112, 184, 300];
    const REVEAL_STEP_MS = 65;
    let connected = false, revealed = false, revealRaf = 0;
    let revealTimers = [], revealImg = null, revealResize = null;
    let probeCanvas = null, probeCtx = null;
    const cleanupReveal = () => {
        if (revealRaf) { cancelAnimationFrame(revealRaf); revealRaf = 0; }
        for (const id of revealTimers) clearTimeout(id);
        revealTimers = [];
        revealResize?.disconnect();
        revealResize = null;
        revealImg?.remove();
        revealImg = null;
    };
    const hasPixels = () => {
        if (!canvas || !canvas.width || !canvas.height) return false;
        try {
            if (!probeCanvas) {
                probeCanvas = document.createElement('canvas');
                probeCanvas.width = 8;
                probeCanvas.height = 6;
                probeCtx = probeCanvas.getContext('2d', {willReadFrequently: true}) || probeCanvas.getContext('2d');
            }
            if (!probeCtx) return false;
            probeCtx.imageSmoothingEnabled = true;
            probeCtx.clearRect(0, 0, 8, 6);
            probeCtx.drawImage(canvas, 0, 0, 8, 6);
            const data = probeCtx.getImageData(0, 0, 8, 6).data;
            for (let i = 3; i < data.length; i += 4) if (data[i] > 0) return true;
        } catch (_) { return false; }
        return false;
    };
    const syncRevealBox = () => {
        if (!revealImg || !canvas) return;
        const box = canvas.getBoundingClientRect(), base = screen.getBoundingClientRect();
        revealImg.style.left = `${box.left - base.left}px`;
        revealImg.style.top = `${box.top - base.top}px`;
        revealImg.style.width = `${box.width}px`;
        revealImg.style.height = `${box.height}px`;
    };
    const startPixelReveal = () => {
        if (revealed || !canvas || !canvas.width || !canvas.height) return;
        revealed = true;
        if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
        const sampler = document.createElement('canvas');
        const ctx = sampler.getContext('2d');
        if (!ctx) return;
        revealImg = document.createElement('img');
        revealImg.className = 'pixel-reveal';
        revealImg.alt = '';
        revealImg.setAttribute('aria-hidden', 'true');
        screen.append(revealImg);
        revealResize = new ResizeObserver(syncRevealBox);
        revealResize.observe(canvas);
        const renderStep = targetWidth => {
            if (!revealImg || !canvas.width || !canvas.height) { cleanupReveal(); return; }
            try {
                const sw = Math.max(1, Math.min(targetWidth, canvas.width));
                const sh = Math.max(1, Math.round(sw * canvas.height / canvas.width));
                sampler.width = sw;
                sampler.height = sh;
                ctx.imageSmoothingEnabled = false;
                ctx.drawImage(canvas, 0, 0, sw, sh);
                revealImg.src = sampler.toDataURL('image/png');
                syncRevealBox();
            } catch (_) { cleanupReveal(); }
        };
        renderStep(REVEAL_WIDTHS[0]);
        for (let i = 1; i < REVEAL_WIDTHS.length; i++)
            revealTimers.push(setTimeout(() => renderStep(REVEAL_WIDTHS[i]), i * REVEAL_STEP_MS));
        revealTimers.push(setTimeout(cleanupReveal, REVEAL_WIDTHS.length * REVEAL_STEP_MS));
    };
    const checkReveal = () => {
        if (!connected || revealed) return;
        if (hasPixels()) startPixelReveal();
        else if (!revealRaf) revealRaf = requestAnimationFrame(() => {
            revealRaf = 0;
            if (connected && !revealed && hasPixels()) startPixelReveal();
        });
    };
    if (cursor) {
        screen.dataset.watching = 'true';
        cursor.className = 'watch-cursor';
        cursor.alt = '';
        cursor.hidden = true;
        screen.append(cursor);
        const paint = () => {
            cursor.hidden = !pointer || !shape || !cursor.naturalWidth;
            if (cursor.hidden) return;
            const box = canvas.getBoundingClientRect(), base = screen.getBoundingClientRect();
            const sx = box.width / canvas.width, sy = box.height / canvas.height;
            cursor.style.left = `${box.left - base.left + (pointer.x - shape.x) * sx}px`;
            cursor.style.top = `${box.top - base.top + (pointer.y - shape.y) * sy}px`;
            cursor.style.width = `${cursor.naturalWidth * sx}px`;
            cursor.style.height = `${cursor.naturalHeight * sy}px`;
        };
        const updateShape = () => {
            // noVNC builds this PNG from the bounded RFB shape, not a guest URL.
            const value = canvas.style.cursor;
            const match = value.length <= 400000 && value.match(
                /^url\(["']?(data:image\/png;base64,[A-Za-z0-9+/=]+)["']?\)\s+(\d+)\s+(\d+),\s*default$/);
            shape = match ? {x: Number(match[2]), y: Number(match[3])} : null;
            if (match && cursor.getAttribute('src') !== match[1]) cursor.src = match[1];
            paint();
        };
        const changes = new MutationObserver(updateShape);
        changes.observe(canvas, {attributes: true, attributeFilter: ['style']});
        const resize = new ResizeObserver(paint);
        resize.observe(canvas);
        cursor.addEventListener('load', paint);
        updateShape();
        cleanupCursor = () => { changes.disconnect(); resize.disconnect(); };
        // Position changes do not depend on a screen update or cursor repaint.
        cursor.updatePosition = value => { pointer = value; paint(); };
    }
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    rfb.focusOnClick = true;
    rfb.addEventListener('connect', () => {
        connected = true;
        port.postMessage({type: 'ready'});
        checkReveal();
    });
    rfb.addEventListener('disconnect', () => {
        connected = false;
        cleanupReveal();
        port.postMessage({type: 'close'});
    });
    // Wayvnc gives and takes selection text as UTF-8 bytes in the ordinary cut text messages, and
    // noVNC has one character for each byte there. Without these two conversions "café" copied out of the
    // computer as "cafÃ©", and "é" pasted in as one byte that is not UTF-8.
    const SELECTION_BYTES = 65536;
    const fromGuest = value => {
        try {
            return new TextDecoder('utf-8', {fatal: true}).decode(
                Uint8Array.from(value, character => character.charCodeAt(0)));
        } catch (_) { return value; }  // Not UTF-8: the bytes stay ISO 8859-1 text, as before.
    };
    const toGuest = text => {
        const bytes = new TextEncoder().encode(text);
        return bytes.length <= SELECTION_BYTES ? Array.from(bytes, byte => String.fromCharCode(byte)).join('') : null;
    };
    rfb.addEventListener('clipboard', event => {
        const value = event.detail?.text;
        if (typeof value === 'string' && value.length <= SELECTION_BYTES)
            port.postMessage({type: 'clipboard', text: fromGuest(value)});
    });
    const control = [0xffe3, 'ControlLeft'], shift = [0xffe1, 'ShiftLeft'], superKey = [0xffeb, 'MetaLeft'];
    const shortcuts = {
        address: [control, [0x6c, 'KeyL']],
        'close-window': [superKey, shift, [0x51, 'KeyQ']],
        terminal: [superKey, [0xff0d, 'Enter']],
        browser: [superKey, [0x62, 'KeyB']],
        files: [superKey, [0x66, 'KeyF']],
    };
    const pasteSelection = mode => {
        if (watching || raw.readyState !== 1) return;
        rfb.focus();
        // noVNC maps left Cmd to guest Alt on macOS. A paste alias must
        // release held modifiers before sending the guest's native binding.
        for (const [symbol, code] of [control, [0xffe4, 'ControlRight'], superKey, [0xffec, 'MetaRight'],
             [0xffe9, 'AltLeft'], [0xffea, 'AltRight'], shift, [0xffe2, 'ShiftRight']])
            rfb.sendKey(symbol, code, false);
        const keys = mode === 'terminal' ? [shift, [0xff63, 'Insert']] : [control, [0x76, 'KeyV']];
        for (const [symbol, code] of keys) rfb.sendKey(symbol, code, true);
        for (const [symbol, code] of [...keys].reverse()) rfb.sendKey(symbol, code, false);
    };
    const pasteAlias = event => {
        if (watching || raw.readyState !== 1 || event.altKey || event.key.toLowerCase() !== 'v'
                || !(event.metaKey || event.ctrlKey && event.shiftKey)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (event.type === 'keydown') pasteSelection(event.shiftKey ? 'terminal' : 'application');
    };
    window.addEventListener('keydown', pasteAlias, true);
    window.addEventListener('keyup', pasteAlias, true);
    // Ctrl+V and Shift+Insert pass through noVNC unchanged. Browser paste
    // events never replace text copied inside the VM with device text.
    window.addEventListener('paste', event => event.preventDefault());
    port.onmessage = event => {
        const data = event.data;
        if (data?.type === 'open' && raw.readyState === 0) {
            raw.readyState = 1;
            raw.onopen?.({});
        } else if (data?.type === 'display' && raw.readyState === 1 && data.bytes instanceof ArrayBuffer && data.bytes.byteLength <= LIMIT) {
            try { raw.onmessage?.({data: data.bytes}); }
            finally { port.postMessage({type: 'ack', size: data.bytes.byteLength}); }
            if (connected && !revealed) checkReveal();
        } else if (data?.type === 'pointer-position' && watching) {
            const known = Number.isInteger(data.x) && Number.isInteger(data.y)
                && data.x >= 0 && data.x < 1024 && data.y >= 0 && data.y < 768;
            if (known || data.x === null && data.y === null)
                cursor.updatePosition(known ? {x: data.x, y: data.y} : null);
        } else if (data?.type === 'shortcut' && raw.readyState === 1 && Object.hasOwn(shortcuts, data.name)) {
            rfb.focus();
            const keys = shortcuts[data.name];
            for (const [symbol, code] of keys) rfb.sendKey(symbol, code, true);
            for (const [symbol, code] of [...keys].reverse()) rfb.sendKey(symbol, code, false);
        } else if (data?.type === 'paste' && !watching && raw.readyState === 1 && typeof data.text === 'string'
                   && (data.mode === undefined || data.mode === 'application' || data.mode === 'terminal')
                   && data.text.length <= SELECTION_BYTES && toGuest(data.text) !== null) {
            rfb.clipboardPasteFrom(toGuest(data.text));
            // Let wayvnc publish the new selection before the guest app reads it.
            setTimeout(() => pasteSelection(data.mode || 'application'), 80);
        } else if (data?.type === 'closed') {
            connected = false;
            cleanupReveal();
            raw.readyState = 3;
            raw.onclose?.({code: 1000, wasClean: true});
            cleanupCursor();
            document.getElementById('screen').replaceChildren();
        }
    };
    port.postMessage({type: 'initialized'});
});
parent.postMessage({type: 'desktop-frame-ready'}, '*');
