/* ADR 0224: an interactive page a bot showed. The host checked and compiled its
 * module; the page still treats it as untrusted code. It runs only in the fixed
 * platform frame (/pages/frame/), sandboxed with scripts alone, so it has an
 * opaque origin, no cookie, no storage and no network. The page sends it the
 * compiled module, its data and the colour tokens in one message after the
 * frame says it is ready, and reads back only its height and a short failure.
 * The frame reports `beforeunload` when the page starts a navigation, also to an
 * address that answers 204, and a frame that loads a second document navigated
 * away. In both cases the page removes it and shows the source. Requests that the
 * page sends before that are the record's stated residual.
 * A page runs only where the company allows it (the shell's `pages`), and never
 * in a room. These are application guards; the sandbox is the browser's.
 * A page asks to open an https address with page-kit's Link; the chat shows the whole address and
 * opens it in a new tab only when the member presses Open. One ask at a time; the page cannot change it.
 * A published members-only page opens in a pane (`page:<record>`); the signed-in
 * page reads it from the server, which checks the reader's membership, and runs it here. */
import {conversationAgent} from './share-agent';
import {type FocusEvent as ReactFocusEvent, type KeyboardEvent as ReactKeyboardEvent, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {CopyLink} from './app-pane';
import {ConfirmButton} from './confirm';
import {pageCsrf} from './client';
import {CodeView} from './code-preview';
import {languageOf} from './code-languages';
import {poll} from './polling';
import {themeTokens} from './theme-tokens';
import {printPageFrame} from './page-print';
import {DEFAULT_LINK_POLICY, evaluatePageLink, extractDataUrls, hasUserActivation, normalizePageLinkPolicy, validatePageLink, type PageLinkPolicy} from './page-links';
import {REACH_DETAIL, REACH_NAME, offeredReaches, reachLine} from './reach';
import {Slot} from './slots';

export {evaluatePageLink, type PageLinkPolicy} from './page-links';

export const PAGE = 'application/vnd.agent-platform.page+json';
const FRAME = '/pages/frame/';
// The frame that runs an HTML file; since an internal change it runs at once.
const HTML_FRAME = '/files/run-frame/';
const STARTUP_MS = 10_000;

/** An https address that a page asks to open, or null. */
export function pageLink(value: unknown): string | null {
  const checked = validatePageLink(value);
  return 'href' in checked ? checked.href : null;
}
const MIN_HEIGHT = 160, MAX_HEIGHT = 2400, START_HEIGHT = 480;

type Kept = {title?: string; source: string; data: Record<string, unknown>; module: string; runtime: number};
type LinkNotice = {kind: 'confirm' | 'blocked' | 'copy'; href: string | null; reason: string; copyAllowed: boolean};

let allowed = false, publishing = false, reachSnapshot: unknown = null, fileSharing = false;
let currentLinkPolicy: PageLinkPolicy = DEFAULT_LINK_POLICY;
const listeners = new Set<() => void>();
/** Update the company link policy applied to interactive page links. */
export function setPageLinkPolicy(policy: PageLinkPolicy | null | undefined) {
  const next = policy == null ? DEFAULT_LINK_POLICY : normalizePageLinkPolicy(policy);
  if (JSON.stringify(currentLinkPolicy) === JSON.stringify(next)) return;
  currentLinkPolicy = next;
  listeners.forEach(listener => listener());
}
/** The shell's `pages`: whether the company lets the chat run interactive pages. ADR 0280: and
 * whether a member may share a shown file that is not a page. docs/editions.md decision 2f: `reach` is the snapshot
 * (the shell) that the `share.reach` entries of an extension read for the share of a shown page or file; the open
 * edition offers each reach. */
export function setPagesAllowed(value: boolean, publish = false, reach: unknown = null, files = false, linkPolicy?: PageLinkPolicy | null) {
  const nextPolicy = linkPolicy === undefined ? currentLinkPolicy : (linkPolicy == null ? DEFAULT_LINK_POLICY : normalizePageLinkPolicy(linkPolicy));
  const policyChanged = JSON.stringify(currentLinkPolicy) !== JSON.stringify(nextPolicy);
  if (allowed === value && publishing === publish && reachSnapshot === reach && fileSharing === files && !policyChanged) return;
  allowed = value; publishing = publish; reachSnapshot = reach; fileSharing = files; currentLinkPolicy = nextPolicy;
  listeners.forEach(listener => listener());
}
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
/** ADR 0280: whether Share is offered for a shown file that is not a page. */
export const useFileSharing = () => useSyncExternalStore(subscribe, () => fileSharing);

/** ADR 0280: the shown file a share follows: its conversation and workspace path. */
export type Follow = {conversation: string; path: string};
const followKey = (follow: Follow) => follow.conversation + '\0' + follow.path;
/** The member's active share of a shown file: its link and who can open it. */
export type ExistingShare = {id: string; link: string; reach: 'company' | 'public'; follows: boolean; extra?: Record<string, unknown>};
type Listed = {id?: unknown; state?: string; follows?: boolean; path?: string; conversation?: string; link?: unknown; visibility?: string};
let followed: Map<string, ExistingShare> | null = null, followedLoad: Promise<void> | null = null;
function keep(pages: unknown) {
  followed = new Map((Array.isArray(pages) ? pages as Listed[] : [])
    .filter(page => page.state === 'active' && page.path && page.conversation && typeof page.id === 'string' && typeof page.link === 'string')
    .map(page => [followKey(page as Follow), {id: page.id as string, link: page.link as string,
      reach: page.visibility === 'public' ? 'public' : 'company', follows: !!page.follows, extra: page as Record<string, unknown>}]));
  listeners.forEach(listener => listener());
}
function loadFollowed() {
  followedLoad ??= fetch('/pages/published/api/', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
    .then(response => response.ok ? response.json() : null)
    .then(value => keep(value?.pages)).catch(() => undefined);
}
/** Whether a share of the member follows this shown file; read once per page, kept after each Share. */
export function useFollowed(follow?: Follow) {
  return !!useExistingShare(follow)?.follows;
}
/** The member's active share of this shown file, or null. */
export function useExistingShare(follow?: Follow) {
  const sharing = useSyncExternalStore(subscribe, () => fileSharing || publishing);
  const value = useSyncExternalStore(subscribe, () => follow && followed?.get(followKey(follow)) || null);
  useEffect(() => { if (sharing && follow) loadFollowed(); }, [sharing, !!follow]);
  return value;
}
function rememberFollowed(follow: Follow | undefined, share: ExistingShare) {
  if (!follow) return;
  (followed ??= new Map()).set(followKey(follow), share);
  listeners.forEach(listener => listener());
}

function validateKept(value: unknown): Kept | null {
  if (!value || typeof value !== 'object') return null;
  const candidate = value as Record<string, unknown>;
  return candidate.page === 1 && typeof candidate.source === 'string'
    && typeof candidate.module === 'string' && candidate.data && typeof candidate.data === 'object' && !Array.isArray(candidate.data)
    ? candidate as unknown as Kept : null;
}

type PageShown = {title: string; page: Kept; version?: string; check?: string} | {title: string; file: SharedFileData};
type CachedPageEntry = {reach: string; shown: PageShown};
const MAX_PAGE_CACHE = 8;
const pagePaneCache = new Map<string, CachedPageEntry>();
let pagePaneCacheGen = 0;

function clearPagePaneCache() {
  pagePaneCacheGen++;
  pagePaneCache.clear();
  followed = null;
  followedLoad = null;
}

if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearPagePaneCache);
  window.addEventListener('pagehide', clearPagePaneCache);
}

function parse(text: string): Kept | null {
  try {
    return validateKept(JSON.parse(text));
  } catch { return null; }
}


/** The message that starts a kept page; the colour tokens are read when the frame is ready. */
const pageInit = (page: Kept | null) => () => ({
  type: 'page-init',
  module: page?.module,
  data: page?.data,
  copyAllowed: currentLinkPolicy.copy_allowed,
  ...themeTokens(),
});

function PageFrame({src = FRAME, init, className = 'page-frame', sized = true, title, onClosed}: {src?: string; init: () => Record<string, unknown>;
  className?: string; sized?: boolean; title: string; onClosed: () => void}) {
  const ref = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(START_HEIGHT);
  const [failure, setFailure] = useState('');
  const [startup, setStartup] = useState<'loading' | 'ready' | 'late'>('loading');
  const [attempt, setAttempt] = useState(0);
  const [notice, setNotice] = useState<LinkNotice | null>(null);
  const [copyStatus, setCopyStatus] = useState('');
  const noticeRef = useRef<LinkNotice | null>(null);
  const dataUrlsRef = useRef<Set<string>>(new Set());
  const copyTimerRef = useRef(0);
  const linkPolicy = useSyncExternalStore(subscribe, () => currentLinkPolicy);
  const showNotice = (next: LinkNotice | null) => { noticeRef.current = next; setNotice(next); };
  useEffect(() => () => { window.clearTimeout(copyTimerRef.current); }, []);
  useEffect(() => {
    const active = noticeRef.current;
    if (!active) return;
    if (!active.href) { showNotice(null); return; }
    const latest = evaluatePageLink(active.href, linkPolicy, dataUrlsRef.current);
    if (active.kind === 'confirm') {
      if (latest.action === 'blocked' || !latest.href) {
        showNotice({kind: 'blocked', href: latest.href, reason: latest.reason, copyAllowed: latest.copyAllowed});
      } else {
        showNotice({...active, href: latest.href, copyAllowed: latest.copyAllowed,
          reason: latest.action === 'confirm' ? latest.reason : active.reason});
      }
    } else if (active.kind === 'copy') {
      if (!latest.href || !latest.copyAllowed) {
        showNotice({kind: 'blocked', href: latest.href, reason: latest.reason, copyAllowed: false});
      }
    } else if (latest.action !== 'blocked') {
      showNotice(null);
    } else {
      showNotice({kind: 'blocked', href: latest.href, reason: latest.reason, copyAllowed: latest.copyAllowed});
    }
  }, [linkPolicy]);
  const copyNoticeLink = (href: string) => {
    const latest = evaluatePageLink(href, currentLinkPolicy, dataUrlsRef.current);
    if (!latest.href || !latest.copyAllowed) {
      showNotice({kind: 'blocked', href: latest.href, reason: latest.reason, copyAllowed: false});
      return;
    }
    const target = latest.href;
    if (!navigator.clipboard?.writeText) {
      setCopyStatus('Copy failed.');
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopyStatus(''), 1500);
      return;
    }
    void navigator.clipboard.writeText(target).then(() => {
      setCopyStatus('Link copied.');
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopyStatus(''), 1500);
    }).catch(() => {
      setCopyStatus('Copy failed.');
      window.clearTimeout(copyTimerRef.current);
      copyTimerRef.current = window.setTimeout(() => setCopyStatus(''), 1500);
    });
  };
  useEffect(() => {
    const frame = ref.current!;
    let loads = 0, sent = false, copyTimer = 0;
    setStartup('loading'); setFailure(''); setCopyStatus('');
    const deadline = window.setTimeout(() => setStartup('late'), STARTUP_MS);
    // The first load is the platform document; any later one is the page leaving it.
    const loaded = () => {
      loads += 1;
      if (loads > 1) onClosed();
      else frame.contentWindow?.postMessage({type: 'page-ping'}, '*');
    };
    const message = (event: MessageEvent) => {
      if (event.source !== frame.contentWindow || event.origin !== 'null' || loads > 1) return;
      const data = event.data;
      if (data?.type === 'page-ready' && !sent) {
        sent = true;
        window.clearTimeout(deadline); setStartup('ready');
        const payload = init();
        dataUrlsRef.current = extractDataUrls(payload.data);
        frame.contentWindow!.postMessage(payload, '*');
      } else if (data?.type === 'page-height' && Number.isFinite(data.height)) {
        setHeight(Math.min(MAX_HEIGHT, Math.max(MIN_HEIGHT, Math.ceil(data.height))));
      } else if (data?.type === 'page-failed' && typeof data.message === 'string') {
        window.clearTimeout(deadline); setStartup('ready');
        setFailure(data.message.slice(0, 300));
      } else if (data?.type === 'page-open') {
        const activation = hasUserActivation();
        if (activation === false || document.activeElement !== frame) return;
        const decision = evaluatePageLink(data.href, currentLinkPolicy, dataUrlsRef.current);
        if (decision.action === 'open' && decision.href) {
          if (activation === true) {
            // HTML spec mandates window.open(..., 'noopener,noreferrer') returns null even on success.
            window.open(decision.href, '_blank', 'noopener,noreferrer');
            return;
          }
          if (!noticeRef.current) {
            showNotice({
              kind: 'confirm',
              href: decision.href,
              reason: 'This page asks to open this address in a new tab:',
              copyAllowed: decision.copyAllowed,
            });
          }
        } else if (decision.action === 'confirm' && decision.href) {
          if (!noticeRef.current) {
            showNotice({
              kind: 'confirm',
              href: decision.href,
              reason: decision.reason,
              copyAllowed: decision.copyAllowed,
            });
          }
        } else if (!noticeRef.current) {
          showNotice({kind: 'blocked', href: decision.href, reason: decision.reason, copyAllowed: decision.copyAllowed});
        }
      } else if (data?.type === 'page-copy') {
        const activation = hasUserActivation();
        if (activation === false || document.activeElement !== frame) return;
        const decision = evaluatePageLink(data.href, currentLinkPolicy, dataUrlsRef.current);
        if (decision.href && decision.copyAllowed) {
          const target = decision.href;
          if (activation === null) {
            if (!noticeRef.current) {
              showNotice({kind: 'copy', href: target, reason: 'Copy this link below:', copyAllowed: true});
            }
            return;
          }
          if (!navigator.clipboard?.writeText) {
            if (!noticeRef.current) {
              showNotice({kind: 'copy', href: target, reason: 'Clipboard access is unavailable. Copy this link manually:', copyAllowed: true});
            }
            return;
          }
          void navigator.clipboard.writeText(target).then(() => {
            frame.contentWindow?.postMessage({type: 'page-copy-result', href: target, ok: true}, '*');
            setCopyStatus('Link copied.');
            window.clearTimeout(copyTimer);
            copyTimer = window.setTimeout(() => setCopyStatus(''), 1500);
          }).catch(() => {
            frame.contentWindow?.postMessage({type: 'page-copy-result', href: target, ok: false}, '*');
            if (!noticeRef.current) {
              showNotice({kind: 'copy', href: target, reason: 'Could not copy automatically. Copy this link manually:', copyAllowed: true});
            }
          });
        } else if (!noticeRef.current) {
          showNotice({kind: 'blocked', href: decision.href, reason: decision.reason, copyAllowed: false});
        }
      } else if (data?.type === 'page-left') {
        // The page started a navigation: close it before it sends more.
        onClosed();
      }
    };
    frame.addEventListener('load', loaded);
    window.addEventListener('message', message);
    const themeObserver = src === FRAME ? new MutationObserver(() => {
      if (sent && loads === 1) frame.contentWindow?.postMessage({type: 'page-theme', ...themeTokens()}, '*');
    }) : null;
    themeObserver?.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme']});
    // A frame that loaded before this listener said ready to no one and waits;
    // it answers this ping with ready again. One that has not loaded drops it.
    frame.contentWindow?.postMessage({type: 'page-ping'}, '*');
    return () => { window.clearTimeout(deadline); window.clearTimeout(copyTimer); themeObserver?.disconnect(); frame.removeEventListener('load', loaded); window.removeEventListener('message', message); };
  }, [init, attempt, src]);
  return <>
    {startup === 'loading' && <p className="muted file-preview-note" role="status">Opening page…</p>}
    {startup === 'late' && <p className="muted file-preview-note" role="status">The page did not start. <button type="button" className="quiet small-button" onClick={() => setAttempt(value => value + 1)}>Try again to open {title}</button> Or open Source.</p>}
    <iframe key={attempt} ref={ref} className={className} src={src} title={title} sandbox="allow-scripts" referrerPolicy="no-referrer"
      allow="" style={sized ? {height} : undefined}/>
    {copyStatus && <p className="muted file-preview-note" role="status">{copyStatus}</p>}
    {notice && <div className="page-publish" role="group"
      aria-label={notice.kind === 'blocked' ? 'Blocked dashboard link' : notice.kind === 'copy' ? 'Copy a link from this page' : 'Open a link from this page'}>
      <p className="small">{notice.reason}</p>
      {notice.href && <code className="security-code app-link">{notice.href}</code>}
      <div className="app-actions">
        {notice.kind === 'confirm' && notice.href &&
          <a className="button-like secondary-link" href={notice.href} target="_blank" rel="noopener noreferrer"
            onClick={event => {
              const latest = evaluatePageLink(notice.href!, currentLinkPolicy, dataUrlsRef.current);
              if (latest.action === 'blocked' || !latest.href) {
                event.preventDefault();
                showNotice({kind: 'blocked', href: latest.href, reason: latest.reason, copyAllowed: latest.copyAllowed});
                return;
              }
              showNotice(null);
            }}>Open in new tab</a>}
        {notice.copyAllowed && notice.href &&
          <button type="button" className="secondary small-button" onClick={() => copyNoticeLink(notice.href!)}>Copy link</button>}
        <button type="button" className="quiet small-button" onClick={() => showNotice(null)}>Dismiss</button>
      </div>
    </div>}
    {failure && <p className="muted file-preview-note" role="status">The page stopped with an error: {failure} Ask the agent to fix it, or open Source.</p>}
  </>;
}

export function validPageText(text: string): boolean {
  try {
    const parsed = JSON.parse(text);
    return Boolean(parsed && typeof parsed === 'object' && !Array.isArray(parsed));
  } catch {
    return false;
  }
}

/* The member publishes the shown page at a public link after a confirmation
 * that names the reach. The server checks and compiles the source again and keeps a frozen copy. */
export function PublishPage({text, requested = false, open = false, onCancel, follow}: {text: string; requested?: boolean; open?: boolean; onCancel?: () => void; follow?: Follow}) {
  return <ShareConfirm noun="page" requested={requested} open={open} onCancel={onCancel} follow={follow} send={(reach, options) => {
    let parsed: Record<string, unknown>;
    try {
      const value = JSON.parse(text);
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Invalid');
      parsed = value as Record<string, unknown>;
    } catch {
      return Promise.resolve(new Response(JSON.stringify({error: 'This page is not valid JSON.'}),
        {status: 400, headers: {'Content-Type': 'application/json'}}));
    }
    return fetch('/pages/published/api/publish', {method: 'POST',
      credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
      body: JSON.stringify({...(options || {}), ...parsed, visibility: reach, ...(follow || {}), bot: conversationAgent(follow?.conversation)})});
  }}/>;
}

/* ADR 0280: a shown file that is not a page shares as a frozen copy of the bytes that the chat read. */
export function ShareFile({bytes, name, title, onCancel, follow, slides}: {bytes: () => Promise<Blob | null>; name: string; title: string; onCancel: () => void; follow?: Follow;
  slides?: () => Promise<Blob | null>}) {
  return <ShareConfirm noun="file" open onCancel={onCancel} follow={follow} send={async (reach, options) => {
    const body = await bytes();
    if (!body) throw new Error('The file could not be loaded.');
    const response = await fetch('/pages/published/api/publish-file', {method: 'POST', credentials: 'same-origin', body, headers: {
      'Content-Type': body.type || 'application/octet-stream', 'X-CSRFToken': pageCsrf(), 'X-File-Name': encodeURIComponent(name),
      'X-Title': encodeURIComponent(title), 'X-Visibility': reach,
      ...(follow ? {'X-Conversation': follow.conversation, 'X-Path': encodeURIComponent(follow.path)} : {}),
      ...(conversationAgent(follow?.conversation) ? {'X-Bot': conversationAgent(follow?.conversation)} : {}),
      ...(options && Object.keys(options).length ? {'X-Share-Options': JSON.stringify(options)} : {})}});
    // A deck's share also keeps the slides that the computer made from it. The deck is shared either way.
    if (response.ok && slides) {
      try {
        const {id} = await response.clone().json() as {id?: unknown};
        const pdf = await slides();
        if (typeof id === 'string' && pdf) await fetch(`/pages/published/api/${id}/slides`, {method: 'POST', credentials: 'same-origin',
          body: pdf, headers: {'Content-Type': 'application/octet-stream', 'X-CSRFToken': pageCsrf()}});
      } catch { /* the share shows the deck without slides */ }
    }
    return response;
  }}/>;
}

/** What the link shows after the agent makes a new version. A link for anyone waits for the member. */
const newVersions = (reach: 'company' | 'public') => reach === 'public' ? 'New versions wait in Shared until you publish them.' : 'The link shows each new version at once.';

/** The confirmation that names the reach, for a page or a file; only the member's Share publishes.
 * A page or file that is shared already shows that share, its link and its controls. */
function ShareConfirm({noun, requested = false, open = false, onCancel, follow, send}: {noun: 'page' | 'file'; requested?: boolean; open?: boolean; onCancel?: () => void; follow?: Follow; send: (reach: 'company' | 'public', options?: Record<string, unknown>) => Promise<Response>}) {
  // The agent's page.publish request opens the same confirmation; only the member publishes.
  const [step, setStep] = useState<'idle' | 'confirm' | 'busy'>(requested || open ? 'confirm' : 'idle');
  const [made, setMade] = useState<ExistingShare | null>(null);
  const existing = useExistingShare(follow);
  const [error, setError] = useState(''), [changing, setChanging] = useState(false);
  // A page is for company members unless the member chooses anyone with the link, where it is offered.
  const reachSnap = useSyncExternalStore(subscribe, () => reachSnapshot);
  const linksForAnyone = offeredReaches(['company', 'public'], reachSnap).includes('public');
  const [reach, setReach] = useState<'company' | 'public'>('company');
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const current = made || existing;
  // A form that the member opens takes the focus, and gives it back when it closes. An agent's request does not.
  // While the member works in the form, a control that goes away or is disabled does not lose the focus.
  const form = useRef<HTMLDivElement>(null), opener = useRef<Element | null>(null), started = useRef(false), held = useRef(false);
  useEffect(() => {
    if (step === 'busy' || changing) return;
    const start = !started.current;
    started.current = true;
    if (start ? !open || requested : !held.current || document.activeElement !== document.body) return;
    if (start) opener.current = document.activeElement;
    form.current?.querySelector<HTMLElement>('input:checked, button')?.focus();
  }, [step, changing, !!current]);
  const close = () => {
    if (onCancel) onCancel(); else setStep('idle');
    if (opener.current instanceof HTMLElement) opener.current.focus();
  };
  const closeOnEscape = (event: ReactKeyboardEvent) => {
    if (event.key !== 'Escape' || event.defaultPrevented || step === 'busy' || (step === 'idle' || current) && !onCancel) return;
    event.preventDefault(); event.stopPropagation(); close();
  };
  const group = {ref: form, className: 'page-publish', onKeyDown: closeOnEscape, onFocus: () => { held.current = true; },
    onBlur: (event: ReactFocusEvent) => { if (event.relatedTarget && !form.current?.contains(event.relatedTarget)) held.current = false; }};
  async function publish() {
    setStep('busy'); setError('');
    try {
      const response = await send(reach, options);
      // A refusal from a layer in front of the page service is not JSON; show a plain
      // message instead of a parse error.
      let result: Record<string, unknown> & {id?: unknown; link?: unknown; error?: unknown; visibility?: unknown} = {};
      try { result = JSON.parse(await response.text()); } catch { result = {}; }
      if (response.ok && typeof result.link === 'string') {
        const share: ExistingShare = {id: typeof result.id === 'string' ? result.id : '', link: result.link,
          reach: result.visibility === 'public' ? 'public' : result.visibility === 'company' ? 'company' : reach, follows: !!follow,
          extra: result};
        setMade(share); rememberFollowed(follow, share); setStep('confirm'); return;
      }
      setError(typeof result.error === 'string' && result.error ? result.error
        : response.status === 413 ? `This ${noun} is too large to share.` : `The ${noun} was not shared. Try again.`);
      setStep('confirm');
    } catch { setError(`The ${noun} was not shared. Check your connection and try again.`); setStep('confirm'); }
  }
  async function act(share: ExistingShare, action: 'company' | 'public' | 'stop') {
    setChanging(true); setError('');
    try {
      const response = await fetch(`/pages/published/api/${share.id}/${action}`, {method: 'POST', credentials: 'same-origin',
        headers: {'X-CSRFToken': pageCsrf()}});
      let result: {pages?: unknown; error?: unknown} = {};
      try { result = await response.json(); } catch { result = {}; }
      if (!response.ok) { setError(typeof result.error === 'string' && result.error ? result.error : 'The change could not be confirmed. Try again.'); return; }
      if (result.pages) keep(result.pages);
      const updated = Array.isArray(result.pages) ? (result.pages as Listed[]).find(page => page.id === share.id) : undefined;
      setMade(action === 'stop' ? null : {...share, reach: action, ...(updated ? {extra: updated as Record<string, unknown>} : {})});
      if (action === 'stop') setStep('confirm');
    } catch { setError('The change could not be confirmed. Check your connection and try again.'); }
    finally { setChanging(false); }
  }
  if (current && step !== 'busy') {
    const other = current.reach === 'public' ? 'company' : 'public';
    return <div {...group} role="group" aria-label={`This ${noun} is shared`}>
      <p className="small" role="status"><strong>Shared.</strong> {REACH_DETAIL[current.reach]}</p>
      <Slot name="share.item" props={{place: 'confirm', kind: noun, item: {...(current.extra || {}), ...current}, reach: current.reach, snapshot: reachSnap,
        busy: changing, onRefresh: (updated?: Record<string, unknown>) => {
          if (updated) setMade(prev => prev ? {...prev, extra: {...(prev.extra || {}), ...updated}} : prev);
          followedChanged();
        }}}/>
      <code className="security-code app-link">{current.link}</code>
      <div className="share-actions"><CopyLink link={current.link} className="secondary small-button"/>
        {current.reach === 'public' && <a href={current.link} target="_blank" rel="noreferrer">Open in new tab</a>}</div>
      <p className="muted small">{current.follows ? `${newVersions(current.reach)} In Shared, you can pause updates or replace the link.` : 'You can replace the link in Shared.'}</p>
      {current.id && <div className="share-actions">
        {(other === 'company' || linksForAnyone) && <button type="button" className="secondary small-button" disabled={changing}
          onClick={() => void act(current, other)}>Change to {REACH_NAME[other]}</button>}
        <ConfirmButton label="Stop sharing" question={`Stop sharing this ${noun}? Its link stops working.`} confirm="Stop sharing"
          className="secondary small-button" danger wait disabled={changing} onConfirm={() => act(current, 'stop')}/>
        {onCancel && <button type="button" className="quiet small-button" onClick={close}>Close</button>}</div>}
      {error && <p className="security-message error" role="alert">{error}</p>}
    </div>;
  }
  if (step === 'idle') return <div {...group}><button type="button" className="quiet small-button" onClick={() => setStep('confirm')}>Share…</button></div>;
  return <div {...group} role="group" aria-label={`Share this ${noun}`}>
    {requested && <p className="small"><strong>Your agent asks to share this page.</strong></p>}
    <p className="small">{noun === 'page' ? 'Whoever can open this page can read its data.' : 'Whoever can open this file can read it and download it.'}</p>
    <fieldset className="share-reach small"><legend className="visually-hidden">Who can open it</legend>
      <label><input type="radio" name="page-reach" checked={reach === 'company'} onChange={() => setReach('company')}/> {reachLine('company')}</label>
      {linksForAnyone && <label><input type="radio" name="page-reach" checked={reach === 'public'} onChange={() => setReach('public')}/> {reachLine('public')}</label>}
    </fieldset>
    <Slot name="share.options" props={{kind: noun, reach, snapshot: reachSnap, options, setOptions, disabled: step === 'busy'}}/>
    <p className="muted small">{reach === 'public' && 'People outside your company can open it. '}{follow ? newVersions(reach) : `The shared copy does not change when the ${noun} changes here.`}</p>
    {error && <p className="security-message error" role="alert">{error}</p>}
    <div className="share-actions"><button type="button" className="small-button" disabled={step === 'busy'} onClick={() => void publish()}>{`Share ${noun}`}</button>
      <button type="button" className="secondary small-button" disabled={step === 'busy'} onClick={close}>Cancel</button></div>
  </div>;
}

/** A kept page: run in its frame where allowed, or its source with the reason. */
/** Whether the company lets the chat run pages; the one company control for pages and HTML files. */
export const usePagesAllowed = () => useSyncExternalStore(subscribe, () => allowed);
/** Whether interactive page artifacts may be published by this member. */
export const usePagePublishing = () => useSyncExternalStore(subscribe, () => publishing);

/** An HTML file that runs, in a frame with the page frame's rules. */
export function RunningHtml({html, title, onClosed}: {html: string; title: string; onClosed: () => void}) {
  const init = useMemo(() => () => ({type: 'html-init', html}), [html]);
  return <PageFrame src={HTML_FRAME} init={init} className="file-preview-frame" sized={false} title={title} onClosed={onClosed}/>;
}

export function PagePreview({text, title, room = false, publishRequested = false, follow, hideShare = false, viewSlot, reading = false}: {text: string; title: string; room?: boolean; publishRequested?: boolean; follow?: Follow; hideShare?: boolean; viewSlot?: HTMLElement | null; reading?: boolean}) {
  const page = useMemo(() => parse(text), [text]);
  const init = useMemo(() => pageInit(page), [page]);
  const permitted = usePagesAllowed();
  const canPublish = usePagePublishing();
  const [source, setSource] = useState(false);
  const [closed, setClosed] = useState(false);
  if (!page) return <p className="muted file-preview-note">This page cannot be shown. Download it to open it.</p>;
  const reason = room ? 'Pages run only in your own chats. This is the page\'s source.'
    : closed ? 'This page tried to open another address, so it was closed. This is its source.'
    : !permitted ? 'Pages are off for your company. This is the page\'s source.' : '';
  const viewSwitch = !reason && !reading ? <div className="file-view-switch" role="group" aria-label="View">
    <button type="button" className="quiet small-button" aria-pressed={!source} onClick={() => setSource(false)}>Page</button>
    <button type="button" className="quiet small-button" aria-pressed={source} onClick={() => setSource(true)}>Source</button>
  </div> : null;
  const showSource = !reading && source;
  return <>
    {viewSwitch && (viewSlot ? createPortal(viewSwitch, viewSlot) : viewSwitch)}
    {reason && <p className="muted file-preview-note" role="status">{reason}</p>}
    {reason || showSource ? <CodeView text={page.source} language={languageOf('page.tsx')} title={title}/>
      : <PageFrame init={init} title={title} onClosed={() => setClosed(true)}/>}
    {!reason && canPublish && !hideShare && <PublishPage text={text} requested={publishRequested} follow={follow}/>}
  </>;
}

/** A running page does not reset by itself; its viewer reloads it. */
function PageUpdated({check, version, reload}: {check?: string; version?: string; reload: () => void}) {
  const newest = useShareVersion(check, version);
  if (newest.stopped) return <p className="file-preview-note" role="status">This page is no longer shared.</p>;
  if (newest.version === (version || '')) return null;
  return <p className="file-preview-note" role="status">This page was updated.{' '}
    <button type="button" className="secondary small-button" onClick={reload}>Reload</button></p>;
}

const titles = new Map<string, string>();
let titlesRead = 0;
export function pageTitle(id: string) { return titles.get(id) || 'Page'; }
/** A pane head shows a share's title once it is read, not "Page". */
function setPageTitle(id: string, title: string) {
  if (titles.get(id) === title) return;
  titles.set(id, title);
  titlesRead += 1;
  listeners.forEach(listener => listener());
}
export const usePageTitles = () => useSyncExternalStore(subscribe, () => titlesRead);
/** A pause, resume or stop in Shared changes which files a share follows; read them again. */
export function followedChanged() {
  if (followed === null) return;
  followedLoad = null;
  loadFollowed();
}

/** A members-only page published in the member's company, in a pane. Another
 * company's page, a stopped page, or a page whose owner left does not exist. */
// A shared deck may carry the PDF that the member's computer made from it.
// `runs`, whether the owner's company lets an HTML file with scripts run.
export type SharedFileData = {name: string; title: string; type: string; size: number; url: string; version?: string; check?: string;
  slides?: string; slides_size?: number; runs?: boolean};

/** Owner, 2026-11-10: how often a viewer of a share that follows its file asks for its version. */
export const CHECK_MS = 30_000;
/** The newest version of a share that follows its file, from its check address every
 * 30 seconds while the tab shows; `stopped` once the share is gone. No check address: no polling. */
export function useShareVersion(check?: string, initial = '') {
  const [state, setState] = useState<{version: string; stopped: boolean; size?: number}>({version: initial, stopped: false});
  useEffect(() => {
    setState({version: initial, stopped: false});
    if (!check) return;
    let current = initial;
    const checks = poll(async signal => {
      const response = await fetch(check, {credentials: 'same-origin', cache: 'no-store', headers: {Accept: 'application/json'}, signal});
      if (response.status === 404) { checks.stop(); setState({version: current, stopped: true}); return; }
      if (!response.ok) throw new Error(String(response.status));
      const value = await response.json();
      if (typeof value?.version === 'string' && value.version !== current) {
        current = value.version;
        setState({version: current, stopped: false, ...typeof value.size === 'number' && {size: value.size}});
      }
    }, {intervalMs: CHECK_MS, firstMs: CHECK_MS, wakeOnFocus: false});
    return () => checks.stop();
  }, [check, initial]);
  return state;
}
// bare: a Shared page card's preview, with no notices; reach: who the share is for, from the server.
export function PagePane({id, file, bare = false}: {id: string; file?: (value: SharedFileData) => ReactNode; bare?: boolean}) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const initialCached = pagePaneCache.get(id);
  const [shown, setShown] = useState<PageShown | 'loading' | 'missing' | 'error'>(() => initialCached ? initialCached.shown : 'loading');
  const [reach, setReach] = useState(() => initialCached ? initialCached.reach : 'company');
  const init = useMemo(() => pageInit(typeof shown === 'object' && 'page' in shown ? shown.page : null), [shown]);
  const [attempt, setAttempt] = useState(0);
  const [closed, setClosed] = useState(false);
  const [exportStatus, setExportStatus] = useState('');
  const exportReqRef = useRef(0);
  useEffect(() => {
    exportReqRef.current++;
    setExportStatus('');
    let live = true;
    const cached = attempt === 0 ? pagePaneCache.get(id) : undefined;
    if (cached) {
      pagePaneCache.delete(id);
      pagePaneCache.set(id, cached);
      setReach(cached.reach);
      setShown(cached.shown);
    } else {
      setShown('loading');
    }
    setClosed(false);
    const gen = pagePaneCacheGen;
    fetch(`/pages/company/${id}`, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(response => response.status === 404 ? null : response.ok ? response.json() : Promise.reject(response.status))
      .then(value => {
        if (!live || gen !== pagePaneCacheGen) return;
        const nextReach = value?.visibility === 'public' ? 'public' : 'company';
        setReach(nextReach);
        const page = value && value.page && validateKept(value.page);
        if (value === null) {
          pagePaneCache.delete(id);
          setShown('missing');
        }
        // ADR 0280: a shared file opens with the chat's renderers.
        else if (value.file && typeof value.title === 'string') {
          setPageTitle(id, value.title);
          const entry: PageShown = {title: value.title, file: {...value.file, title: value.title}};
          if (pagePaneCache.has(id)) pagePaneCache.delete(id);
          pagePaneCache.set(id, {reach: nextReach, shown: entry});
          while (pagePaneCache.size > MAX_PAGE_CACHE) {
            const oldest = pagePaneCache.keys().next().value;
            if (oldest === undefined) break;
            pagePaneCache.delete(oldest);
          }
          setShown(entry);
        } else if (page && typeof value.title === 'string') {
          setPageTitle(id, value.title);
          const entry: PageShown = {title: value.title, page, ...typeof value.check === 'string' && typeof value.version === 'string' && {version: value.version, check: value.check}};
          if (pagePaneCache.has(id)) pagePaneCache.delete(id);
          pagePaneCache.set(id, {reach: nextReach, shown: entry});
          while (pagePaneCache.size > MAX_PAGE_CACHE) {
            const oldest = pagePaneCache.keys().next().value;
            if (oldest === undefined) break;
            pagePaneCache.delete(oldest);
          }
          setShown(entry);
        } else if (!cached) setShown('error');
      })
      .catch(err => {
        if (!live || gen !== pagePaneCacheGen) return;
        if (err === 401 || err === 403) {
          pagePaneCache.delete(id);
          setShown('error');
        } else if (!cached) {
          setShown('error');
        }
      });
    return () => { live = false; exportReqRef.current++; };
  }, [id, attempt]);
  if (bare && typeof shown !== 'object') return null;
  const who = REACH_DETAIL[reach === 'public' ? 'public' : 'company'];
  if (shown === 'loading') return <div className="pane-body" role="status"><p className="muted">Loading…</p></div>;
  if (shown === 'missing') return <div className="pane-body" role="status"><p>This page is not available. It was stopped, or it is not shared in your company.</p></div>;
  if (shown === 'error') return <div className="pane-body" role="status"><p>The page could not be loaded.</p>
    <button type="button" className="secondary small-button" onClick={() => setAttempt(value => value + 1)}>Try again</button></div>;
  if ('file' in shown) return <div className="pane-body pane-page">
    {!bare && <p className="muted small">{who}</p>}
    {file?.(shown.file)}
  </div>;
  return <div ref={bodyRef} className="pane-body pane-page">
    {!bare && !closed && <div className="pane-tools">
      <span className="muted small num">{who}</span>
      <button type="button" className="secondary small-button" title="Export or print as PDF" onClick={async () => {
        const req = ++exportReqRef.current;
        setExportStatus('');
        const frame = bodyRef.current?.querySelector<HTMLIFrameElement>('iframe.page-frame[src="/pages/frame/"]');
        if (!frame) { setExportStatus('Finish loading the page before exporting a PDF.'); return; }
        try {
          // Shared PagePane has no shell document worth printing on failure; surface status instead.
          const result = await printPageFrame(frame, shown.title);
          if (exportReqRef.current !== req) return;
          if (result === 'too-large') setExportStatus('This page is too large to export as a complete PDF.');
          else if (result !== 'ok') setExportStatus('Finish loading the page before exporting a PDF.');
        } catch {
          if (exportReqRef.current === req) setExportStatus('Could not open the print dialog.');
        }
      }}>Export PDF</button>
    </div>}
    {exportStatus && <p className="muted file-preview-note" role="status">{exportStatus}</p>}
    {!bare && closed && <p className="muted small">{who}</p>}
    {!bare && <PageUpdated check={shown.check} version={shown.version} reload={() => setAttempt(value => value + 1)}/>}
    {closed ? <p className="muted file-preview-note" role="status">This page tried to open another address, so it was closed.</p>
      : <PageFrame init={init} title={shown.title} onClosed={() => setClosed(true)}/>}
  </div>;
}
