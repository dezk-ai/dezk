#!/usr/bin/python3
"""Untrusted guest relay: fixed browser operations, no host identity authority."""
import calendar
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import json
import math
import os
import re
import select
import socket
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

MAX = 2 * 1024 * 1024
PROFILE = '/run/workspace/profile'
LOG = '/run/workspace/profile/browser-relay.log'
try:
    import browser_relay_overlay as _overlay
except ModuleNotFoundError as exc:
    if exc.name != 'browser_relay_overlay':
        raise
    _overlay = None

# Debian's Chromium of the image, or the overlay browser when installed.
CHROME = _overlay.CHROME if _overlay is not None else '/usr/lib/chromium/chromium'
# The member's home, as the desktop session sets it (guest/desktop/start.sh).
# Chrome gets it as HOME, so its file chooser, downloads and Save as PDF start
# there; the managed policy (guest/browser/chrome-policy.json) saves downloads
# in DOWNLOADS without a native dialog.
HOME = '/run/workspace/home'
DOWNLOADS = HOME + '/Downloads'
RUNTIME_DIRECTORY = '/run/user/1000'
SINGLETON_FILES = ('SingletonLock', 'SingletonSocket', 'SingletonCookie')
VIEWPORT = (1024, 768)
# A CDP error while choosing the page this soon after Chrome started is retried once,
# after this pause.
START_SETTLE_SECONDS = 10
START_RETRY_SECONDS = 0.3
# Chrome turns on download events no sooner than this after it started. Chrome 152 that
# got Browser.setDownloadBehavior at once, with earlier downloads in its History, held the next
# download unfinished and then crashed (SIGSEGV or SIGTRAP); 0.1 seconds later it did not.
DOWNLOAD_EVENTS_DELAY_SECONDS = 2
# The downloads kept. A click or key no longer waits for its download.
DOWNLOAD_RECORDS = 64
DOWNLOAD_NAME_BYTES = 255
FIND_LIMIT = 16
FIND_TEXT_LIMIT = 256
FIND_LABEL_LIMIT = 128
FIND_ROLES = frozenset({'link', 'button', 'textbox', 'checkbox', 'radio', 'select',
                        'menuitem', 'tab', 'text'})
URL_LIMIT = 2048
LINKS_LIMIT = 40
LINK_TEXT_LIMIT = 128
# One fixed expression: the page's first labelled http(s) links as [text, href]
# pairs, as one JSON string the relay parses and bounds again.
LINKS_EXPRESSION = (
    "JSON.stringify(Array.from(document.querySelectorAll('a[href]'))"
    ".filter(a => /^https?:/.test(a.href))"
    ".map(a => [String(a.innerText || a.getAttribute('aria-label') || a.title || '')"
    ".trim().replace(/\\s+/g, ' ').slice(0, %d), String(a.href).slice(0, %d)])"
    ".filter(pair => pair[0]).slice(0, %d))" % (LINK_TEXT_LIMIT, URL_LIMIT, LINKS_LIMIT))
TITLE_LIMIT = 256
CONTROLLER_SOCKET = '/run/user/1000/browser-controller.sock'
# ADR 0300 amendment: a hidden Chrome for each agent session, beside the shared
# visible browser. Its profile is a folder of the shared profile's drive, so its sign-ins stay.
# The host names the session; the key selects a folder and a socket, and is no authority.
SESSION_ROOT = PROFILE + '/agent-sessions'
SESSION_SOCKET = RUNTIME_DIRECTORY + '/browser-session-%s.sock'
SESSION_LOG = RUNTIME_DIRECTORY + '/browser-sessions.log'
# The measured cost of one hidden Chrome that browses is under 1 GiB, so a start needs
# that much available memory, and the count has a fixed limit.
SESSION_LIMIT = 3
SESSION_MEMORY_KIB = 1024 * 1024
# An idle session closes its Chrome and gives its memory back; its next command starts it again.
SESSION_IDLE_SECONDS = 600
SESSION_START_SECONDS = 10
FENCE_REQUEST = {'action': 'shutdown-for-fence'}
CHECKPOINT_NAME = 'selected-tab-checkpoint.json'
# Guest-local tab bookkeeping: tabs this relay created and a replacement in
# progress. A UX recovery hint for this relay only, never host authorization.
TAB_STATE_NAME = 'relay-tab-state.json'
TAB_STATE_LIMIT = 16384
CREATED_LIMIT = 16
BLANK_URLS = ('about:blank', 'chrome://newtab/', '')
# Late replies to abandoned requests are matched by id; the table is bounded.
ABANDONED_LIMIT = 512
# A page renderer can stop answering while the browser still does (seen live
# on 2026-09-27: every Runtime.evaluate on one Wikipedia tab waited out the
# whole command). Selection probes and detaches get their own short bounds.
PROBE_SECONDS = 3
DETACH_SECONDS = 2
# A Page.navigate that has not returned by then is replaced by a new tab: a
# stalled navigation left the tab unresponsive for every later command
# (iterations 362-364, 2026-09-27).
NAVIGATE_SECONDS = 5
# A replacement needs Target.createTarget, activateTarget and closeTarget. On
# iteration 460 selection, a stalled navigation and its readiness probe spent
# the whole command limit first, so createTarget itself timed out. The
# navigation wait and the probe now leave this much of the limit for them.
REPLACE_RESERVE_SECONDS = 3
# A navigation offered less than this, after the reserve, is not started.
NAVIGATE_MINIMUM_SECONDS = 1
# A read or find right after a navigation saw an empty or blank document:
# navigation returns at commit and a replacing tab before it loads. Page
# actions wait this long for a loaded document first.
READY_SECONDS = 6
# A navigation returns part 1 of the page text only when this much of the command limit is left.
NAVIGATE_READ_RESERVE_SECONDS = 5
# Closed rejection reasons the host may log; never page or CDP content.
REJECTION_REASONS = ('timeout', 'selected-unavailable', 'selected-changed', 'not-restored',
                     'unresponsive', 'cdp-error', 'browser-closed', 'invalid-request',
                     'unavailable', 'other')
_REJECTION_MESSAGES = {
    'Selected page unavailable': 'selected-unavailable',
    'Selected page changed': 'selected-changed',
    'Selected page has not been restored': 'not-restored',
    'Selected page is unresponsive': 'unresponsive',
    'Browser command failed': 'cdp-error',
    'Browser pipe closed': 'browser-closed',
}
_DIAGNOSTIC_VALUE_ERRORS = frozenset({
    'Browser targets unavailable', 'Invalid controller request',
    'Invalid controller fields', 'Invalid controller binding',
    'Invalid controller framing', 'Invalid tab state',
    'Visible browser unavailable', 'Invalid link',
})


class ControllerRejected(Exception):
    """The visible controller's closed rejection, carried through the proxy."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def rejection_reason(exc):
    """Name why a command was rejected, from the relay's own constants only."""
    if isinstance(exc, ControllerRejected):
        return exc.reason
    if isinstance(exc, TimeoutError):
        return 'timeout'
    reason = _REJECTION_MESSAGES.get(str(exc)) if type(exc) in (ValueError, RuntimeError) else None
    if reason is not None:
        return reason
    if isinstance(exc, ValueError):
        return 'invalid-request'
    if isinstance(exc, OSError):
        return 'unavailable'
    return 'other'


def rejection_place(exc):
    """The exception class, errno name and the relay functions it passed, innermost last.

    Only names from this source and the errno table: never a message, path, page or CDP content.
    """
    places, trace = [], exc.__traceback__
    while trace is not None:
        if trace.tb_frame.f_code.co_filename == rejection_place.__code__.co_filename:
            places.append('%s:%d' % (trace.tb_frame.f_code.co_name, trace.tb_lineno))
        trace = trace.tb_next
    code = errno.errorcode.get(exc.errno, 'other') if isinstance(exc, OSError) and exc.errno else '-'
    return '%s %s %s' % (type(exc).__name__, code, ','.join(places[-4:]) or '-')

# One fixed function. The search text is never spliced into this source: it is
# delivered as a CDP argument object (Runtime.callFunctionOn arguments), so the
# page can neither see the source being assembled nor break out of a literal.
FIND_FUNCTION = '''function (needle) {
    const limit = %d, roles = new Set(%s);
    const wanted = String(needle).toLowerCase();
    const interactive = 'a,button,input,select,textarea,[role=button],[role=link],[role=textbox],'
        + '[role=checkbox],[role=radio],[role=menuitem],[role=tab]';
    const roleOf = element => {
        const explicit = (element.getAttribute('role') || '').toLowerCase();
        if (roles.has(explicit)) return explicit;
        const tag = element.tagName.toLowerCase();
        if (tag === 'a') return 'link';
        if (tag === 'button') return 'button';
        if (tag === 'select') return 'select';
        if (tag === 'textarea') return 'textbox';
        if (tag === 'input') {
            const type = (element.getAttribute('type') || 'text').toLowerCase();
            if (type === 'checkbox' || type === 'radio') return type;
            if (type === 'submit' || type === 'button' || type === 'reset') return 'button';
            return 'textbox';
        }
        return 'text';
    };
    const labelOf = element => {
        const parts = [element.getAttribute('aria-label'), element.getAttribute('placeholder'),
            element.getAttribute('title'), element.value, element.innerText || element.textContent];
        for (const part of parts) {
            if (typeof part === 'string' && part.trim()) return part.trim().replace(/\\s+/g, ' ');
        }
        return '';
    };
    const matches = [];
    let scrolled = false;
    const outside = rect => {
        const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        return x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight;
    };
    const consider = (element, preferred) => {
        if (matches.length >= limit) return;
        const label = labelOf(element);
        if (!label || !label.toLowerCase().includes(wanted)) return;
        let rect = element.getBoundingClientRect();
        if (!(rect.width > 0 && rect.height > 0)) return;
        // The first match below or beside the viewport scrolls into view, so a
        // click can reach it; later off-screen matches are skipped as before.
        if (outside(rect) && !scrolled && matches.length === 0) {
            element.scrollIntoView({block: 'center', inline: 'center'});
            scrolled = true;
            rect = element.getBoundingClientRect();
        }
        if (outside(rect)) return;
        const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        if (matches.some(item => item.element === element)) return;
        matches.push({element: element, label: label.slice(0, %d), role: roleOf(element),
                      x: Math.max(0, Math.min(%d, Math.round(x))),
                      y: Math.max(0, Math.min(%d, Math.round(y)))});
    };
    for (const element of document.querySelectorAll(interactive)) consider(element, true);
    if (matches.length < limit) {
        for (const element of document.querySelectorAll('body *')) {
            if (element.children.length === 0) consider(element, false);
        }
    }
    return matches.map(item => ({label: item.label, role: item.role, x: item.x, y: item.y}));
}''' % (FIND_LIMIT, json.dumps(sorted(FIND_ROLES)), FIND_LABEL_LIMIT,
        VIEWPORT[0] - 1, VIEWPORT[1] - 1)


# An internal issue (browser-console-v2). Each key is one closed CDP key description:
# key, code, Windows virtual key code, the text its char event inserts (Enter
# and Space only), and modifiers. Only these keys can be pressed.
KEYS = {
    'Enter': ('Enter', 'Enter', 13, '\r', 0),
    'Tab': ('Tab', 'Tab', 9, None, 0),
    'Shift+Tab': ('Tab', 'Tab', 9, None, 8),
    'Escape': ('Escape', 'Escape', 27, None, 0),
    'Backspace': ('Backspace', 'Backspace', 8, None, 0),
    'Delete': ('Delete', 'Delete', 46, None, 0),
    'ArrowUp': ('ArrowUp', 'ArrowUp', 38, None, 0),
    'ArrowDown': ('ArrowDown', 'ArrowDown', 40, None, 0),
    'ArrowLeft': ('ArrowLeft', 'ArrowLeft', 37, None, 0),
    'ArrowRight': ('ArrowRight', 'ArrowRight', 39, None, 0),
    'Home': ('Home', 'Home', 36, None, 0),
    'End': ('End', 'End', 35, None, 0),
    'PageUp': ('PageUp', 'PageUp', 33, None, 0),
    'PageDown': ('PageDown', 'PageDown', 34, None, 0),
    'Space': (' ', 'Space', 32, ' ', 0),
}
# The closed fields of each browser-console-v2 action in the shared controller.
V2_ARGUMENTS = {'press': {'key'}, 'scroll': {'direction'}, 'snapshot': {'part'},
                'click-ref': {'ref', 'role', 'name'}, 'type-ref': {'ref', 'role', 'name', 'text'},
                'select': {'ref', 'role', 'name', 'value'}, 'back': set(), 'reload': set(),
                'tabs': set(), 'tab': {'tab', 'tab_url_digest'}, 'dialog': {'accept'},
                'upload': {'ref', 'role', 'name', 'path'}}
# browser-upload-v1: attach one file in the member's home to a file field.
# The relay checks the real path again; the host checked the path it names.
UPLOAD_BYTES = 64 * 1024 * 1024
UPLOAD_PATH_BYTES = 1024
# A key that can submit or follow a link waits this long for the address to
# change, so the host can check where the page went.
PRESS_SETTLE_SECONDS = 0.6
# Paged read: the page text is bounded at READ_SOURCE_BYTES and split into
# parts of at most READ_PART_BYTES at paragraph or line boundaries.
READ_PART_BYTES = 8192
READ_SOURCE_BYTES = 256 * 1024
READ_PART_LIMIT = 64
SCROLL_DIRECTIONS = ('up', 'down', 'top', 'bottom')
SCROLL_TEXT_BYTES = 2048
# One scroll down may move several screens and return the new text of each, so a model reads a long
# feed in one or two steps; it waits for a feed that loads more as it scrolls, within the command deadline.
SCROLL_SCREENS = 8
SCROLL_SCREEN_WAIT = 1.2
SCROLL_GROWTH_STEP = 0.2
SCROLL_COLLECT_BYTES = 12 * 1024
# Scroll end loads a page that grows as it scrolls, such as a company's posts sorted by Top, until it
# stops growing: it jumps to the bottom and waits up to SCROLL_END_WAIT for more, at most SCROLL_END_LOADS times,
# within the command deadline. It returns the page's read parts, not text.
SCROLL_END_LOADS = 40
SCROLL_END_WAIT = 2.0
# One fixed function. The direction travels as a CDP argument, never as source.
# It scrolls one viewport, or to the top or bottom, and returns the scroll
# position as a fraction and the text of the elements now in view.
SCROLL_BOX = '''    let box = null;
    if (page.scrollHeight <= window.innerHeight + 1) {
        let best = 0;
        for (const node of document.querySelectorAll('body *')) {
            if (node.clientHeight < 100 || node.scrollHeight <= node.clientHeight + 1) continue;
            if (!/(auto|scroll|overlay)/.test(getComputedStyle(node).overflowY)) continue;
            const rect = node.getBoundingClientRect();
            const width = Math.min(rect.right, window.innerWidth) - Math.max(rect.left, 0);
            const height = Math.min(rect.bottom, window.innerHeight) - Math.max(rect.top, 0);
            const area = Math.max(0, width) * Math.max(0, height);
            if (area > best) { best = area; box = node; }
        }
    }
'''
SCROLL_FUNCTION = '''function (direction) {
    const page = document.scrollingElement || document.documentElement;
    // A page whose window does not scroll keeps its content in a scrolling panel (LinkedIn's feed is in
    // <main>). The panel with the largest visible area scrolls; the panel under the middle of the view was
    // LinkedIn's messaging panel in the agent's browser, so the feed did not move.
''' + SCROLL_BOX + '''    const view = box ? box.clientHeight : window.innerHeight;
    const step = Math.max(1, Math.round(view * 0.9));
    const by = delta => box ? box.scrollBy(0, delta) : window.scrollBy(0, delta);
    const to = top => box ? box.scrollTo(0, top) : window.scrollTo(0, top);
    if (direction === 'up') by(-step);
    else if (direction === 'down') by(step);
    else if (direction === 'top') to(0);
    else if (direction === 'bottom') to(box ? box.scrollHeight : page.scrollHeight);
    else return null;
    const extent = box ? box.scrollHeight - box.clientHeight : page.scrollHeight - window.innerHeight;
    const top = box ? box.scrollTop : window.scrollY;
    const position = extent > 0 ? Math.min(1, Math.max(0, top / extent)) : 1;
    const parts = [];
    let size = 0;
    // A scrolled panel gives only its own text, inside the part of it in view, so a header or a messaging
    // panel beside it is not repeated on every screen.
    const frame = box ? box.getBoundingClientRect() : {top: 0, bottom: window.innerHeight};
    const upper = Math.max(0, frame.top), lower = Math.min(window.innerHeight, frame.bottom);
    const walker = document.createTreeWalker(box || document.body || page, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    while (walker.nextNode() && size < %d) {
        const node = walker.currentNode;
        range.selectNodeContents(node);
        const rect = range.getBoundingClientRect();
        if (rect.bottom <= upper || rect.top >= lower || rect.width <= 0) continue;
        let start = 0;
        if (rect.top < upper && document.caretRangeFromPoint) {
            // A long text node that starts above the view: begin where the view does.
            const at = document.caretRangeFromPoint(Math.max(1, rect.left + 1), upper + 1);
            if (at && at.startContainer === node) start = at.startOffset;
        }
        const text = node.textContent.slice(start).trim().replace(/\\s+/g, ' ');
        if (!text) continue;
        parts.push(text);
        size += text.length + 1;
    }
    return {position: Math.round(position * 100) / 100, text: parts.join(' ').slice(0, %d)};
}''' % (SCROLL_TEXT_BYTES, SCROLL_TEXT_BYTES)
# The height of the area a scroll moves, so a scroll of several screens waits for a feed that is still
# loading more, rather than a fixed time.
SCROLL_HEIGHT_FUNCTION = '''function () {
    const page = document.scrollingElement || document.documentElement;
''' + SCROLL_BOX + '''    return box ? box.scrollHeight : page.scrollHeight;
}'''



# The one frame test both fixed functions use. A frame is
# same-origin only when its declared source (src, or none, about:blank or
# srcdoc) and its loaded document both have the parent's origin. A frame the
# network blocked shows an error page the parent can reach, so reachability
# alone is not enough. Anything else, including any exception, fails closed to
# cross-origin: counted, marked, never read and never walked for references.
FRAME_DOCUMENT_FUNCTION = r'''(doc, element) => {
        try {
            const origin = doc.defaultView.origin;
            if (typeof origin !== 'string' || !origin || origin === 'null') return null;
            const source = element.hasAttribute('srcdoc') ? '' : (element.getAttribute('src') || '').trim();
            const declared = new URL(source || 'about:blank', doc.baseURI);
            if (declared.protocol !== 'about:' && declared.origin !== origin) return null;
            const inner = element.contentDocument;
            if (!inner || !inner.documentElement || !inner.defaultView) return null;
            if (inner.defaultView.origin !== origin) return null;
            const loaded = new URL(inner.location.href);
            if (loaded.protocol === 'about:') {
                return loaded.href === 'about:blank' || loaded.href === 'about:srcdoc' ? inner : null;
            }
            return loaded.origin === origin ? inner : null;
        } catch (error) {
            return null;
        }
    }'''


# A page outline with element references. One fixed
# function walks the page and its same-origin frames in document order; every
# argument (mode, index, expected role and name, select value) is a CDP
# argument, never script source. A reference is the element's index in that
# walk; an action re-walks the page and acts only when the element at that
# index still has the role and name the outline showed.
OUTLINE_NODE_LIMIT = 400
OUTLINE_NAME_LIMIT = 100
# browser-console-v3: input types that ignore Input.insertText.
# browser.type by ref sets their value with the outline function's 'value'
# mode, only when the text has the type's format, and reports the value that
# the field then holds. Empty text uses the native input sanitization.
INPUT_FORMATS = {
    'date': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])'),
    'time': re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?'),
    'datetime-local': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])'
                                 r'T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?'),
    'month': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])'),
    'week': re.compile(r'[0-9]{4,}-W(0[1-9]|[1-4][0-9]|5[0-3])'),
    'color': re.compile(r'#[0-9a-fA-F]{6}'),
    'range': re.compile(r'-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?'),
}
READ_ONLY_VALUE_KINDS = frozenset(INPUT_FORMATS) - {'color', 'range'}
# The outline also marks a file field, which only `upload` fills.
INPUT_KINDS = frozenset(INPUT_FORMATS) | {'file'}


def input_value_valid(kind, text):
    """Check syntax and calendar values before a native input setter runs."""
    if not text:
        return True
    if INPUT_FORMATS[kind].fullmatch(text) is None:
        return False
    if kind == 'range':
        return math.isfinite(float(text))
    if kind in {'date', 'datetime-local', 'month', 'week'}:
        year = int(text.split('-', 1)[0])
        if year == 0:
            return False
        if kind == 'week':
            january_day = calendar.weekday(year, 1, 1)
            last_week = 53 if january_day == 3 or (january_day == 2 and calendar.isleap(year)) else 52
            return int(text.rsplit('W', 1)[1]) <= last_week
        if kind in {'date', 'datetime-local'}:
            date = text.split('T', 1)[0]
            _, month, day = map(int, date.split('-'))
            return day <= calendar.monthrange(year, month)[1]
    return True


def read_only_reply(answer, expected_kind=None):
    """Accept one closed rejection from the untrusted outline function."""
    if 'rejected' not in answer:
        return None
    kind = answer.get('kind')
    if (set(answer) != {'rejected', 'kind'} or answer['rejected'] != 'read-only'
            or not isinstance(kind, str) or kind not in READ_ONLY_VALUE_KINDS
            or (expected_kind is not None and kind != expected_kind)):
        raise ValueError('Invalid outline result')
    return {'rejected': 'read-only', 'kind': kind}


OUTLINE_PART_BYTES = 8192
OUTLINE_ROLES = frozenset({'link', 'button', 'textbox', 'checkbox', 'radio', 'combobox', 'tab',
                           'menuitem', 'switch', 'option', 'heading'})
OUTLINE_FUNCTION = r'''function (mode, index, role, name, value, kind) {
    const limit = %d, nameLimit = %d, inputKinds = %s, readOnlyKinds = %s;
    const selector = 'a[href],button,input,select,textarea,summary,h1,h2,h3,h4,h5,h6,'
        + '[role=button],[role=link],[role=checkbox],[role=radio],[role=tab],[role=menuitem],'
        + '[role=combobox],[role=textbox],[role=searchbox],[role=switch],[role=option],'
        + '[contenteditable=""],[contenteditable=true],iframe,frame';
    const roles = new Set(['link', 'button', 'textbox', 'checkbox', 'radio', 'combobox', 'tab',
        'menuitem', 'switch', 'option', 'heading']);
    const clean = text => (typeof text === 'string' ? text : '').trim().replace(/\s+/g, ' ');
    const roleOf = element => {
        const explicit = (element.getAttribute('role') || '').toLowerCase();
        if (explicit === 'searchbox') return 'textbox';
        if (roles.has(explicit)) return explicit;
        const tag = element.tagName.toLowerCase();
        if (/^h[1-6]$/.test(tag)) return 'heading';
        if (tag === 'a') return 'link';
        if (tag === 'button' || tag === 'summary') return 'button';
        if (tag === 'select') return 'combobox';
        if (tag === 'textarea' || element.isContentEditable) return 'textbox';
        if (tag === 'input') {
            const type = (element.getAttribute('type') || 'text').toLowerCase();
            if (type === 'hidden') return null;
            if (type === 'checkbox' || type === 'radio') return type;
            if (['submit', 'button', 'reset', 'image'].includes(type)) return 'button';
            return 'textbox';
        }
        return null;
    };
    const nameOf = element => {
        const labelled = element.getAttribute('aria-labelledby');
        if (labelled) {
            const text = labelled.split(/\s+/).map(id => {
                const target = element.ownerDocument.getElementById(id);
                return target ? target.innerText || target.textContent : '';
            }).join(' ');
            if (clean(text)) return clean(text);
        }
        const tag = element.tagName.toLowerCase();
        const fromLabel = element.labels && element.labels.length ? element.labels[0].innerText : '';
        const parts = [element.getAttribute('aria-label'), fromLabel, element.getAttribute('placeholder'),
            element.getAttribute('title'), element.getAttribute('alt')];
        if (tag === 'input' && ['submit', 'button', 'reset'].includes((element.type || '').toLowerCase())) {
            parts.push(element.value);
        }
        if (!['input', 'select', 'textarea'].includes(tag)) parts.push(element.innerText || element.textContent);
        for (const part of parts) {
            if (clean(part)) return clean(part).slice(0, nameLimit);
        }
        return '';
    };
    const shown = element => {
        const rect = element.getBoundingClientRect();
        if (!(rect.width > 0 && rect.height > 0)) return false;
        const style = element.ownerDocument.defaultView.getComputedStyle(element);
        return style.visibility !== 'hidden' && style.display !== 'none';
    };
    const frameDocument = %s;
    const nodes = [];
    let sameOrigin = 0, crossOrigin = 0, more = false;
    const walk = (doc, frame, chain, depth) => {
        for (const element of doc.querySelectorAll(selector)) {
            const tag = element.tagName.toLowerCase();
            if (tag === 'iframe' || tag === 'frame') {
                const inner = depth < 3 ? frameDocument(doc, element) : null;
                if (inner) {
                    sameOrigin += 1;
                    walk(inner, sameOrigin, chain.concat([element]), depth + 1);
                } else {
                    crossOrigin += 1;
                }
                continue;
            }
            const kind = roleOf(element);
            if (!kind || !shown(element)) continue;
            if (nodes.length >= limit) { more = true; return; }
            nodes.push({element: element, role: kind, frame: frame, chain: chain});
        }
    };
    walk(document, 0, [], 0);
    const summary = node => {
        const element = node.element, tag = element.tagName.toLowerCase();
        // A file field with no label is named File, so a ref can name it.
        const file = tag === 'input' && (element.type || '').toLowerCase() === 'file';
        const item = {role: node.role, name: nameOf(element) || (file ? 'File' : '')};
        if (node.frame) item.frame = node.frame;
        if (node.role === 'heading') item.level = Number(tag.slice(1)) || 2;
        if (node.role === 'checkbox' || node.role === 'radio' || node.role === 'switch') {
            item.checked = element.checked === true || element.getAttribute('aria-checked') === 'true';
        }
        if (node.role === 'textbox' && !(tag === 'input' && (element.type || '').toLowerCase() === 'password')) {
            const current = element.isContentEditable ? element.innerText : element.value;
            if (clean(current)) item.value = clean(current).slice(0, nameLimit);
        }
        if (node.role === 'combobox' && tag === 'select' && element.selectedIndex >= 0) {
            item.value = clean(element.options[element.selectedIndex].text).slice(0, nameLimit);
        }
        if (node.role === 'textbox' && tag === 'input' && inputKinds.includes(element.type)) {
            item.input_kind = element.type;
        }
        if (file) item.input_kind = 'file';
        if (element.disabled === true || element.getAttribute('aria-disabled') === 'true') item.disabled = true;
        return item;
    };
    if (mode === 'list') {
        return {nodes: nodes.map(summary), same_origin: sameOrigin, cross_origin: crossOrigin, more: more};
    }
    const node = nodes[index];
    if (!node) return {stale: true};
    const current = summary(node);
    if (current.role !== role || current.name !== name) return {stale: true};
    const element = node.element;
    const tag = element.tagName.toLowerCase();
    const inputKind = tag === 'input' ? (element.type || '').toLowerCase() : '';
    if (mode === 'file') {
        // The element itself, by reference, for DOM.setFileInputFiles.
        if (inputKind !== 'file' || element.disabled) return 'not-a-file-field';
        return element;
    }
    if (mode === 'focus' && kind && inputKind !== kind) return {stale: true};
    if (mode === 'value' && (!inputKinds.includes(inputKind) || inputKind !== kind)) return {stale: true};
    if ((mode === 'focus' || mode === 'value') && readOnlyKinds.includes(inputKind) && element.readOnly) {
        return {rejected: 'read-only', kind: inputKind};
    }
    if (mode === 'locate' || mode === 'focus') {
        element.scrollIntoView({block: 'center', inline: 'center'});
        let x = 0, y = 0;
        for (const frame of node.chain) {
            const box = frame.getBoundingClientRect();
            x += box.left + frame.clientLeft;
            y += box.top + frame.clientTop;
        }
        const rect = element.getBoundingClientRect();
        if (mode === 'locate') {
            // A link that wraps has one box over its lines, and that box's centre is often
            // outside the text. Click the centre of a line box that hits the element itself; a point
            // that hits another element (a cover, a gap) is never clicked.
            const view = element.ownerDocument.defaultView, root = element.getRootNode();
            const at = typeof root.elementFromPoint === 'function' ? root : element.ownerDocument;
            const boxes = Array.from(element.getClientRects()).filter(box => box.width > 0 && box.height > 0);
            let point = null;
            for (const box of boxes.length ? boxes : [rect]) {
                const px = Math.min(Math.max(box.left + box.width / 2, 0), view.innerWidth - 1);
                const py = Math.min(Math.max(box.top + box.height / 2, 0), view.innerHeight - 1);
                const hit = at.elementFromPoint(px, py);
                if (hit && (hit === element || element.contains(hit))) {
                    point = [px, py];
                    break;
                }
            }
            if (!point) return {outside: true};
            x = Math.round(x + point[0]);
            y = Math.round(y + point[1]);
        } else {
            x = Math.round(x + rect.left + rect.width / 2);
            y = Math.round(y + rect.top + rect.height / 2);
        }
        if (mode === 'focus') {
            element.focus();
            if (typeof element.select === 'function') element.select();
            else if (element.isContentEditable) {
                const range = element.ownerDocument.createRange();
                range.selectNodeContents(element);
                const selection = element.ownerDocument.defaultView.getSelection();
                selection.removeAllRanges();
                selection.addRange(range);
            }
            const focused = element.ownerDocument.activeElement === element;
            return inputKinds.includes(inputKind) ? {focused: focused, kind: inputKind} : {focused: focused};
        }
        if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return {outside: true};
        return {x: x, y: y};
    }
    if (mode === 'value') {
        // Date, time, colour and range fields ignore inserted text. The relay
        // checked the value against the field's format; the native setter
        // assigns it, and the page sees the events that a person's edit makes.
        const view = element.ownerDocument.defaultView;
        const setter = Object.getOwnPropertyDescriptor(view.HTMLInputElement.prototype, 'value').set;
        setter.call(element, String(value));
        element.dispatchEvent(new view.Event('input', {bubbles: true}));
        element.dispatchEvent(new view.Event('change', {bubbles: true}));
        return {value: String(element.value).slice(0, nameLimit), kind: inputKind};
    }
    if (mode === 'select') {
        if (element.tagName.toLowerCase() !== 'select') return {missing: true};
        const wanted = String(value);
        const option = Array.from(element.options).find(item => item.value === wanted)
            || Array.from(element.options).find(item => clean(item.text) === clean(wanted));
        if (!option || option.disabled) return {missing: true};
        element.value = option.value;
        element.dispatchEvent(new Event('input', {bubbles: true}));
        element.dispatchEvent(new Event('change', {bubbles: true}));
        return {selected: clean(option.text).slice(0, nameLimit)};
    }
    return null;
}''' % (OUTLINE_NODE_LIMIT, OUTLINE_NAME_LIMIT, json.dumps(sorted(INPUT_FORMATS)),
        json.dumps(sorted(READ_ONLY_VALUE_KINDS)), FRAME_DOCUMENT_FUNCTION)
SELECT_VALUE_LIMIT = 256
# Paged read with same-origin frames (phases 2 and 5): one fixed function adds
# each same-origin frame's text under a label and marks each cross-origin
# frame without reading it. FRAME_DOCUMENT_FUNCTION decides which is which.
READ_FUNCTION = r'''function () {
    const limit = %d;
    const frameDocument = %s;
    let text = '', sameOrigin = 0, crossOrigin = 0;
    const add = (doc, depth, label) => {
        if (text.length >= limit || !doc.body) return;
        text += (label ? '\n\n[' + label + ']\n' : '') + doc.body.innerText;
        for (const frame of doc.querySelectorAll('iframe,frame')) {
            const inner = depth < 3 ? frameDocument(doc, frame) : null;
            if (inner && inner.body) {
                sameOrigin += 1;
                add(inner, depth + 1, 'Frame ' + sameOrigin);
            } else {
                crossOrigin += 1;
                text += '\n\n[Cross-origin frame, not read]';
            }
        }
    };
    add(document, 0, '');
    return {text: text.slice(0, limit), same_origin: sameOrigin, cross_origin: crossOrigin};
}''' % (READ_SOURCE_BYTES, FRAME_DOCUMENT_FUNCTION)
# Phase 5: a JavaScript dialog the page opened. Its message is page content,
# bounded; a pending dialog blocks every action but browser.dialog.
DIALOG_TYPES = frozenset({'alert', 'confirm', 'prompt', 'beforeunload'})
DIALOG_MESSAGE_BYTES = 1024
DIALOG_TEXT_BYTES = 512
TAB_LIMIT = 16
HISTORY_SECONDS = 2.0


class DialogOpen(Exception):
    """A page dialog opened while a call on its session waited for a reply."""


def bounded_text(value, limit):
    """A page string cut to `limit` UTF-8 bytes at a character boundary."""
    if not isinstance(value, str):
        return ''
    return value.encode('utf-8')[:limit].decode('utf-8', 'ignore')


def outline_checked(value):
    """Re-validate the untrusted outline the page function returned."""
    if (not isinstance(value, dict) or set(value) != {'nodes', 'same_origin', 'cross_origin', 'more'}
            or not isinstance(value['nodes'], list) or len(value['nodes']) > OUTLINE_NODE_LIMIT
            or any(type(value[key]) is not int or not 0 <= value[key] <= 1024
                   for key in ('same_origin', 'cross_origin'))
            or type(value['more']) is not bool):
        raise ValueError('Invalid outline result')
    nodes = []
    for item in value['nodes']:
        if (not isinstance(item, dict) or item.get('role') not in OUTLINE_ROLES
                or not isinstance(item.get('name'), str)
                or set(item) - {'role', 'name', 'frame', 'level', 'checked', 'value', 'disabled', 'input_kind'}):
            raise ValueError('Invalid outline result')
        node = {'role': item['role'], 'name': bounded_text(item['name'], OUTLINE_NAME_LIMIT * 4)[:OUTLINE_NAME_LIMIT]}
        if 'frame' in item:
            if type(item['frame']) is not int or not 1 <= item['frame'] <= 1024:
                raise ValueError('Invalid outline result')
            node['frame'] = item['frame']
        if 'level' in item:
            if type(item['level']) is not int or not 1 <= item['level'] <= 6:
                raise ValueError('Invalid outline result')
            node['level'] = item['level']
        for key in ('checked', 'disabled'):
            if key in item:
                if type(item[key]) is not bool:
                    raise ValueError('Invalid outline result')
                node[key] = item[key]
        if 'input_kind' in item:
            kind = item['input_kind']
            if item['role'] != 'textbox' or not isinstance(kind, str) or kind not in INPUT_KINDS:
                raise ValueError('Invalid outline result')
            node['input_kind'] = kind
        if 'value' in item:
            node['value'] = bounded_text(item['value'], OUTLINE_NAME_LIMIT * 4)[:OUTLINE_NAME_LIMIT]
        nodes.append(node)
    return {'nodes': nodes, 'same_origin': value['same_origin'],
            'cross_origin': value['cross_origin'], 'more': value['more']}


def upload_file(path, home=None):
    """The real path, name, size and sha256 of one regular file in the member's home.

    A closed refusal names a file that is outside the home, missing, not a regular file, not
    readable or larger than UPLOAD_BYTES. A link is followed and its target is checked."""
    try:
        valid = (isinstance(path, str) and path.startswith('/')
                 and len(path.encode('utf-8')) <= UPLOAD_PATH_BYTES
                 and not any(ord(character) < 32 or ord(character) == 127 for character in path))
    except UnicodeError:
        valid = False
    if not valid:
        raise ValueError('Invalid upload path')
    root = os.path.realpath(HOME if home is None else home)
    real = os.path.realpath(path)
    if not real.startswith(root.rstrip('/') + '/'):
        return {'refused': 'outside-home'}
    try:
        descriptor = os.open(real, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return {'refused': 'no-such-file'}
    try:
        status = os.fstat(descriptor)
        if not stat.S_ISREG(status.st_mode):
            return {'refused': 'no-such-file'}
        if status.st_size > UPLOAD_BYTES:
            return {'refused': 'too-large'}
        digest, size = hashlib.sha256(), 0
        while True:
            block = os.read(descriptor, 1024 * 1024)
            if not block:
                break
            size += len(block)
            if size > UPLOAD_BYTES:
                return {'refused': 'too-large'}
            digest.update(block)
    except OSError:
        return {'refused': 'no-such-file'}
    finally:
        os.close(descriptor)
    name = os.path.basename(real)
    try:
        name.encode('utf-8')
    except UnicodeError:
        # A name that is not text cannot reach the host; the model cannot name the file either.
        return {'refused': 'no-such-file'}
    if any(ord(character) < 32 or ord(character) == 127 for character in name):
        return {'refused': 'no-such-file'}
    return {'path': real, 'name': name, 'bytes': size, 'sha256': digest.hexdigest()}


def outline_parts(nodes, limit=OUTLINE_PART_BYTES):
    """Split outline nodes, with their refs, into parts of at most `limit` JSON bytes."""
    parts, current, size = [], [], 2
    for index, node in enumerate(nodes):
        item = {'ref': 'e%d' % (index + 1), **node}
        width = len(json.dumps(item, separators=(',', ':')).encode()) + 1
        if current and size + width > limit:
            parts.append(current)
            current, size = [], 2
        current.append(item)
        size += width
    parts.append(current)
    return parts[:READ_PART_LIMIT]


def outline_id(url, nodes):
    """Name an outline by address, role, name, frame and any input-kind hint."""
    shape = [url, [[node['role'], node['name'], node.get('frame', 0)]
                   + ([node['input_kind']] if 'input_kind' in node else []) for node in nodes]]
    return hashlib.sha256(json.dumps(shape, separators=(',', ':')).encode()).hexdigest()[:16]


def ref_index(ref):
    if (not isinstance(ref, str) or not 2 <= len(ref) <= 5 or ref[0] != 'e'
            or not ref[1:].isdigit() or ref[1] == '0'):
        raise ValueError('Invalid reference')
    index = int(ref[1:]) - 1
    if index >= OUTLINE_NODE_LIMIT:
        raise ValueError('Invalid reference')
    return index


def read_parts(text, limit=READ_PART_BYTES):
    """Split page text into parts of at most `limit` UTF-8 bytes.

    A part ends at the last paragraph break, else line break, else space, in
    its second half; otherwise it is cut at a character boundary. Every part
    but the last is therefore at least about half the limit.
    """
    parts = []
    while text:
        if len(text.encode('utf-8')) <= limit:
            parts.append(text)
            break
        head = text.encode('utf-8')[:limit].decode('utf-8', 'ignore')
        cut = len(head)
        for separator in ('\n\n', '\n', ' '):
            at = head.rfind(separator)
            if at >= len(head) // 2:
                cut = at + len(separator)
                break
        parts.append(text[:cut])
        text = text[cut:]
    return parts[:READ_PART_LIMIT] or ['']


def _cmdline_profile(args):
    """Return the last --user-data-dir value from a NUL-split /proc cmdline, or None."""
    found = None
    index = 1
    while index < len(args):
        arg = args[index]
        if arg == b'--':
            break
        if arg.startswith(b'--user-data-dir='):
            found = os.fsdecode(arg[len(b'--user-data-dir='):])
        elif arg == b'--user-data-dir' and index + 1 < len(args):
            found = os.fsdecode(args[index + 1])
            index += 1
        index += 1
    return found


def chrome_running(profile=None):
    """Report whether any guest process is the pinned browser binary.

    When ``profile`` is given, match only processes launched with that exact
    normalized ``--user-data-dir``.
    """
    chrome = os.fsencode(CHROME)
    wanted = os.path.normpath(profile) if profile is not None else None
    for entry in os.listdir('/proc'):
        if not entry.isdigit():
            continue
        try:
            with open(f'/proc/{entry}/cmdline', 'rb') as source:
                command = source.read(65536)
        except OSError:
            continue
        args = command.rstrip(b'\0').split(b'\0') if command else []
        if not args or args[0] != chrome:
            continue
        if wanted is None:
            return True
        used = _cmdline_profile(args)
        if used and os.path.normpath(used) == wanted:
            return True
    return False


def clear_stale_profile_lock():
    """Remove singleton files only when no browser process can hold them."""
    present = [name for name in SINGLETON_FILES
               if os.path.lexists(os.path.join(PROFILE, name))]
    if not present:
        return
    if chrome_running(PROFILE):
        raise RuntimeError('Browser profile is held by a live process.')
    for name in present:
        try:
            os.unlink(os.path.join(PROFILE, name))
        except FileNotFoundError:
            pass


def browser_environment(visible, environ=None):
    """Chrome's whole environment: fixed names, never the relay's own values.

    Only the visible session's display and bus addresses come from the
    session. HOME is the member's home, as for the desktop session's apps.
    """
    environ = os.environ if environ is None else environ
    environment = {'PATH': '/usr/bin:/bin', 'HOME': HOME, 'LANG': 'C.UTF-8'}
    if visible:
        environment['XDG_RUNTIME_DIR'] = RUNTIME_DIRECTORY
        for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'DBUS_SESSION_BUS_ADDRESS'):
            if isinstance(environ.get(name), str):
                environment[name] = environ[name]
    return environment


def download_name(value):
    """A download's file name as a plain name, or '' when it is not one."""
    if not isinstance(value, str):
        return ''
    name = ''.join(character for character in value if ord(character) >= 32 and character not in '/\\')
    if name in ('.', '..'):
        return ''
    while len(name.encode('utf-8')) > DOWNLOAD_NAME_BYTES:
        name = name[:-1]
    return name


def verify_download_storage():
    """Refuse Chrome until root has installed and verified bounded Downloads."""
    subprocess.run(["/usr/bin/python3", "/opt/browser-downloads.py", "verify"],
                   check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def open_browser_log():
    """Open the guest-private log without following a replaced pathname."""
    descriptor = os.open(
        LOG,
        os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:
        details = os.fstat(descriptor)
        if (not stat.S_ISREG(details.st_mode)
                or details.st_uid != os.geteuid()
                or stat.S_IMODE(details.st_mode) != 0o600
                or details.st_nlink != 1):
            raise RuntimeError('Browser log is unsafe')
        return os.fdopen(descriptor, 'ab')
    except BaseException:
        os.close(descriptor)
        raise


def member_link(url):
    """A link that the member opens on the computer, as an absolute http or https URL of at most
    2048 printable ASCII characters with a host and no user name. Anything else is refused."""
    if type(url) is not str or not 0 < len(url) <= 2048 or not all('!' <= c <= '~' for c in url):
        raise ValueError('Invalid link')
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname or '@' in parts.netloc:
        raise ValueError('Invalid link')
    return url


def bounded_string(value, limit):
    try:
        if not isinstance(value, str) or len(value.encode('utf-8')) > limit:
            raise ValueError
    except UnicodeError:
        raise ValueError from None
    return value


def matches_checked(value):
    """Re-validate the untrusted page result; the script is not a boundary."""
    if not isinstance(value, list) or len(value) > FIND_LIMIT:
        raise ValueError('Invalid find result')
    checked = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {'label', 'role', 'x', 'y'}:
            raise ValueError('Invalid find result')
        label = bounded_string(item['label'], FIND_LABEL_LIMIT * 4)
        if not label or len(label) > FIND_LABEL_LIMIT or any(ord(c) < 32 for c in label):
            raise ValueError('Invalid find result')
        if item['role'] not in FIND_ROLES:
            raise ValueError('Invalid find result')
        x, y = item['x'], item['y']
        if (type(x) is not int or type(y) is not int
                or not 0 <= x < VIEWPORT[0] or not 0 <= y < VIEWPORT[1]):
            raise ValueError('Invalid find result')
        checked.append({'label': label, 'role': item['role'], 'x': x, 'y': y})
    return checked


def url_digest(url):
    return hashlib.sha256(url.encode('utf-8')).hexdigest()


def tab_state_checked(value):
    """Validate the relay's own tab bookkeeping; anything else is discarded."""
    if (type(value) is not dict or set(value) != {'schema', 'replacement', 'created'}
            or type(value['schema']) is not int or value['schema'] != 1
            or type(value['created']) is not list or len(value['created']) > CREATED_LIMIT):
        raise ValueError('Invalid tab state')
    record = value['replacement']
    if record is not None:
        if (type(record) is not dict or set(record) != {'old', 'new', 'url', 'started'}
                or type(record['started']) is not int):
            raise ValueError('Invalid tab state')
        old = bounded_string(record['old'], 128)
        new = None if record['new'] is None else bounded_string(record['new'], 128)
        url = bounded_string(record['url'], URL_LIMIT)
        if not old or new == '' or not url:
            raise ValueError('Invalid tab state')
        record = {'old': old, 'new': new, 'url': url, 'started': record['started']}
    created = []
    for entry in value['created']:
        if type(entry) is not dict or set(entry) != {'target', 'url_digest'}:
            raise ValueError('Invalid tab state')
        target = bounded_string(entry['target'], 128)
        digest = bounded_string(entry['url_digest'], 64)
        if not target or len(digest) != 64:
            raise ValueError('Invalid tab state')
        created.append({'target': target, 'url_digest': digest})
    return {'replacement': record, 'created': created}


class Browser:
    def __init__(self, *, visible=False):
        self.visible = visible
        self.process = None
        self.counter = 0
        self.pending = b""
        # Set after an oversized reply: its bytes are dropped up to the next
        # message boundary instead of filling the buffer for good.
        self.discarding = False
        self.session = None
        # The target of the one page of a standalone browser, set when Chrome starts.
        self.own_target = None
        self.command_deadline = None
        self.expected_selected = None
        self.selection_verified = False
        self.abandoned = {}
        self.pending_detaches = {}
        # Abandoned Target.createTarget requests by id, with the URL they asked
        # for: Chrome still creates the tab, so its late reply names a tab this
        # relay made (iterations 460 and 462 left one per cut-off create).
        self.abandoned_creates = {}
        self.tab_state = None
        # The one page dialog this relay saw open, on the
        # session that saw it. Chrome answers a dialog only on a session with
        # Page enabled, so that session stays attached until the dialog closes.
        self.dialog = None
        self.session_targets = {}
        # The downloads Chrome reported, by guid, in the order they began.
        self.downloads = {}
        # Each download's total size, when Chrome gave one.
        self.download_totals = {}
        # When this relay last launched Chrome, by the monotonic clock.
        self.started_at = None
        # When this Chrome may turn on download events; None when it did or never may.
        self.download_events_at = None

    def checkpoint_path(self):
        return Path(PROFILE) / CHECKPOINT_NAME

    def load_checkpoint(self):
        """A guest UX hint, never host authorization for a browser action."""
        self.expected_selected = None
        self.selection_verified = False
        path = self.checkpoint_path()
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError:
            return
        valid = False
        try:
            details = os.fstat(descriptor)
            if (stat.S_ISREG(details.st_mode) and details.st_uid == os.geteuid()
                    and stat.S_IMODE(details.st_mode) == 0o600 and details.st_size <= 4096):
                value = json.loads(os.read(descriptor, 4097))
                if (type(value) is dict and set(value) == {'schema', 'url'}
                        and type(value['schema']) is int and value['schema'] == 1
                        and isinstance(value['url'], str)):
                    self.expected_selected = bounded_string(value['url'], URL_LIMIT)
                    valid = bool(self.expected_selected)
        except (OSError, ValueError, TypeError, UnicodeError):
            pass
        finally:
            os.close(descriptor)
        if not valid:
            self.discard_checkpoint()

    def discard_checkpoint(self):
        try:
            self.checkpoint_path().unlink()
        except FileNotFoundError:
            return
        directory = os.open(PROFILE, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def selected_restored(self, selected):
        if self.selection_verified:
            return selected['selected']
        if (self.expected_selected is not None and selected['selected']
                and selected['url'] == self.expected_selected):
            self.discard_checkpoint()
            self.selection_verified = True
            self.expected_selected = None
            return True
        return False

    def tab_state_path(self):
        return Path(PROFILE) / TAB_STATE_NAME

    def tabs(self):
        """Load the relay's own tab bookkeeping once; invalid state is discarded.

        It names only tabs this relay created and one replacement in progress.
        It is a guest UX hint, never host authorization for a browser action.
        """
        if self.tab_state is not None:
            return self.tab_state
        self.tab_state = {'replacement': None, 'created': []}
        path = self.tab_state_path()
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
        except OSError:
            return self.tab_state
        valid = False
        try:
            details = os.fstat(descriptor)
            if (stat.S_ISREG(details.st_mode) and details.st_uid == os.geteuid()
                    and stat.S_IMODE(details.st_mode) == 0o600
                    and details.st_size <= TAB_STATE_LIMIT):
                value = json.loads(os.read(descriptor, TAB_STATE_LIMIT + 1))
                self.tab_state = tab_state_checked(value)
                valid = True
        except (OSError, ValueError, TypeError, UnicodeError, KeyError):
            self.tab_state = {'replacement': None, 'created': []}
        finally:
            os.close(descriptor)
        if not valid:
            self.save_tabs()
        return self.tab_state

    def save_tabs(self):
        """Persist the bookkeeping atomically; a failure keeps it in memory only."""
        state = self.tabs()
        path = self.tab_state_path()
        try:
            if state['replacement'] is None and not state['created']:
                try:
                    path.unlink()
                except FileNotFoundError:
                    return
            else:
                body = json.dumps({'schema': 1, **state}, separators=(',', ':')).encode()
                temporary = path.with_name('.relay-tab-state-' + str(os.getpid()) + '-'
                                           + str(time.monotonic_ns()))
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                                     | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                try:
                    os.write(descriptor, body)
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                try:
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC | os.O_NOFOLLOW)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            print('BROWSER_TAB_STATE unsaved', flush=True)

    def remember_created(self, target, url):
        state = self.tabs()
        created = [entry for entry in state['created'] if entry['target'] != target]
        created.append({'target': target, 'url_digest': url_digest(url)})
        state['created'] = created[-CREATED_LIMIT:]

    def close_abandoned(self, keep, infos, seconds=PROBE_SECONDS):
        """Close tabs this relay created that nobody uses, under one bound.

        A tab is closed only when this relay created it, it is not in `keep`,
        the browser still lists it at the URL the relay gave it or blank, and
        another page remains. A relay tab someone has navigated is handed
        over and forgotten. A member's tab is never named here, so it is
        never closed. Every close is sent at once and shares `seconds`, so
        the sweep never costs more than one bound whatever the number of tabs.
        Returns the closed target ids.
        """
        state = self.tabs()
        keep = {keep} if isinstance(keep, str) else set(keep)
        listed = {}
        for info in infos:
            if isinstance(info, dict) and info.get('type') == 'page' and isinstance(info.get('targetId'), str):
                listed[info['targetId']] = info.get('url')
        remaining, closing = [], []
        for entry in state['created']:
            target = entry['target']
            if target not in listed:
                # Gone, or a target id from an earlier browser process.
                continue
            url = listed[target]
            if not (isinstance(url, str) and (url in BLANK_URLS or url_digest(url) == entry['url_digest'])):
                continue
            if target in keep:
                remaining.append(entry)
            else:
                closing.append(entry)
        if closing and len(listed) - len(closing) < 1:
            # Never close the browser's last page.
            remaining.append(closing.pop())
        closed = set()
        before = [entry['target'] for entry in state['created']]
        if closing:
            outcomes = self.call_many([('Target.closeTarget', {'targetId': entry['target']}, None)
                                       for entry in closing], seconds)
            for entry, outcome in zip(closing, outcomes, strict=True):
                if isinstance(outcome, TimeoutError):
                    remaining.append(entry)
                    continue
                if not isinstance(outcome, Exception):
                    print('BROWSER_CLOSED relay tab', flush=True)
                closed.add(entry['target'])
        # A late create reply read during the closes added its tab meanwhile.
        remaining += [entry for entry in state['created'] if entry['target'] not in before]
        changed = [entry['target'] for entry in remaining] != [entry['target'] for entry in state['created']]
        state['created'] = remaining[-CREATED_LIMIT:]
        if changed:
            self.save_tabs()
        return closed

    def finish_replacement(self, infos):
        """Finish a replacement the command deadline cut off, within the current one.

        With its new tab listed, activate it, close the old tab, and close the
        relay's other abandoned tabs. Without it, close nothing and keep the
        record, so a navigation can still replace the old tab it names.
        Returns whether the replacement completed.
        """
        state = self.tabs()
        record = state['replacement']
        listed = {info.get('targetId') for info in infos
                  if isinstance(info, dict) and info.get('type') == 'page'}
        new, old = record['new'], record['old']
        if new is None or new not in listed:
            return False
        try:
            self.bounded_call(PROBE_SECONDS, 'Target.activateTarget', {'targetId': new})
        except RuntimeError:
            record['new'] = None
            self.save_tabs()
            return False
        self.complete_replacement(old, new, infos, listed)
        print('BROWSER_RECOVERED replacement', flush=True)
        return True

    def complete_replacement(self, old, new, infos, listed):
        state = self.tabs()
        if old in listed and old != new:
            try:
                self.bounded_call(PROBE_SECONDS, 'Target.closeTarget', {'targetId': old})
            except (TimeoutError, RuntimeError):
                # The old tab stays; it is never retried from a stale record.
                print('BROWSER_RECOVERED old-tab-open', flush=True)
        state['created'] = [entry for entry in state['created'] if entry['target'] != old]
        self.close_abandoned(new, [info for info in infos
                                   if not (isinstance(info, dict) and info.get('targetId') == old)])
        # The new tab is now the member's page: handed over, never closed later.
        state['created'] = [entry for entry in state['created'] if entry['target'] != new]
        state['replacement'] = None
        self.save_tabs()

    def running(self):
        return self.process is not None and self.process.poll() is None

    def shutdown_for_fence(self):
        """Close Chrome and flush its session before the host kills this guest."""
        if not self.running():
            # Nothing to close: launching Chrome only to close it again could
            # overwrite the last selected page with a fresh blank one.
            # The checkpoint left by the last flush stands.
            self.release_process()
            os.sync()
            return {'flushed': True}
        self.discard_checkpoint()
        selected = self.selected_visible()
        self.command({'action': 'close'})
        path = self.checkpoint_path()
        temporary = path.with_name('.selected-checkpoint-' + str(os.getpid()) + '-' + str(time.monotonic_ns()))
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            body = json.dumps({'schema': 1, 'url': selected['url']}, separators=(',', ':')).encode()
            output = os.fdopen(descriptor, 'wb')
            descriptor = None
            with output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            os.sync()
        finally:
            if descriptor is not None:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)
        return {'flushed': True}

    def release_process(self):
        """Forget an exited or killed Chrome and close its pipes."""
        if self.process is not None:
            os.close(self.write_in)
            os.close(self.read_out)
            self.process = None
            self.pending_detaches.clear()

    def start(self):
        if self.running():
            return
        if self.process is not None:
            # On dev Chrome left after a download click with no crash report; its
            # exit status (a number, or a negative signal number) says how.
            print('BROWSER_EXITED code=%s' % self.process.returncode, flush=True)
        self.release_process()
        verify_download_storage()
        clear_stale_profile_lock()
        read_in, self.write_in = os.pipe()
        os.set_blocking(self.write_in, False)
        self.read_out, write_out = os.pipe()
        child_in = fcntl.fcntl(read_in, fcntl.F_DUPFD_CLOEXEC, 20)
        child_out = fcntl.fcntl(write_out, fcntl.F_DUPFD_CLOEXEC, 20)
        os.close(read_in)
        os.close(write_out)

        def descriptors():
            os.dup2(child_in, 3)
            os.dup2(child_out, 4)

        chrome_options = [
                CHROME, '--remote-debugging-pipe',
                '--user-data-dir=' + PROFILE, '--no-first-run', '--no-default-browser-check',
                '--disable-background-networking', '--disable-component-update', '--disable-sync',
                '--password-store=basic', '--window-size=%d,%d' % VIEWPORT,
                '--disk-cache-size=1048576',
                # The guest's egress carries TCP only: the packet rules accept
                # `tcp dport @sites` and drop everything else, so a QUIC attempt
                # on UDP/443 is black-holed and the browser waits out its
                # handshake before falling back. A trace of live web
                # navigation showed those four-second waits repeatedly.
                # Qualified public egress already declares `quic: False`.
                '--disable-quic',
                # The visible window is often covered or unwatched; Chrome then
                # backgrounds its renderers, and live page probes waited out
                # the command bound (2026-09-27). Automation drivers pass these.
                '--disable-renderer-backgrounding',
                '--disable-backgrounding-occluded-windows',
                '--disable-background-timer-throttling',
                '--no-proxy-server',
                # --remote-debugging-pipe sets navigator.webdriver, and Cloudflare
                # Turnstile then loops for the member. This switch clears only that signal;
                # the relay keeps its DevTools pipe.
                '--disable-blink-features=AutomationControlled']
        if self.visible:
            chrome_options.extend(('--ozone-platform=x11', '--change-stack-guard-on-fork=disable',
                                   '--class=agent-browser', '--hide-crash-restore-bubble',
                                   '--disable-gpu', '--restore-last-session'))
        else:
            chrome_options.extend(('--headless=new', 'about:blank'))
        with open_browser_log() as log:
            self.process = subprocess.Popen(chrome_options, close_fds=False, preexec_fn=descriptors,
                stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                env=browser_environment(self.visible))
        os.close(child_in)
        os.close(child_out)
        self.pending, self.discarding, self.session = b'', False, None
        self.call('Browser.getVersion')
        self.started_at = time.monotonic()
        # The first command turns on download events, after Chrome settled.
        self.download_events_at = self.started_at + DOWNLOAD_EVENTS_DELAY_SECONDS
        if not self.visible:
            # Chrome already opens a blank page. Reuse it so every
            # later selection probe has only one renderer to inspect.
            # A restored or otherwise ambiguous profile still gets a fresh tab.
            target = self.own_target = self.initial_blank_target()
            self.session = self.call('Target.attachToTarget', {'targetId': target, 'flatten': True})['sessionId']
            self.call('Page.enable', session=True)

    def download_events(self):
        """Download events, with Chrome's own behaviour, so the managed policy still
        chooses the folder (ADR 0030). An older Chrome without them clicks as before.

        They are turned on once for each Chrome, by its first command and no sooner than
        DOWNLOAD_EVENTS_DELAY_SECONDS after it started (see that constant). A download that began
        before then is not reported.
        """
        if self.download_events_at is None:
            return
        wait = self.download_events_at - time.monotonic()
        self.download_events_at = None
        if wait > 0:
            time.sleep(wait)
        try:
            self.call('Browser.setDownloadBehavior', {'behavior': 'default', 'eventsEnabled': True})
            # Closed lines only (no names, addresses or page content).
            print('BROWSER_DOWNLOAD events on after=%.1f' % (time.monotonic() - self.started_at), flush=True)
        except (RuntimeError, TimeoutError) as exc:
            print('BROWSER_DOWNLOAD events off ' + type(exc).__name__, flush=True)

    def initial_blank_target(self, remember=False):
        targets = self.call('Target.getTargets').get('targetInfos', [])
        if isinstance(targets, list) and len(targets) <= 64:
            pages = [item for item in targets if isinstance(item, dict) and item.get('type') == 'page']
            if len(pages) == 1 and pages[0].get('url') in ('about:blank', 'chrome://newtab/'):
                target = bounded_string(pages[0].get('targetId'), 128)
                if target:
                    return target
        created = self.call('Target.createTarget', {'url': 'about:blank'})['targetId']
        if remember:
            # The relay's own blank tab: closed later only while still blank.
            self.remember_created(bounded_string(created, 128), 'about:blank')
            self.save_tabs()
        return created

    def bounded_call(self, seconds, method, params=None, session=False):
        """One call under a shorter deadline, never past the command's own."""
        saved = self.command_deadline
        bound = time.monotonic() + seconds
        self.command_deadline = bound if saved is None else min(saved, bound)
        try:
            return self.call(method, params, session)
        finally:
            self.command_deadline = saved

    def detach(self, session):
        """Detach even after the command's deadline passed; a timed-out command
        otherwise left its session attached, one more on every failure."""
        saved = self.command_deadline
        self.command_deadline = time.monotonic() + DETACH_SECONDS
        try:
            self.call('Target.detachFromTarget', {'sessionId': session})
        except (TimeoutError, RuntimeError, OSError, ValueError):
            pass
        finally:
            self.command_deadline = saved

    def detach_many(self, sessions):
        """Detach every probe session at once, even after the command deadline."""
        if not sessions:
            return
        saved = self.command_deadline
        self.command_deadline = time.monotonic() + DETACH_SECONDS
        try:
            self.call_many([('Target.detachFromTarget', {'sessionId': session}, None)
                            for session in sessions], DETACH_SECONDS)
        except (TimeoutError, RuntimeError, OSError, ValueError):
            pass
        finally:
            self.command_deadline = saved

    def selected_after_start(self):
        """The selected page, with one retry of a CDP error just after Chrome started.

        On dev (2026-11-13) the first command after a cold computer start was refused with a CDP
        error twice, and the same command a moment later worked: Chrome was still opening its first
        tabs. Choosing the page only reads, so one retry after a short pause changes nothing. A later
        error, or one with too little command time left, fails as before.
        """
        try:
            return self.selected_visible()
        except RuntimeError:
            now = time.monotonic()
            if (self.started_at is None or now - self.started_at > START_SETTLE_SECONDS
                    or (self.command_deadline is not None
                        and self.command_deadline - now < START_RETRY_SECONDS + 2 * PROBE_SECONDS)):
                raise
            print('BROWSER_SELECT start-retry', flush=True)
            time.sleep(START_RETRY_SECONDS)
            return self.selected_visible()

    def selected_visible(self, recover=True):
        """Name the sole visible page; ambiguous or unrestored state fails closed.

        Chrome freezes or throttles background tabs, so their attachment or
        renderer probes can time out. Every page is probed at once: each
        phase (attach, visibility, URL, window) sends one request per page and
        waits for all replies under one shared PROBE_SECONDS bound, so the
        selection time does not grow with the number of tabs.
        When exactly one page answered visible,
        it is chosen only if the browser process places every unresponsive
        page in that page's window: a window shows one tab at a time. An
        unresponsive page in another window, or a window that cannot be
        named, could also be visible, so the choice fails closed.
        A page whose attachment or renderer does not answer is named from the browser's
        target list only when it is the one page and no page answered visible;
        it is marked unresponsive so only a navigation can replace it.
        A replacement the command deadline cut off is finished first when no
        page answers visible. When its new tab never appeared, the old tab the
        replacement record names is offered to a navigation only, which
        replaces it (amended by the product owner on 2026-10-01); read, find,
        click and type still refuse, and a record naming a tab the browser no
        longer lists is cleared and refused.
        This is an application guard, not a boundary.
        """
        self.start()
        began = time.monotonic()
        timings = {}
        targets = self.call('Target.getTargets').get('targetInfos', [])
        if not isinstance(targets, list) or len(targets) > 512:
            raise ValueError('Browser targets unavailable')
        pages = [target for target in targets if isinstance(target, dict) and target.get('type') == 'page']
        # Chrome also reports workers and out-of-process frames. A busy site
        # can create many of those while the member still has one page tab.
        if len(pages) > 64:
            raise ValueError('Browser targets unavailable')
        if len(targets) > 64:
            print('BROWSER_TARGETS total=%d pages=%d' % (len(targets), len(pages)), flush=True)
        ids = [bounded_string(target.get('targetId'), 128) for target in pages]
        by_id = dict(zip(ids, pages, strict=True))
        selected, unresponsive, sessions = [], [], {}

        def lost(target_id):
            unresponsive.append({'target': target_id,
                                 'url': bounded_string(by_id[target_id].get('url'), URL_LIMIT)})
        try:
            mark = time.monotonic()
            outcomes = self.call_many([('Target.attachToTarget', {'targetId': target_id, 'flatten': True}, None)
                                       for target_id in ids], PROBE_SECONDS)
            timings['attach'] = time.monotonic() - mark
            for target_id, outcome in zip(ids, outcomes, strict=True):
                if isinstance(outcome, TimeoutError):
                    print('BROWSER_UNRESPONSIVE attach', flush=True)
                    lost(target_id)
                elif isinstance(outcome, Exception):
                    raise outcome
                else:
                    sessions[target_id] = outcome['sessionId']
            attached = [target_id for target_id in ids if target_id in sessions]
            mark = time.monotonic()
            outcomes = self.call_many([('Runtime.evaluate', {
                'expression': 'document.visibilityState', 'returnByValue': True}, sessions[target_id])
                for target_id in attached], PROBE_SECONDS)
            timings['visible'] = time.monotonic() - mark
            visible = []
            for target_id, outcome in zip(attached, outcomes, strict=True):
                if isinstance(outcome, TimeoutError):
                    print('BROWSER_UNRESPONSIVE page', flush=True)
                    lost(target_id)
                elif isinstance(outcome, Exception):
                    raise outcome
                elif outcome.get('result', {}).get('value') == 'visible':
                    visible.append(target_id)
            mark = time.monotonic()
            outcomes = self.call_many([('Runtime.evaluate', {
                'expression': 'String(location.href)', 'returnByValue': True}, sessions[target_id])
                for target_id in visible], PROBE_SECONDS)
            timings['url'] = time.monotonic() - mark
            for target_id, outcome in zip(visible, outcomes, strict=True):
                if isinstance(outcome, TimeoutError):
                    print('BROWSER_UNRESPONSIVE page', flush=True)
                    lost(target_id)
                    continue
                if isinstance(outcome, Exception):
                    raise outcome
                url = bounded_string(outcome.get('result', {}).get('value'), URL_LIMIT)
                if not url:
                    raise ValueError('Selected page unavailable')
                # A fresh or unrestored blank page can only be used for
                # an explicit navigation, never represented as a restored
                # member page for read, find, click, or type.
                selected.append({'target': target_id, 'url': url,
                                 'selected': url != 'about:blank'})
        finally:
            self.detach_many(list(sessions.values()))
        record = self.tabs()['replacement']
        if record is not None and not selected and recover:
            if self.finish_replacement(targets):
                return self.selected_visible(recover=False)
            # Amended rule (product owner, 2026-10-01): while the record names
            # an old tab the browser still lists, that tab is named for a
            # navigation that replaces it, even with other pages present and
            # none visible. Read, find, click and type still refuse.
            if record['old'] in by_id:
                page = by_id[record['old']]
                url = bounded_string(page.get('url'), URL_LIMIT)
                print('BROWSER_SELECT replacement-pending', flush=True)
                return {'target': record['old'], 'url': url, 'selected': url != 'about:blank',
                        'replace_only': True}
            self.tabs()['replacement'] = None
            self.save_tabs()
            print('BROWSER_RECOVERED none', flush=True)
        if record is not None and len(selected) == 1:
            if selected[0]['target'] == record['new']:
                listed = set(ids)
                self.complete_replacement(record['old'], record['new'], targets, listed)
                unresponsive = [page for page in unresponsive if page['target'] != record['old']]
                print('BROWSER_RECOVERED replacement', flush=True)
            else:
                self.tabs()['replacement'] = None
                self.save_tabs()
                print('BROWSER_RECOVERED superseded', flush=True)
        def sweep(keep):
            """Close the relay's unused tabs, keeping `keep` and a pending replacement.

            Chrome restores every open tab at the next start under new target
            ids, where the relay could never name them again.
            """
            if not self.tabs()['created']:
                return
            pending = self.tabs()['replacement']
            if pending is not None:
                keep = keep | ({pending['old'], pending['new']} - {None})
            try:
                self.close_abandoned(keep, targets)
            except (TimeoutError, RuntimeError, ValueError):
                pass
        # Until one page is proven the visible one, every page that answered
        # visible or did not answer is kept.
        undecided = {page['target'] for page in selected} | {page['target'] for page in unresponsive}
        try:
            if len(selected) == 1 and not unresponsive:
                sweep({selected[0]['target']})
                return selected[0]
            # An attachment or renderer timeout leaves that page's visibility
            # unknown. A page in the visible page's window is behind it, because
            # a window shows one tab; a page in another window could also be
            # visible, so the visible page is not unique (27103832 refused both,
            # and a frozen background tab then refused every action).
            if len(selected) == 1:
                mark = time.monotonic()
                outcome = self.window_check(selected[0]['target'],
                                            [page['target'] for page in unresponsive])
                timings['window'] = time.monotonic() - mark
                print('BROWSER_SELECT ' + outcome, flush=True)
                if outcome == 'same-window':
                    # Every unresponsive page is behind the visible one.
                    sweep({selected[0]['target']})
                    return selected[0]
                sweep(undecided)
                raise ValueError('Selected page unavailable')
            if not selected and len(pages) == 1 and len(unresponsive) == 1 and unresponsive[0]['url']:
                page = unresponsive[0]
                return {'target': page['target'], 'url': page['url'],
                        'selected': page['url'] != 'about:blank', 'unresponsive': True}
            sweep(undecided)
            raise ValueError('Selected page unavailable')
        finally:
            print('BROWSER_SELECT_TIMING pages=%d attach=%.1f visible=%.1f url=%.1f window=%.1f total=%.1f' % (
                len(pages), timings.get('attach', 0), timings.get('visible', 0), timings.get('url', 0),
                timings.get('window', 0), time.monotonic() - began), flush=True)

    def window_check(self, visible, unresponsive):
        """Closed outcome of placing unresponsive pages against the visible one.

        Browser.getWindowForTarget is answered by the browser process, not by
        a frozen renderer, and runs on the browser session. Every lookup is
        sent at once and shares one probe bound.
        """
        windows = []
        outcomes = self.call_many([('Browser.getWindowForTarget', {'targetId': target}, None)
                                   for target in [visible, *unresponsive]], PROBE_SECONDS)
        for answer in outcomes:
            if isinstance(answer, Exception):
                return 'window-unknown'
            window = answer.get('windowId') if isinstance(answer, dict) else None
            if type(window) is not int:
                return 'window-unknown'
            windows.append(window)
        if all(window == windows[0] for window in windows[1:]):
            return 'same-window'
        return 'other-window'

    def navigate_or_replace(self, target, url):
        """Navigate the attached selected tab; replace it if the navigation stalls.

        The navigation wait and the readiness probe are capped so that
        REPLACE_RESERVE_SECONDS of the command limit remain for a replacement.
        """
        if not isinstance(url, str) or len(url) > 2048 or not url.startswith(('http://', 'https://')):
            raise ValueError('Unsupported URL')
        self.start()

        def spare():
            if self.command_deadline is None:
                return NAVIGATE_SECONDS + PROBE_SECONDS
            return self.command_deadline - time.monotonic() - REPLACE_RESERVE_SECONDS
        bound = min(NAVIGATE_SECONDS, spare())
        if bound < NAVIGATE_MINIMUM_SECONDS:
            # Too little of the limit is left to navigate and still replace.
            print('BROWSER_NAVIGATE_NO_BUDGET', flush=True)
            raise TimeoutError('Browser command timed out')
        try:
            result = self.bounded_call(bound, 'Page.navigate', {'url': url}, session=True)
        except TimeoutError:
            if self.command_deadline is not None and time.monotonic() >= self.command_deadline:
                raise
            probe = min(PROBE_SECONDS, spare())
            if probe > 0:
                try:
                    # A renderer that still answers is loading slowly: the
                    # navigation stands, and read and find wait for the page.
                    self.bounded_call(probe, 'Runtime.evaluate', {
                        'expression': 'document.readyState', 'returnByValue': True}, session=True)
                    print('BROWSER_NAVIGATE_SLOW', flush=True)
                    return {}
                except TimeoutError:
                    pass
            else:
                print('BROWSER_NAVIGATE_PROBE_SKIPPED', flush=True)
            print('BROWSER_NAVIGATE_STALLED', flush=True)
            return self.replace_unresponsive(target, url)
        return {'error': result['errorText']} if result.get('errorText') else self.navigated_page()

    def navigated_page(self):
        """Part 1 of the page a navigation loaded, as browser.read part 1 gives it, so the
        model need not spend a call on that read. Any failure, or too little time left, gives the
        plain navigation result: the navigation itself stands either way."""
        if (self.command_deadline is not None
                and self.command_deadline - time.monotonic() < NAVIGATE_READ_RESERVE_SECONDS):
            return {}
        try:
            # Three seconds stay for the read itself and the reply.
            self.wait_ready(reserve=3)
            return {'page': self.read_part(1)}
        except (TimeoutError, RuntimeError, ValueError, KeyError, TypeError, DialogOpen):
            print('BROWSER_NAVIGATE_READ_SKIPPED', flush=True)
            return {}

    def replace_unresponsive(self, target, url):
        """Navigate by replacing a tab whose renderer stopped answering.

        Page.navigate waits on that renderer; creating and closing targets are
        browser operations and do not.
        """
        if not isinstance(url, str) or len(url) > 2048 or not url.startswith(('http://', 'https://')):
            raise ValueError('Unsupported URL')
        # The record is on disk before the new tab exists, so a later command
        # can finish a replacement this command's deadline cuts off.
        state = self.tabs()
        record = {'old': target, 'new': None, 'url': url, 'started': int(time.time())}
        state['replacement'] = record
        self.save_tabs()
        created = bounded_string(self.call('Target.createTarget', {'url': url})['targetId'], 128)
        if not created:
            raise ValueError('Browser targets unavailable')
        record['new'] = created
        self.remember_created(created, url)
        self.save_tabs()
        self.call('Target.activateTarget', {'targetId': created})
        self.call('Target.closeTarget', {'targetId': target})
        state['created'] = [entry for entry in state['created'] if entry['target'] != target]
        state['replacement'] = None
        if state['created'][:-1]:
            try:
                infos = self.call('Target.getTargets').get('targetInfos', [])
                if isinstance(infos, list) and len(infos) <= 64:
                    self.close_abandoned(created, infos)
            except (TimeoutError, RuntimeError):
                pass
        # The new tab is now the member's page: handed over, never closed later.
        state['created'] = [entry for entry in state['created'] if entry['target'] != created]
        self.save_tabs()
        print('BROWSER_REPLACED unresponsive page', flush=True)
        return {}

    def shared_command(self, request):
        """Guest-local attachment shape. Host authorization stays in the broker."""
        if not isinstance(request, dict) or type(request.get('schema')) is not int or request['schema'] != 1:
            raise ValueError('Invalid controller request')
        action = request.get('action')
        arguments = {'navigate': {'url'}, 'read': set(), 'screenshot': set(),
                     'find': {'text'}, 'click': {'x', 'y'}, 'type': {'text'},
                     **V2_ARGUMENTS,
                     **(_overlay.EXTRA_ARGUMENTS if _overlay is not None else {})}
        common = {'schema', 'action', 'window', 'generation', 'request'}
        if action == 'inspect-selected':
            expected = common
        elif action in arguments:
            if action == 'read' and 'part' in request:
                # A paged read (browser-console-v2); without a part it reads as before.
                arguments = {**arguments, 'read': {'part'}}
            if action == 'type-ref' and 'input_kind' in request:
                kind = request['input_kind']
                if not isinstance(kind, str) or kind not in INPUT_FORMATS:
                    raise ValueError('Invalid input kind')
                arguments = {**arguments, 'type-ref': V2_ARGUMENTS['type-ref'] | {'input_kind'}}
            if action == 'dialog' and 'text' in request:
                arguments = {**arguments, 'dialog': {'accept', 'text'}}
            if action == 'scroll' and 'screens' in request:
                arguments = {**arguments, 'scroll': {'direction', 'screens'}}
            expected = common | {'target', 'url_digest'} | arguments[action]
        else:
            raise ValueError('Unsupported controller action')
        if set(request) != expected or type(request['generation']) is not int:
            raise ValueError('Invalid controller fields')
        for name in ('window', 'request'):
            if not isinstance(request[name], str) or str(UUID(request[name])) != request[name]:
                raise ValueError('Invalid controller binding')
        self.command_deadline = time.monotonic() + 12
        try:
            if self.pending_dialog() is not None and self.dialog['target'] is not None:
                # The page's renderer waits on its dialog: answer from the
                # browser process without probing the page.
                return self.dialog_command(action, request)
            if action == 'dialog':
                return {'open': False}
            # Before the page is chosen, so the wait cannot change the choice.
            self.start()
            self.download_events()
            selected = self.selected_after_start()
            unresponsive = selected.pop('unresponsive', False)
            replace_only = selected.pop('replace_only', False)
            if replace_only and action not in ('navigate', 'inspect-selected'):
                raise ValueError('Selected page unavailable')
            unresponsive = unresponsive or replace_only
            if action == 'inspect-selected':
                return {**selected, 'selected': self.selected_restored(selected)}
            if not self.selected_restored(selected) and action != 'navigate':
                raise ValueError('Selected page has not been restored')
            digest = hashlib.sha256(selected['url'].encode('utf-8')).hexdigest()
            if (request['target'] != selected['target'] or request['url_digest'] != digest):
                raise ValueError('Selected page changed')
            if action == 'tabs':
                return self.list_tabs(selected['target'])
            if action == 'tab':
                return self.select_tab(request['tab'], request['tab_url_digest'])
            if unresponsive:
                if action != 'navigate':
                    raise ValueError('Selected page is unresponsive')
                result = self.replace_unresponsive(selected['target'], request['url'])
                self.selection_verified = True
                self.expected_selected = None
                self.discard_checkpoint()
                return result
            try:
                self.session = self.bounded_call(PROBE_SECONDS, 'Target.attachToTarget',
                    {'targetId': selected['target'], 'flatten': True})['sessionId']
            except TimeoutError:
                print('BROWSER_UNRESPONSIVE attach', flush=True)
                if action != 'navigate':
                    raise ValueError('Selected page is unresponsive') from None
                result = self.replace_unresponsive(selected['target'], request['url'])
                self.selection_verified = True
                self.expected_selected = None
                self.discard_checkpoint()
                return result
            self.session_targets[self.session] = selected['target']
            try:
                if (self.evaluate('document.visibilityState') != 'visible'
                        or self.evaluate('String(location.href)') != selected['url']):
                    raise ValueError('Selected page changed')
                if action in V2_ARGUMENTS or action in ('click', 'type'):
                    # Page events let the relay see a dialog the action opens.
                    self.bounded_call(PROBE_SECONDS, 'Page.enable', session=True)
                if action == 'navigate':
                    result = self.navigate_or_replace(selected['target'], request['url'])
                else:
                    try:
                        cmd = {key: request[key] for key in {'action'} | arguments[action]}
                        result = self._command(cmd, page_checked=True) if _overlay is not None else self._command(cmd)
                    except DialogOpen:
                        # The action was sent and the page opened a dialog.
                        return {'dialog': self.dialog_info()}
                if action == 'navigate':
                    self.selection_verified = True
                    self.expected_selected = None
                    self.discard_checkpoint()
                return result
            finally:
                session, self.session = self.session, None
                if self.dialog is None or self.dialog['session'] != session:
                    self.session_targets.pop(session, None)
                    self.detach(session)
        finally:
            self.command_deadline = None

    def open_window(self):
        """Member desktop shortcut: activate Chrome's blank tab or open one."""
        if not self.visible:
            raise ValueError('Visible browser unavailable')
        self.command_deadline = time.monotonic() + 12
        try:
            self.start()
            target = self.initial_blank_target(remember=True)
            self.call('Target.activateTarget', {'targetId': target})
            return {}
        finally:
            self.command_deadline = None

    def open_url(self, url):
        """A link from the terminal or xdg-open, in a new tab of the visible browser. The tab is the
        member's, so the relay does not remember it as its own."""
        url = member_link(url)
        if not self.visible:
            raise ValueError('Visible browser unavailable')
        self.command_deadline = time.monotonic() + 12
        try:
            self.start()
            target = bounded_string(self.call('Target.createTarget', {'url': url})['targetId'], 128)
            self.call('Target.activateTarget', {'targetId': target})
            return {}
        finally:
            self.command_deadline = None

    def send(self, method, params, session_id, deadline, session=False):
        """Write one request and return its id; the reply is read separately."""
        print('BROWSER_CALL ' + method, flush=True)
        self.counter += 1
        ident = self.counter
        message = {'id': ident, 'method': method, 'params': params or {}}
        if session or session_id is not None:
            message['sessionId'] = session_id
        encoded = json.dumps(message).encode() + b'\0'
        while encoded:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                print('BROWSER_CDP_TIMEOUT write ' + method, flush=True)
                raise TimeoutError('Browser command timed out')
            if not select.select([], [self.write_in], [], remaining)[1]:
                print('BROWSER_CDP_TIMEOUT write ' + method, flush=True)
                raise TimeoutError('Browser command timed out')
            try:
                encoded = encoded[os.write(self.write_in, encoded):]
            except BlockingIOError:
                continue
        print('BROWSER_SENT ' + method, flush=True)
        return ident

    def receive(self, wanted, deadline, wanted_sessions=()):
        """Read replies until each wanted id has one or the deadline passes.

        The CDP pipe multiplexes replies by message id. A reply to any other
        id is either an event or a late reply to an abandoned request.
        """
        replies = {}
        self.flush_detaches(deadline)
        while not wanted <= replies.keys():
            if time.monotonic() >= deadline:
                break
            if b'\0' in self.pending:
                raw, self.pending = self.pending.split(b'\0', 1)
                response = json.loads(raw)
                ident = response.get('id') if isinstance(response, dict) else None
                if ident in wanted:
                    replies[ident] = response
                else:
                    self.page_event(response)
                    self.late_reply(ident, response, deadline=deadline)
                    if (self.dialog is not None and self.dialog['session'] in wanted_sessions
                            and not wanted <= replies.keys()):
                        # A call on a page with an open dialog waits until the
                        # dialog closes; stop waiting and report the dialog.
                        break
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            if select.select([self.read_out], [], [], max(0, remaining))[0]:
                chunk = os.read(self.read_out, 65536)
                if not chunk:
                    raise RuntimeError('Browser pipe closed')
                if self.discarding:
                    # Still inside the oversized reply: keep only what follows it.
                    if b'\0' not in chunk:
                        continue
                    chunk = chunk.split(b'\0', 1)[1]
                    self.discarding = False
                self.pending += chunk
                if len(self.pending) > MAX and b'\0' not in self.pending:
                    # One reply over the bound (a large screenshot). Keeping
                    # its bytes refused every later command while Chrome kept
                    # running: drop them and the rest of that reply.
                    self.pending, self.discarding = b'', True
                    raise RuntimeError('Browser response too large')
        return replies

    def abandon(self, ident, method, params=None):
        self.abandoned[ident] = method
        if method == 'Target.createTarget' and isinstance(params, dict) and isinstance(params.get('url'), str):
            self.abandoned_creates[ident] = params['url']
        while len(self.abandoned) > ABANDONED_LIMIT:
            del self.abandoned[next(iter(self.abandoned))]
        while len(self.abandoned_creates) > CREATED_LIMIT:
            del self.abandoned_creates[next(iter(self.abandoned_creates))]

    def late_reply(self, ident, response, *, deadline=None):
        """Drop a late reply by id; detach a session a late attachment created."""
        method = self.abandoned.pop(ident, None)
        created_url = self.abandoned_creates.pop(ident, None)
        if method == 'Target.createTarget' and created_url is not None:
            self.late_created(response, created_url)
            return
        if method != 'Target.attachToTarget' or not isinstance(response, dict):
            return
        session = response.get('result', {}).get('sessionId') if isinstance(response.get('result'), dict) else None
        if not isinstance(session, str) or not session or len(session) > 128:
            return
        self.pending_detaches[session] = None
        while len(self.pending_detaches) > ABANDONED_LIMIT:
            del self.pending_detaches[next(iter(self.pending_detaches))]
        self.flush_detaches(deadline)

    def flush_detaches(self, deadline=None):
        """Send retained attachment cleanup only within the current phase budget."""
        if not self.pending_detaches:
            return
        cleanup_deadline = time.monotonic() + DETACH_SECONDS
        if self.command_deadline is not None:
            cleanup_deadline = min(cleanup_deadline, self.command_deadline)
        if deadline is not None:
            cleanup_deadline = min(cleanup_deadline, deadline)
        for session in list(self.pending_detaches):
            if time.monotonic() >= cleanup_deadline:
                return
            # This small request fits PIPE_BUF. Polling first avoids using a
            # new call's budget to wait on housekeeping for an old call.
            try:
                if not select.select([], [self.write_in], [], 0)[1]:
                    return
                detach = self.send('Target.detachFromTarget', {'sessionId': session}, None,
                                   cleanup_deadline)
            except (TimeoutError, OSError):
                return
            del self.pending_detaches[session]
            self.abandon(detach, 'Target.detachFromTarget')
            print('BROWSER_LATE attach detached', flush=True)

    def late_created(self, response, url):
        """Track the tab a late Target.createTarget reply names.

        It becomes the pending replacement's new tab when that replacement
        asked for this URL and has none yet. Otherwise it is a relay tab that
        nobody uses, and the next selection closes it while it is unchanged.
        """
        result = response.get('result') if isinstance(response, dict) else None
        target = result.get('targetId') if isinstance(result, dict) else None
        if not isinstance(target, str) or not target or len(target) > 128:
            return
        state = self.tabs()
        self.remember_created(target, url)
        record = state['replacement']
        if record is not None and record['new'] is None and record['url'] == url:
            record['new'] = target
            print('BROWSER_LATE create adopted', flush=True)
        else:
            print('BROWSER_LATE create tracked', flush=True)
        self.save_tabs()

    def call_many(self, requests, seconds):
        """Send every request, then collect replies under one shared bound.

        Each item of the result is the reply's result, a TimeoutError for a
        request with no reply in the bound, or a RuntimeError for an error.
        """
        bound = time.monotonic() + seconds
        deadline = bound if self.command_deadline is None else min(self.command_deadline, bound)
        sent, outcomes, params_by_id = [], [], {}
        for method, params, session_id in requests:
            try:
                ident = self.send(method, params, session_id, deadline)
            except TimeoutError:
                break
            sent.append((ident, method))
            params_by_id[ident] = params
        replies = self.receive({ident for ident, _ in sent}, deadline)
        for ident, method in sent:
            response = replies.get(ident)
            if response is None:
                print('BROWSER_CDP_TIMEOUT reply ' + method, flush=True)
                self.abandon(ident, method, params_by_id.get(ident))
                outcomes.append(TimeoutError('Browser command timed out'))
            elif 'error' in response:
                outcomes.append(RuntimeError('Browser command failed'))
            else:
                print('BROWSER_DONE ' + method, flush=True)
                outcomes.append(response.get('result', {}))
        outcomes.extend(TimeoutError('Browser command timed out') for _ in requests[len(sent):])
        return outcomes

    def call(self, method, params=None, session=False):
        deadline = self.command_deadline if self.command_deadline is not None else time.monotonic() + 12
        session_id = self.session if session else None
        if session_id is not None and self.dialog is not None and self.dialog['session'] == session_id:
            # The page is blocked by its dialog: nothing more is sent to it.
            raise DialogOpen()
        watched = (session_id,) if session_id else ()
        ident = self.send(method, params, session_id, deadline, session=session)
        response = self.receive({ident}, deadline, wanted_sessions=watched).get(ident)
        if response is None and watched and self.dialog is not None \
                and self.dialog['session'] == session_id:
            self.abandon(ident, method, params)
            print('BROWSER_DIALOG open ' + method, flush=True)
            raise DialogOpen()
        if response is None:
            print('BROWSER_CDP_TIMEOUT reply ' + method, flush=True)
            self.abandon(ident, method, params)
            raise TimeoutError('Browser command timed out')
        if 'error' in response:
            raise RuntimeError('Browser command failed')
        if time.monotonic() >= deadline:
            # The reply came but the command gave up: a tab or a session it
            # names is still the relay's to track.
            self.abandon(ident, method, params)
            self.late_reply(ident, response, deadline=deadline)
            print('BROWSER_CDP_TIMEOUT reply ' + method, flush=True)
            raise TimeoutError('Browser command timed out')
        print('BROWSER_DONE ' + method, flush=True)
        return response.get('result', {})

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', {'expression': expression, 'returnByValue': True},
                           session=True)
        return result.get('result', {}).get('value')

    def page_string(self, expression, limit):
        value = self.evaluate(expression)
        if not isinstance(value, str):
            return ''
        encoded = value.encode('utf-8')[:limit]
        return encoded.decode('utf-8', 'ignore')

    def page_links(self):
        """The page's labelled http(s) links, bounded; none when the page answers otherwise."""
        try:
            pairs = json.loads(self.page_string(LINKS_EXPRESSION, 256 * 1024) or '[]')
        except ValueError:
            return []
        links = []
        for pair in pairs if isinstance(pairs, list) else []:
            if (isinstance(pair, list) and len(pair) == 2 and all(isinstance(item, str) for item in pair)
                    and pair[0] and pair[1].startswith(('http://', 'https://'))):
                links.append({'text': pair[0].encode('utf-8')[:LINK_TEXT_LIMIT * 4].decode('utf-8', 'ignore'),
                              'url': pair[1][:URL_LIMIT]})
            if len(links) >= LINKS_LIMIT:
                break
        return links

    def wait_ready(self, reserve=2):
        """Wait, bounded, for the attached page to have a loaded document.

        ``reserve`` seconds of the command limit stay for what the command does next."""
        deadline = time.monotonic() + READY_SECONDS
        if self.command_deadline is not None:
            deadline = min(deadline, self.command_deadline - reserve)
        while time.monotonic() < deadline:
            state = self.evaluate("String(document.readyState) + ' ' + String(location.href)")
            if isinstance(state, str):
                ready, _, href = state.partition(' ')
                if ready in ('interactive', 'complete') and href != 'about:blank':
                    return
            time.sleep(0.25)

    def find(self, text):
        # The page document object is the call target; the search text travels
        # as a structured CDP argument rather than as JavaScript source.
        document = self.call('Runtime.evaluate', {'expression': 'document', 'returnByValue': False},
                             session=True)['result']['objectId']
        result = self.call('Runtime.callFunctionOn', {
            'objectId': document, 'functionDeclaration': FIND_FUNCTION,
            'arguments': [{'value': text}], 'returnByValue': True}, session=True)
        return matches_checked(result.get('result', {}).get('value'))

    def page_url(self, seconds=PROBE_SECONDS):
        """The attached page's address, or None when the page does not say.

        A key that started a navigation can destroy the page context, so a
        failed probe is not a failed command: the key was already sent.
        """
        try:
            value = self.bounded_call(seconds, 'Runtime.evaluate', {
                'expression': 'String(location.href)', 'returnByValue': True},
                session=True).get('result', {}).get('value')
        except (TimeoutError, RuntimeError):
            return None
        try:
            return bounded_string(value, URL_LIMIT) if value else None
        except ValueError:
            return None

    def press(self, name):
        """Send one closed key as rawKeyDown, char (Enter and Space) and keyUp."""
        if not isinstance(name, str) or name not in KEYS:
            raise ValueError('Unsupported key')
        key, code, key_code, text, modifiers = KEYS[name]
        settle = text is not None
        before = self.page_url() if settle else None
        seen = set(self.downloads)
        event = {'key': key, 'code': code, 'windowsVirtualKeyCode': key_code,
                 'nativeVirtualKeyCode': key_code, 'modifiers': modifiers}
        self.call('Input.dispatchKeyEvent', {'type': 'rawKeyDown', **event}, session=True)
        if text is not None:
            self.call('Input.dispatchKeyEvent', {'type': 'char', 'text': text,
                                                 'unmodifiedText': text, **event}, session=True)
        self.call('Input.dispatchKeyEvent', {'type': 'keyUp', **event}, session=True)
        if settle:
            # A submit or followed link changes the address shortly after.
            return {**self.settled_url(before), **self.download_since(seen)}
        url = self.page_url()
        return {'url': url} if url else {}

    def scroll(self, direction):
        document = self.call('Runtime.evaluate', {'expression': 'document', 'returnByValue': False},
                             session=True)['result']['objectId']
        result = self.call('Runtime.callFunctionOn', {
            'objectId': document, 'functionDeclaration': SCROLL_FUNCTION,
            'arguments': [{'value': direction}], 'returnByValue': True}, session=True)
        value = result.get('result', {}).get('value')
        if not isinstance(value, dict) or set(value) != {'position', 'text'}:
            raise ValueError('Invalid scroll result')
        position = value['position']
        if type(position) not in (int, float) or not 0 <= position <= 1:
            raise ValueError('Invalid scroll result')
        text = value['text'] if isinstance(value['text'], str) else ''
        text = text.encode('utf-8')[:SCROLL_TEXT_BYTES].decode('utf-8', 'ignore')
        return {'position': round(float(position), 2), 'text': text}

    def scroll_height(self):
        document = self.call('Runtime.evaluate', {'expression': 'document', 'returnByValue': False},
                             session=True)['result']['objectId']
        value = self.call('Runtime.callFunctionOn', {
            'objectId': document, 'functionDeclaration': SCROLL_HEIGHT_FUNCTION, 'returnByValue': True},
            session=True).get('result', {}).get('value')
        return value if type(value) in (int, float) else None

    def wait_for_growth(self, deadline):
        """Wait until the scrolled area stops growing, at most SCROLL_SCREEN_WAIT, and never past the
        command deadline: a feed loads more after a scroll, at its own pace."""
        end = time.monotonic() + SCROLL_SCREEN_WAIT
        if deadline is not None:
            end = min(end, deadline - 2)
        last = self.scroll_height()
        while time.monotonic() + SCROLL_GROWTH_STEP < end:
            time.sleep(SCROLL_GROWTH_STEP)
            height = self.scroll_height()
            if height == last:
                return
            last = height

    def scroll_screens(self, screens):
        """Scroll down up to ``screens`` screens and return the text of each new screen. It stops at the
        end of a page that did not grow, at the text budget, or before the command deadline."""
        texts, size, done, position, last = [], 0, 0, 0.0, None
        for index in range(screens):
            if index:
                deadline = self.command_deadline
                if deadline is not None and time.monotonic() + SCROLL_SCREEN_WAIT + 2 >= deadline:
                    break
                self.wait_for_growth(deadline)
            result = self.scroll('down')
            done, position = done + 1, result['position']
            text = result['text']
            if text and text != last:
                piece = text.encode('utf-8')[:max(0, SCROLL_COLLECT_BYTES - size)].decode('utf-8', 'ignore')
                if piece:
                    texts.append(piece)
                    size += len(piece.encode('utf-8')) + 1
            if size >= SCROLL_COLLECT_BYTES or (text == last and position >= 1):
                break
            last = text
        return {'position': position, 'text': '\n'.join(texts), 'screens': done}

    def scroll_end(self):
        """Load the page to its end, then count its read parts."""
        loads, complete, position = 0, False, 0.0
        height = self.scroll_height()
        while loads < SCROLL_END_LOADS:
            deadline = self.command_deadline
            if deadline is not None and time.monotonic() + SCROLL_END_WAIT + 3 >= deadline:
                break
            position = self.scroll('bottom')['position']
            loads += 1
            end, grown = time.monotonic() + SCROLL_END_WAIT, None
            while time.monotonic() < end:
                time.sleep(SCROLL_GROWTH_STEP)
                now = self.scroll_height()
                if now is not None and height is not None and now > height:
                    grown = now
                    break
            if grown is None:
                complete = True
                break
            # More loaded: let it settle, as a scroll of several screens does.
            self.wait_for_growth(deadline)
            height = self.scroll_height()
        value = self.page_function(READ_FUNCTION)
        parts = read_parts(bounded_text(value.get('text') if isinstance(value, dict) else None, READ_SOURCE_BYTES))
        return {'position': position, 'loads': loads, 'complete': complete, 'parts': len(parts),
                'characters': sum(len(item) for item in parts)}

    def read_part(self, part):
        """One part of the page text with its count; links come with part 1 only."""
        if type(part) is not int or not 1 <= part <= READ_PART_LIMIT:
            raise ValueError('Invalid read part')
        value = self.page_function(READ_FUNCTION)
        if not isinstance(value, dict):
            value = {}
        source = bounded_text(value.get('text'), READ_SOURCE_BYTES)
        parts = read_parts(source)
        result = {'text': parts[part - 1] if part <= len(parts) else '',
                  'url': self.page_string('String(location.href)', URL_LIMIT),
                  'title': self.page_string('String(document.title)', TITLE_LIMIT),
                  'part': part, 'parts': len(parts), 'characters': sum(len(item) for item in parts)}
        frames = {key: value.get(key) for key in ('same_origin', 'cross_origin')}
        if (all(type(count) is int and 0 <= count <= 1024 for count in frames.values())
                and any(frames.values())):
            result['frames'] = frames
        if part == 1:
            links = self.page_links()
            if links:
                result['links'] = links
        return result

    def own_page(self):
        """The one page of a standalone browser, in the shape of the shared `inspect-selected` reply.

        The address is the one that Chrome's browser process gives for the page, so a script of the
        page cannot change it."""
        target = self.own_target
        targets = self.call('Target.getTargets').get('targetInfos', [])
        info = next((item for item in targets if isinstance(item, dict) and item.get('targetId') == target),
                    None) if target and isinstance(targets, list) else None
        if info is None or not info.get('url'):
            raise ValueError('Selected page unavailable')
        return {'target': target, 'url': bounded_string(info['url'], URL_LIMIT), 'selected': True}

    def page_function(self, declaration, *arguments):
        """Call one fixed function on the page's document; arguments travel as CDP values."""
        document = self.call('Runtime.evaluate', {'expression': 'document', 'returnByValue': False},
                             session=True)['result']['objectId']
        result = self.call('Runtime.callFunctionOn', {
            'objectId': document, 'functionDeclaration': declaration,
            'arguments': [{'value': argument} for argument in arguments],
            'returnByValue': True}, session=True)
        return result.get('result', {}).get('value')

    def upload_ref(self, request):
        """Attach one file in the member's home to the file field the ref names.

        It returns the file's name, size and sha256, never its content. A guest application
        guard: the host review and the egress policy decide where the page sends it."""
        checked = upload_file(request['path'])
        if 'refused' in checked:
            return checked
        index = ref_index(request['ref'])
        if request['role'] not in OUTLINE_ROLES or not isinstance(request['name'], str):
            raise ValueError('Invalid reference')
        bounded_string(request['name'], OUTLINE_NAME_LIMIT * 4)
        document = self.call('Runtime.evaluate', {'expression': 'document', 'returnByValue': False},
                             session=True)['result']['objectId']
        answer = self.call('Runtime.callFunctionOn', {
            'objectId': document, 'functionDeclaration': OUTLINE_FUNCTION,
            'arguments': [{'value': value} for value in
                          ('file', index, request['role'], request['name'], '', 'file')],
            'returnByValue': False}, session=True).get('result', {})
        element = answer.get('objectId') if answer.get('type') == 'object' else None
        try:
            if element and answer.get('subtype') == 'node':
                self.call('DOM.setFileInputFiles', {'files': [checked['path']], 'objectId': element},
                          session=True)
                return {key: checked[key] for key in ('name', 'bytes', 'sha256')}
            if element and answer.get('subtype') is None:
                # A plain object comes back by reference; the function's only one is {stale: true}.
                return {'stale': True}
        finally:
            if element:
                try:
                    self.call('Runtime.releaseObject', {'objectId': element}, session=True)
                except (RuntimeError, TimeoutError):
                    pass
        if answer.get('type') == 'string' and answer.get('value') == 'not-a-file-field':
            return {'refused': 'not-a-file-field'}
        raise ValueError('Invalid outline result')

    def outline_call(self, mode, request, value='', kind=''):
        index = ref_index(request['ref'])
        if request['role'] not in OUTLINE_ROLES or not isinstance(request['name'], str):
            raise ValueError('Invalid reference')
        bounded_string(request['name'], OUTLINE_NAME_LIMIT * 4)
        answer = self.page_function(OUTLINE_FUNCTION, mode, index, request['role'], request['name'],
                                    value, kind)
        if not isinstance(answer, dict):
            raise ValueError('Invalid outline result')
        return answer

    def snapshot(self, part):
        """One part of the page outline: each node has a ref, role and name."""
        if type(part) is not int or not 1 <= part <= READ_PART_LIMIT:
            raise ValueError('Invalid outline part')
        outline = outline_checked(self.page_function(OUTLINE_FUNCTION, 'list', 0, '', '', '', ''))
        url = self.page_string('String(location.href)', URL_LIMIT)
        parts = outline_parts(outline['nodes'])
        return {'snapshot': outline_id(url, outline['nodes']), 'url': url,
                'title': self.page_string('String(document.title)', TITLE_LIMIT),
                'nodes': parts[part - 1] if part <= len(parts) else [], 'part': part,
                'parts': len(parts), 'count': len(outline['nodes']), 'more': outline['more'],
                'frames': {'same_origin': outline['same_origin'], 'cross_origin': outline['cross_origin']}}

    def settled_url(self, before):
        """The page address after an input, waiting briefly for a navigation it started."""
        url = self.page_url()
        if before is not None:
            deadline = time.monotonic() + PRESS_SETTLE_SECONDS
            if self.command_deadline is not None:
                deadline = min(deadline, self.command_deadline - 1)
            while url == before and time.monotonic() < deadline:
                time.sleep(0.1)
                url = self.page_url(max(0.1, min(PROBE_SECONDS, deadline - time.monotonic())))
        return {'url': url} if url else {}

    def click_ref(self, request):
        before = self.page_url()
        located = self.outline_call('locate', request)
        if located.get('stale') is True:
            return {'stale': True}
        if located.get('outside') is True:
            return {'outside': True}
        x, y = located.get('x'), located.get('y')
        if type(x) is not int or type(y) is not int or not (0 <= x < VIEWPORT[0] and 0 <= y < VIEWPORT[1]):
            return {'outside': True}
        seen = set(self.downloads)
        # The pointer moves to the point first, as a person's does; a page that acts on
        # hover or pointer position then sees the press where it is.
        self.call('Input.dispatchMouseEvent', {'type': 'mouseMoved', 'x': x, 'y': y}, session=True)
        for kind in ('mousePressed', 'mouseReleased'):
            self.call('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y,
                      'button': 'left', 'clickCount': 1}, session=True)
        return {**self.settled_url(before), **self.download_since(seen)}

    def type_ref(self, request):
        text = request['text']
        if not isinstance(text, str) or len(text.encode('utf-8')) > 512:
            raise ValueError('Invalid input')
        expected_kind = request.get('input_kind', '')
        if expected_kind and (not isinstance(expected_kind, str) or expected_kind not in INPUT_FORMATS):
            raise ValueError('Invalid input kind')
        if 'input_kind' in request and not expected_kind:
            raise ValueError('Invalid input kind')
        focused = self.outline_call('focus', request, kind=expected_kind)
        rejected = read_only_reply(focused)
        if rejected is not None:
            return rejected
        if focused.get('focused') is not True:
            return {'stale': True}
        if 'kind' in focused:
            return self.set_input_value(request, focused['kind'], text)
        # The field's text is selected, so the new text replaces it.
        if text:
            self.call('Input.insertText', {'text': text}, session=True)
        else:
            self.press('Delete')
        return {}

    def set_input_value(self, request, kind, text):
        """Set a date, time, colour or range field, which ignores inserted text."""
        pattern = INPUT_FORMATS.get(kind) if isinstance(kind, str) else None
        if pattern is None:
            raise ValueError('Invalid outline result')
        if not input_value_valid(kind, text):
            # Focus can have run; no value setter or input/change events run.
            return {'invalid': kind}
        answer = self.outline_call('value', request, text, kind)
        rejected = read_only_reply(answer, kind)
        if rejected is not None:
            return rejected
        if answer.get('stale') is True:
            return {'stale': True}
        value = answer.get('value')
        if not isinstance(value, str) or answer.get('kind') != kind:
            raise ValueError('Invalid outline result')
        return {'value': bounded_text(value, OUTLINE_NAME_LIMIT * 4)[:OUTLINE_NAME_LIMIT], 'kind': kind}

    def select_option(self, request):
        value = request['value']
        if not isinstance(value, str) or not value or len(value.encode('utf-8')) > SELECT_VALUE_LIMIT:
            raise ValueError('Invalid option')
        answer = self.outline_call('select', request, value)
        if answer.get('stale') is True:
            return {'stale': True}
        if answer.get('missing') is True:
            return {'missing': True}
        label = answer.get('selected')
        if not isinstance(label, str):
            raise ValueError('Invalid outline result')
        return {'selected': bounded_text(label, OUTLINE_NAME_LIMIT * 4)[:OUTLINE_NAME_LIMIT]}

    def back(self):
        history = self.call('Page.getNavigationHistory', session=True)
        index, entries = history.get('currentIndex'), history.get('entries')
        if (type(index) is not int or not isinstance(entries, list) or not 0 <= index < len(entries)
                or len(entries) > 1024):
            raise ValueError('Invalid history')
        if index == 0:
            return {'moved': False}
        entry = entries[index - 1]
        if not isinstance(entry, dict) or type(entry.get('id')) is not int:
            raise ValueError('Invalid history')
        before = self.page_url()
        self.call('Page.navigateToHistoryEntry', {'entryId': entry['id']}, session=True)
        deadline = time.monotonic() + HISTORY_SECONDS
        url = self.page_url()
        while url == before and time.monotonic() < deadline:
            time.sleep(0.1)
            url = self.page_url()
        self.wait_ready()
        url = self.page_url() or url
        return {'url': url} if url else {}

    def reload(self):
        self.call('Page.reload', {}, session=True)
        time.sleep(0.2)
        self.wait_ready()
        url = self.page_url()
        return {'url': url} if url else {}

    def list_tabs(self, selected_target):
        """The browser's page tabs, bounded; from the browser process, not a page."""
        targets = self.call('Target.getTargets').get('targetInfos', [])
        if not isinstance(targets, list) or len(targets) > 512:
            raise ValueError('Browser targets unavailable')
        tabs = []
        for target in targets:
            if not isinstance(target, dict) or target.get('type') != 'page':
                continue
            identifier = bounded_string(target.get('targetId'), 128)
            url = bounded_text(target.get('url'), URL_LIMIT)
            if not identifier or not url:
                continue
            tabs.append({'target': identifier, 'url': url,
                         'title': bounded_text(target.get('title'), TITLE_LIMIT),
                         'selected': identifier == selected_target})
            if len(tabs) >= TAB_LIMIT:
                break
        return {'tabs': tabs}

    def select_tab(self, target, digest):
        """Bring one listed tab to the front when it still shows the listed address."""
        if not isinstance(target, str) or not isinstance(digest, str):
            raise ValueError('Invalid tab')
        targets = self.call('Target.getTargets').get('targetInfos', [])
        for info in targets if isinstance(targets, list) else []:
            if (isinstance(info, dict) and info.get('type') == 'page' and info.get('targetId') == target
                    and isinstance(info.get('url'), str)
                    and hashlib.sha256(info['url'].encode('utf-8')).hexdigest() == digest):
                self.call('Target.activateTarget', {'targetId': target})
                return {'url': bounded_string(info['url'], URL_LIMIT)}
        return {'stale': True}

    def page_event(self, message):
        """Track the page dialog from Chrome's events; content is bounded, never logged."""
        if not isinstance(message, dict) or 'id' in message:
            return
        method, session = message.get('method'), message.get('sessionId')
        params = message.get('params') if isinstance(message.get('params'), dict) else {}
        if method == 'Page.javascriptDialogOpening' and isinstance(session, str) and session:
            kind = params.get('type')
            self.dialog = {'session': session, 'target': self.session_targets.get(session),
                           'type': kind if kind in DIALOG_TYPES else 'alert',
                           'message': bounded_text(params.get('message'), DIALOG_MESSAGE_BYTES),
                           'default': bounded_text(params.get('defaultPrompt'), DIALOG_TEXT_BYTES)}
        elif (method == 'Page.javascriptDialogClosed' and self.dialog is not None
                and self.dialog['session'] == session):
            self.release_dialog()
        elif method == 'Browser.downloadWillBegin' and isinstance(params.get('guid'), str):
            print('BROWSER_DOWNLOAD begin', flush=True)
            if params['guid'] not in self.downloads and len(self.downloads) < DOWNLOAD_RECORDS:
                self.downloads[params['guid']] = {'name': download_name(params.get('suggestedFilename')),
                                                  'bytes': 0, 'state': 'in_progress'}
                self.download_totals[params['guid']] = None
        elif method == 'Browser.downloadProgress' and params.get('guid') in self.downloads:
            record = self.downloads[params['guid']]
            received = params.get('receivedBytes')
            if type(received) in (int, float) and 0 <= received < 2 ** 53:
                record['bytes'] = int(received)
            total = params.get('totalBytes')
            if type(total) in (int, float) and 0 < total < 2 ** 53:
                self.download_totals[params['guid']] = int(total)
            if params.get('state') in ('completed', 'canceled'):
                record['state'] = params['state']
            # Chrome saves "Images (19).txt" when "Images.txt" exists. Its completed event
            # gives the saved path; a name in the Downloads folder replaces the suggested one.
            path = params.get('filePath')
            if (params.get('state') == 'completed' and isinstance(path, str)
                    and os.path.dirname(path) == DOWNLOADS and download_name(os.path.basename(path))):
                record['name'] = download_name(os.path.basename(path))
            state = params.get('state') if params.get('state') in ('inProgress', 'completed', 'canceled') else 'other'
            print('BROWSER_DOWNLOAD progress state=%s received=%d total=%s' % (
                state, record['bytes'], self.download_totals.get(params['guid'])), flush=True)

    def download_since(self, seen):
        """The first download that began after ``seen`` guids, as the settle wait saw it.

        The earlier version waited up to 3 seconds for an unfinished download by
        reading the pipe directly; on dev (2026-11-13) every click whose download had not finished
        then ended as an unknown outcome. The settle wait before this already read the events, so a
        download that is still running reports ``in_progress`` and the click returns at once.
        """
        started = [guid for guid in self.downloads if guid not in seen]
        print('BROWSER_DOWNLOAD check started=%d known=%d' % (len(started), len(self.downloads)), flush=True)
        if not started:
            return {}
        guid = started[0]
        record = self.downloads[guid]
        total = self.download_totals.get(guid)
        if record['state'] == 'in_progress' and total is not None and record['bytes'] >= total:
            # Every byte arrived but Chrome did not finish the file: its download check
            # flagged it and waits for Keep or Discard, which no one gives, and the page then stops
            # answering. The owner chose (2026-11-13) to cancel such a download and report it as held.
            try:
                self.call('Browser.cancelDownload', {'guid': guid})
                record['state'] = 'held'
                print('BROWSER_DOWNLOAD held canceled', flush=True)
            except (RuntimeError, TimeoutError) as exc:
                print('BROWSER_DOWNLOAD held cancel-failed ' + type(exc).__name__, flush=True)
        return {'download': dict(record)} if record['name'] else {}

    def release_dialog(self):
        """Forget the dialog and detach the shared-tab session kept for it."""
        session, self.dialog = self.dialog['session'], None
        # Only a shared-tab session is the relay's to detach; the standalone
        # browser keeps its one session.
        if self.session_targets.pop(session, None) is not None and session != self.session:
            self.pending_detaches[session] = None

    def dialog_info(self):
        info = {'type': self.dialog['type'], 'message': self.dialog['message']}
        if self.dialog['type'] == 'prompt' and self.dialog['default']:
            info['default'] = self.dialog['default']
        return info

    def pending_dialog(self):
        """The open dialog, after reading any close event already sent."""
        if self.dialog is None:
            return None
        self.receive({0}, time.monotonic() + 0.05)
        return self.dialog

    def dialog_command(self, action, request):
        """Answer a shared-tab command while that tab's dialog is open."""
        targets = self.call('Target.getTargets').get('targetInfos', [])
        info = next((target for target in targets if isinstance(target, dict)
                     and target.get('targetId') == self.dialog['target']), None) \
            if isinstance(targets, list) else None
        if info is None:
            self.release_dialog()
            raise ValueError('Selected page unavailable')
        url = bounded_string(info.get('url'), URL_LIMIT)
        if not url:
            raise ValueError('Selected page unavailable')
        if action == 'inspect-selected':
            return {'target': self.dialog['target'], 'url': url, 'selected': True}
        if (request['target'] != self.dialog['target']
                or request['url_digest'] != hashlib.sha256(url.encode('utf-8')).hexdigest()):
            raise ValueError('Selected page changed')
        if action == 'dialog':
            return self.answer_dialog(request)
        return {'dialog': self.dialog_info(), 'blocked': True}

    def answer_dialog(self, request):
        """Accept or dismiss the open dialog; text is only for a prompt."""
        accept, text = request['accept'], request.get('text')
        if type(accept) is not bool or (text is not None and (
                not isinstance(text, str) or len(text.encode('utf-8')) > DIALOG_TEXT_BYTES)):
            raise ValueError('Invalid dialog answer')
        if self.dialog is None:
            return {'open': False}
        if text is not None and (self.dialog['type'] != 'prompt' or not accept):
            return {'handled': False, 'dialog': self.dialog_info()}
        params = {'accept': accept, **({'promptText': text} if text is not None else {})}
        session = self.dialog['session']
        ident = self.send('Page.handleJavaScriptDialog', params, session,
                          self.command_deadline or time.monotonic() + PROBE_SECONDS)
        reply = self.receive({ident}, min(self.command_deadline or time.monotonic() + PROBE_SECONDS,
                                          time.monotonic() + PROBE_SECONDS)).get(ident)
        if reply is None:
            self.abandon(ident, 'Page.handleJavaScriptDialog')
            raise TimeoutError('Browser command timed out')
        if 'error' in reply:
            raise RuntimeError('Browser command failed')
        # Read the close event; without one the answered dialog is still forgotten.
        self.receive({0}, time.monotonic() + 0.2)
        if self.dialog is not None and self.dialog['session'] == session:
            self.release_dialog()
        return {'handled': True}

    def command(self, request):
        # Startup and every CDP exchange share one absolute command deadline.
        self.command_deadline = time.monotonic() + 12
        try:
            try:
                result = self._command(request)
            except DialogOpen:
                return {'dialog': self.dialog_info()}
            if time.monotonic() >= self.command_deadline:
                raise TimeoutError('Browser command timed out')
            return result
        finally:
            self.command_deadline = None

    def _command(self, request, page_checked=False):
        action = request['action']
        if action not in RELAY_ACTIONS:
            raise ValueError('Unsupported command')
        if action == 'close' and not self.running():
            # Closing a browser that is not running is done; it is never
            # launched just to be closed.
            self.release_process()
            return {}
        self.start()
        if action != 'close':
            self.download_events()
        if action == 'inspect-selected':
            # The browser process answers this, so an open dialog of the page does not block it.
            return self.own_page()
        if action != 'close' and self.pending_dialog() is not None:
            # Only an answer reaches a page whose dialog is open.
            if action == 'dialog':
                return self.answer_dialog(request)
            return {'dialog': self.dialog_info(), 'blocked': True}
        if action == 'dialog':
            return {'open': False}
        if action in ('tabs', 'tab'):
            # Tabs are the member's shared browser; the standalone relay has one page.
            raise ValueError('Unsupported command')
        if _overlay is not None and action in _overlay.EXTRA_ACTIONS:
            return _overlay.handle_command(self, request, page_checked=page_checked)
        if action == 'navigate':
            url = request['url']
            if not isinstance(url, str) or len(url) > 2048 or not url.startswith(('http://', 'https://')):
                raise ValueError('Unsupported URL')
            result = self.call('Page.navigate', {'url': url}, session=True)
            # Page readiness is observed separately; navigation is not an effect outcome.
            return {'error': result['errorText']} if result.get('errorText') else self.navigated_page()
        if action == 'type':
            if not isinstance(request['text'], str) or len(request['text']) > 512:
                raise ValueError('Invalid input')
            self.call('Input.insertText', {'text': request['text']}, session=True)
        if action == 'click':
            x, y = request['x'], request['y']
            if type(x) is not int or type(y) is not int or not (0 <= x < VIEWPORT[0] and 0 <= y < VIEWPORT[1]):
                raise ValueError('Invalid position')
            for kind in ('mousePressed', 'mouseReleased'):
                self.call('Input.dispatchMouseEvent', {'type': kind, 'x': x, 'y': y,
                          'button': 'left', 'clickCount': 1}, session=True)
        if action == 'find':
            text = request['text']
            try:
                if not isinstance(text, str) or not text or len(text.encode('utf-8')) > FIND_TEXT_LIMIT:
                    raise ValueError
            except UnicodeError:
                raise ValueError('Invalid search text') from None
            self.wait_ready()
            return {'matches': self.find(text)}
        if action == 'press':
            return self.press(request['key'])
        if action == 'scroll':
            if request['direction'] == 'end' and 'screens' not in request:
                self.wait_ready()
                return self.scroll_end()
            if request['direction'] not in SCROLL_DIRECTIONS:
                raise ValueError('Invalid scroll direction')
            screens = request.get('screens', 1)
            if (type(screens) is not int or not 1 <= screens <= SCROLL_SCREENS
                    or (screens > 1 and request['direction'] != 'down')):
                raise ValueError('Invalid scroll screens')
            self.wait_ready()
            return self.scroll(request['direction']) if 'screens' not in request else self.scroll_screens(screens)
        if action == 'read' and 'part' in request:
            self.wait_ready()
            return self.read_part(request['part'])
        if action == 'snapshot':
            self.wait_ready()
            return self.snapshot(request['part'])
        if action == 'click-ref':
            return self.click_ref(request)
        if action == 'type-ref':
            return self.type_ref(request)
        if action == 'select':
            return self.select_option(request)
        if action == 'upload':
            return self.upload_ref(request)
        if action == 'back':
            return self.back()
        if action == 'reload':
            return self.reload()
        if action in ('screenshot', 'read'):
            self.wait_ready()
            shot = self.call('Page.captureScreenshot', {'format': 'png'}, session=True)['data'] if action == 'screenshot' else None
            text = self.page_string('document.body.innerText.slice(0,8192)', 8192)
            url = self.page_string('String(location.href)', URL_LIMIT)
            title = self.page_string('String(document.title)', TITLE_LIMIT)
            result = {'text': text, 'url': url, 'title': title}
            if action == 'screenshot':
                return {**result, 'png': shot}
            links = self.page_links()
            return {**result, 'links': links} if links else result
        if action == 'close':
            self.call('Browser.close')
            remaining = self.command_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Browser command timed out')
            try:
                self.process.wait(timeout=min(5, remaining))
            except subprocess.TimeoutExpired:
                # Chrome did not exit after Browser.close: stop it, and report
                # the closed timeout reason rather than an unclassified error.
                self.process.kill()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
                self.release_process()
                raise TimeoutError('Browser command timed out') from None
            self.release_process()
        return {}


RELAY_ACTIONS = frozenset({'navigate', 'screenshot', 'read', 'type', 'click', 'close', 'find',
                           'press', 'scroll', 'snapshot', 'click-ref', 'type-ref', 'select',
                           'back', 'reload', 'tabs', 'tab', 'dialog', 'upload',
                           'inspect-selected'}
                          | (_overlay.EXTRA_ACTIONS if _overlay is not None else set()))


def marked_command(browser, request, *, clock=time.monotonic, out=None):
    """Run one host command between two content-free console markers.

    The vsock loop serves one connection at a time, so a command that never
    returns refuses every later connection: one generation on iteration 594
    printed BROWSER_RELAY_READY and then failed every handshake. The markers
    name only a closed action and whole seconds, never a URL, text or result.
    """
    out = out or sys.stdout
    action = request.get('action') if isinstance(request, dict) else None
    label = action if action in RELAY_ACTIONS else 'other'
    started = clock()
    print(f'BROWSER_RELAY_COMMAND {label} start', file=out, flush=True)
    outcome = 'failed'
    try:
        result = browser.command(request)
        outcome = 'done'
        return result
    finally:
        print(f'BROWSER_RELAY_COMMAND {label} {outcome} {int(clock() - started)}s', file=out, flush=True)


def serve_connection(browser, connection):
    """One host command on one connection, and its closed reply."""
    with connection:
        connection.settimeout(15)
        try:
            with connection.makefile('rb') as source:
                line = source.readline(16385)
            if len(line) > 16384:
                raise ValueError('Oversized request')
            result = {'ok': True, 'result': marked_command(browser, json.loads(line))}
        except Exception as exc:
            result = {'ok': False, 'reason': rejection_reason(exc)}
        encoded = json.dumps(result).encode() + b'\n'
        if len(encoded) <= MAX:
            try:
                connection.sendall(encoded)
            except OSError:
                pass


def serve(browser=None, *, concurrent=False):
    """Serve host commands; `concurrent` gives each connection its own thread.

    One Browser takes one command at a time, so only the session router is served concurrently:
    it forwards each command to the process that owns that session's Chrome.
    """
    browser = browser or Browser()
    with socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM) as server:
        server.bind((socket.VMADDR_CID_ANY, 5000))
        server.listen(8 if concurrent else 1)
        print('BROWSER_RELAY_READY', flush=True)
        while True:
            connection, _ = server.accept()
            if concurrent:
                threading.Thread(target=serve_connection, args=(browser, connection), daemon=True).start()
            else:
                serve_connection(browser, connection)


def serve_controller(browser=None, path=CONTROLLER_SOCKET):
    """Own one visible browser and accept only fixed commands over a local socket."""
    browser = browser or Browser(visible=True)
    browser.load_checkpoint()
    browser.start()
    if os.path.lexists(path):
        os.unlink(path)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(1)
        print('BROWSER_CONTROLLER_READY', flush=True)
        while True:
            connection, _ = server.accept()
            with connection:
                connection.settimeout(15)
                try:
                    with connection.makefile('rb') as source:
                        line = source.readline(16385)
                    if not line or len(line) > 16384 or not line.endswith(b'\n'):
                        raise ValueError('Invalid controller framing')
                    request = json.loads(line)
                    if request == {'action': 'open-window'}:
                        outcome = browser.open_window()
                    elif isinstance(request, dict) and set(request) == {'action', 'url'} \
                            and request['action'] == 'open-url':
                        outcome = browser.open_url(request['url'])
                    elif request == {'action': 'shutdown-for-fence'}:
                        outcome = browser.shutdown_for_fence()
                    else:
                        outcome = browser.shared_command(request)
                        if _overlay is not None:
                            outcome = _overlay.filter_reply(browser, outcome)
                    result = {'ok': True, 'result': outcome}
                except Exception as exc:
                    reason = rejection_reason(exc)
                    print('BROWSER_REJECTED ' + reason, flush=True)
                    if reason in ('unavailable', 'cdp-error', 'other'):
                        print('BROWSER_REJECT_PLACE ' + rejection_place(exc), flush=True)
                    if type(exc) is ValueError and str(exc) in _DIAGNOSTIC_VALUE_ERRORS:
                        print('BROWSER_REJECT_DETAIL ' + str(exc).replace(' ', '_'), flush=True)
                    result = {'ok': False, 'reason': reason}
                encoded = json.dumps(result).encode() + b'\n'
                if len(encoded) <= MAX:
                    try:
                        connection.sendall(encoded)
                    except OSError:
                        pass


def proxy_command(request, path=CONTROLLER_SOCKET):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(15)
        connection.connect(path)
        line = json.dumps(request, separators=(',', ':')).encode() + b'\n'
        if len(line) > 16384:
            raise ValueError('Oversized request')
        connection.sendall(line)
        with connection.makefile('rb') as source:
            reply = source.readline(MAX + 1)
        if len(reply) > MAX or not reply.endswith(b'\n'):
            raise ValueError('Invalid controller response')
        value = json.loads(reply)
        if (isinstance(value, dict) and set(value) == {'ok', 'reason'} and value['ok'] is False
                and value['reason'] in REJECTION_REASONS):
            raise ControllerRejected(value['reason'])
        if not isinstance(value, dict) or set(value) != {'ok', 'result'} or value['ok'] is not True:
            raise ValueError('Controller denied')
        return value['result']


def session_checked(value):
    """A session key as a canonical UUID: it becomes a folder name and a socket name."""
    if not isinstance(value, str) or str(UUID(value)) != value:
        raise ValueError('Invalid session')
    return value


def memory_available_kib(path='/proc/meminfo'):
    with open(path) as source:
        for line in source:
            if line.startswith('MemAvailable:'):
                return int(line.split()[1])
    raise OSError('MemAvailable unavailable')


class SessionRouter:
    """The proxy's destinations: the shared visible browser, and one hidden Chrome for each session.

    A command without `session` goes to the visible controller, as before. A command with one
    goes to that session's own process, which this router starts on the first command. Each
    process takes one command at a time, so two sessions do not wait for one another.
    """

    def __init__(self, path=CONTROLLER_SOCKET, *, spawn=subprocess.Popen, forward=proxy_command,
                 available=memory_available_kib, clock=time.monotonic, sleep=time.sleep):
        self.path, self.spawn, self.forward = path, spawn, forward
        self.available, self.clock, self.sleep = available, clock, sleep
        self.processes = {}
        self._starting = {}
        self._session_locks = {}
        self._fencing = 0
        self.lock = threading.Lock()

    @contextmanager
    def _session_guard(self, key):
        with self.lock:
            entry = self._session_locks.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._session_locks[key] = entry
            entry[1] += 1
            session_lock = entry[0]
        session_lock.acquire()
        try:
            yield
        finally:
            session_lock.release()
            with self.lock:
                entry[1] -= 1
                if entry[1] == 0 and self._session_locks.get(key) is entry:
                    del self._session_locks[key]

    def command(self, request):
        if request == FENCE_REQUEST:
            # Wait for any in-flight starts to settle and block new ones so every live
            # hidden Chrome is flushed before the host stops the guest.
            with self.lock:
                self._fencing += 1
                pending = sorted(self._starting)
            try:
                for key in pending:
                    with self._session_guard(key):
                        pass
                with self.lock:
                    keys = [key for key, process in self.processes.items() if process.poll() is None]
                for key in keys:
                    try:
                        self.forward(dict(FENCE_REQUEST), SESSION_SOCKET % key)
                    except Exception:
                        pass  # A session that does not answer has nothing this router can flush.
                return self.forward(request, self.path)
            finally:
                with self.lock:
                    self._fencing -= 1
        if not isinstance(request, dict) or 'session' not in request:
            return self.forward(request, self.path)
        request = dict(request)
        key = session_checked(request.pop('session'))
        path, process = self._ensure_started(key)
        try:
            return self.forward(request, path)
        except (ConnectionRefusedError, FileNotFoundError):
            # The session closed for idleness between the check and the connect: nothing was sent.
            path, _ = self._ensure_started(key, restart=True, failed=process)
            return self.forward(request, path)

    def started(self, key, *, restart=False):
        """The socket of a running session process, started here when there is none."""
        return self._ensure_started(key, restart=restart)[0]

    def _ensure_started(self, key, *, restart=False, failed=None):
        path = SESSION_SOCKET % key
        if not restart:
            with self.lock:
                if self._fencing:
                    raise ControllerRejected('unavailable')
                process = self.processes.get(key)
                if process is not None and key not in self._starting and process.poll() is None:
                    return path, process
        with self._session_guard(key):
            with self.lock:
                if self._fencing:
                    raise ControllerRejected('unavailable')
                old = None
                process = self.processes.get(key)
                if process is not None:
                    already_restarted = restart and failed is not None and process is not failed
                    if (not restart or already_restarted) and process.poll() is None:
                        return path, process
                    old = process
                    self._starting[key] = old
            try:
                if old is not None and old.poll() is None:
                    old.wait(timeout=SESSION_START_SECONDS)
                with self.lock:
                    if old is not None and self.processes.get(key) is old:
                        self.processes.pop(key, None)
                    if self._fencing:
                        raise ControllerRejected('unavailable')
                    self.processes = {name: live for name, live in self.processes.items() if live.poll() is None}
                    other_starting = sum(1 for name in self._starting if name != key and name not in self.processes)
                    if (len(self.processes) + other_starting >= SESSION_LIMIT
                            or self.available() < (other_starting + 1) * SESSION_MEMORY_KIB):
                        raise ControllerRejected('unavailable')
                    self._starting[key] = None
                with open(SESSION_LOG, 'ab') as log:
                    process = self.spawn(
                        [sys.executable, os.path.abspath(__file__), '--session', key],
                        stdin=subprocess.DEVNULL, stdout=log, stderr=log)
                with self.lock:
                    self._starting[key] = process
                deadline = self.clock() + SESSION_START_SECONDS
                while True:
                    try:
                        with socket.socket(socket.AF_UNIX) as probe:
                            probe.settimeout(1)
                            probe.connect(path)
                        with self.lock:
                            self.processes[key] = process
                            self._starting.pop(key, None)
                        return path, process
                    except OSError:
                        if process.poll() is not None or self.clock() >= deadline:
                            _stop_process(process)
                            raise ControllerRejected('unavailable') from None
                        self.sleep(.1)
            finally:
                with self.lock:
                    self._starting.pop(key, None)


def _stop_process(process):
    """Terminate and reap a timed-out session process before releasing its guard."""
    if process.poll() is not None:
        return
    if hasattr(process, 'terminate'):
        try:
            process.terminate()
        except OSError:
            pass
    if hasattr(process, 'wait'):
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            if hasattr(process, 'kill'):
                try:
                    process.kill()
                except OSError:
                    pass
                try:
                    process.wait(timeout=2)
                except Exception:
                    pass
        except Exception:
            pass


def serve_session(key, *, browser=None, idle=SESSION_IDLE_SECONDS):
    """Own one session's hidden Chrome and profile; take the standalone relay's commands."""
    global PROFILE, LOG
    key = session_checked(key)
    PROFILE = os.path.join(SESSION_ROOT, key)
    LOG = os.path.join(PROFILE, 'browser-relay.log')
    os.makedirs(PROFILE, mode=0o700, exist_ok=True)
    browser = browser or Browser()
    path = SESSION_SOCKET % key
    if os.path.lexists(path):
        os.unlink(path)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        os.chmod(path, 0o600)
        server.listen(8)
        server.settimeout(idle)
        print('BROWSER_SESSION_READY', flush=True)
        try:
            while True:
                try:
                    connection, _ = server.accept()
                except TimeoutError:
                    break
                with connection:
                    connection.settimeout(15)
                    fence = False
                    try:
                        with connection.makefile('rb') as source:
                            line = source.readline(16385)
                        if not line or len(line) > 16384 or not line.endswith(b'\n'):
                            raise ValueError('Invalid controller framing')
                        request = json.loads(line)
                        fence = request == FENCE_REQUEST
                        if fence:
                            browser.command({'action': 'close'})
                            os.sync()
                            outcome = {'flushed': True}
                        else:
                            if not isinstance(request, dict):
                                raise ValueError('Invalid controller request')
                            # A probe connects and sends nothing; only a command is marked.
                            outcome = marked_command(browser, request)
                            if _overlay is not None:
                                outcome = _overlay.filter_reply(browser, outcome)
                        result = {'ok': True, 'result': outcome}
                    except Exception as exc:
                        result = {'ok': False, 'reason': rejection_reason(exc)}
                    encoded = json.dumps(result).encode() + b'\n'
                    if len(encoded) <= MAX:
                        try:
                            connection.sendall(encoded)
                        except OSError:
                            pass
                    if fence:
                        return
        finally:
            # Unlink first: a command that arrives now finds no socket and starts a new process.
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            try:
                browser.command({'action': 'close'})
            except Exception:
                pass


def open_window(path=CONTROLLER_SOCKET):
    proxy_command({'action': 'open-window'}, path)


def open_url(url, path=CONTROLLER_SOCKET):
    proxy_command({'action': 'open-url', 'url': member_link(url)}, path)


def serve_proxy(path=CONTROLLER_SOCKET):
    deadline = time.monotonic() + 45
    while True:
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(1)
                connection.connect(path)
            break
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError('Visible browser controller unavailable') from exc
            time.sleep(.2)
    serve(SessionRouter(path), concurrent=True)


if _overlay is not None:
    _overlay.bind(sys.modules[__name__], Browser)


if __name__ == '__main__':
    if sys.argv[1:] == ['--controller']:
        serve_controller()
    elif sys.argv[1:] == ['--proxy']:
        serve_proxy()
    elif sys.argv[1:] == ['--open-window']:
        open_window()
    elif len(sys.argv) == 3 and sys.argv[1] == '--open-url':
        open_url(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == '--session':
        serve_session(sys.argv[2])
    elif len(sys.argv) == 1:
        serve()
    else:
        raise SystemExit('Unsupported browser relay mode')
