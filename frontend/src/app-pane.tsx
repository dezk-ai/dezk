/* ADR 0201: a published app (ADR 0138) in a pane beside the chat. The pane names the
 * app by its record id, never by its link; the member's own app list supplies the link,
 * so a pane grants nothing and a stopped, replaced, or foreign id shows no app.
 * A members-only app (the member's own or a colleague's) opens only here: the
 * signed-in page asks for a one-hour visit and renews the same code while the pane is open. */
import {ControlIcon} from './control-icons';
import {useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {pageCsrf} from './client';
import {ConfirmButton} from './confirm';
import {poll} from './polling';
import {themeTokens} from './theme-tokens';
import {REACH_NAME, offeredReaches, reachLine} from './reach';
import {Slot} from './slots';

type Live = {id: string; name: string; link: string; request?: string | null; visibility?: string; access?: string; bot?: string;
  owner_only?: boolean;
  shares?: {group: string | null; name?: string | null; access: string}[]};
type Stopped = {id: string; name: string; reason: string; request?: string | null};
type Shared = {id: string; name: string; owner: string; mine: boolean; access?: string; groups?: string[]};
type Group = {id: string; name: string; members: number};
// A paused app keeps its link and setup until its owner resumes or stops it.
type Paused = {id: string; name: string; port: number; bot: string; link: string; visibility?: string; access?: string; paused_at: string | null};
type Apps = {allowed: boolean; shareAllowed: boolean; snapshot: unknown; active: Live[]; paused: Paused[]; stopped: Stopped[]; company: Shared[]; groups: Group[]};
type Visit = {path: string; expires_at: number};

const API = '/account/apps/api/';
const VISIT_API = '/apps/visit';
// A visit is renewed this long before it ends, keeping its code, so the app is not reloaded.
const RENEW_BEFORE_S = 300;
const REFRESH_MS = 15000;
// Owner, 2026-11-12: an app asks its agent through a card that Dezk draws; the member's Send starts the turn.
export const APP_ASK_EVENT = 'platform:app-ask';
const ASK_LIMIT = 2000, ASK_EVERY_MS = 1000;
// The same sandbox the edge forces on every app response, without allow-same-origin.
export const APP_FRAME_SANDBOX = 'allow-scripts allow-forms allow-popups allow-popups-to-escape-sandbox allow-downloads';

let apps: Apps | null = null;
let failed = false;
let loading: Promise<boolean> | null = null;
let clearGen = 0;
let version = 0;
const listeners = new Set<() => void>();

function clearAppsStore() {
  clearGen++;
  version++;
  apps = null;
  failed = false;
  loading = null;
  listeners.forEach(listener => listener());
}
if (typeof window !== 'undefined') {
  window.addEventListener('platform-signed-out', clearAppsStore);
  window.addEventListener('pagehide', event => { if (!event.persisted) clearAppsStore(); });
}

function read(url: string) {
  return fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
    .then(response => response.ok ? response.json() : Promise.reject(response.status));
}

function load(): Promise<boolean> {
  if (!loading) {
    const clear = clearGen;
    const ver = version;
    const inflight = read(API)
      .then(value => {
        if (!value || !Array.isArray(value.active) || !Array.isArray(value.stopped)) throw new Error('shape');
        if (clear !== clearGen) return false;
        if (ver !== version) return true;
        apps = {allowed: value.allowed === true, shareAllowed: value.share_allowed === true, snapshot: value, active: value.active, paused: Array.isArray(value.paused) ? value.paused : [], stopped: value.stopped,
          company: Array.isArray(value.company) ? value.company : [], groups: Array.isArray(value.groups) ? value.groups : []};
        failed = false;
        return true;
      })
      .catch(() => {
        if (clear !== clearGen) return false;
        if (ver !== version) return true;
        failed = true;
        return false;
      })
      .finally(() => { if (loading === inflight) loading = null; listeners.forEach(listener => listener()); });
    loading = inflight;
  }
  return loading;
}

/** Shared raw `/account/apps/api/` snapshot and single-flight loader, deduplicating card & gallery reads. */
export function useAppsSnapshot(active = true) {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!active) return;
    const listener = () => setTick(value => value + 1);
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, [active]);
  return {
    snapshot: apps?.snapshot ?? null,
    failed,
    refresh: load,
    currentSnapshot: () => apps?.snapshot ?? null,
    isLoading: () => loading !== null,
  };
}

/** The member's apps while `enabled`, refreshed while the page is visible. */
export function useApps(enabled: boolean) {
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    const listener = () => setTick(value => value + 1);
    listeners.add(listener);
    // A list already read or being read waits one interval; the shared read serves every pane.
    const poller = poll(load, {intervalMs: REFRESH_MS, firstMs: apps || loading ? REFRESH_MS : undefined, wakeOnFocus: false});
    return () => { listeners.delete(listener); poller.stop(); };
  }, [enabled]);
  return {apps, failed, reload: () => load().then(() => undefined)};
}

/** Another reader's fresh copy of the same list, such as the status pills' read, so a list
 * that only shows apps (the rail) adds no read of its own. A reply without a list changes nothing. */
export function shareApps(value: unknown) {
  if (!value || typeof value !== 'object') return;
  const record = value as Record<string, unknown>;
  if (!Array.isArray(record.active)) return;
  version++;
  loading = null;
  apps = {allowed: record.allowed === true, shareAllowed: record.share_allowed === true, snapshot: value, active: record.active as Live[], paused: Array.isArray(record.paused) ? record.paused as Paused[] : [], stopped: Array.isArray(record.stopped) ? record.stopped as Stopped[] : [],
    company: Array.isArray(record.company) ? record.company as Shared[] : [], groups: Array.isArray(record.groups) ? record.groups as Group[] : []};
  failed = false;
  listeners.forEach(listener => listener());
}

/** Stop one of the member's own apps. The answer's list replaces the shared list at once,
 * so every pane, menu, and count shows the app as stopped without a reload. */
export async function stopApp(id: string): Promise<{notice: string; error: string; snapshot?: unknown}> {
  return appAction(id, 'stop');
}

/** Stop, pause or resume one of the member's own apps; the answer's list replaces the shared list. */
export async function appAction(id: string, action: 'stop' | 'pause' | 'resume'): Promise<{notice: string; error: string; snapshot?: unknown}> {
  try {
    const response = await fetch(API + action + '/', {method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()}, body: JSON.stringify({id})});
    const result = await response.json();
    shareApps(result.snapshot);
    return {notice: typeof result.notice === 'string' ? result.notice : '', error: typeof result.error === 'string' ? result.error : '',
      snapshot: result.snapshot};
  } catch {
    return {notice: '', error: `The app could not be ${action === 'stop' ? 'stopped' : action === 'pause' ? 'paused' : 'resumed'}. Try again.`};
  }
}

/** Pause app for the owner: it stops serving and keeps its link and setup. An app that other people
 * can open asks first, because their open visits end; Resume brings it back at the same link. */
export function PauseAppButton({app, className = 'pane-icon-button'}: {app: {id: string; name: string; visibility?: string}; className?: string}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async () => { setBusy(true); setError(''); try { setError((await appAction(app.id, 'pause')).error); } finally { setBusy(false); } };
  const failed = error && <span className="small error" role="alert">{error}</span>;
  if (app.visibility === 'private') return <>
    <button type="button" className={className} disabled={busy} onClick={() => void run()} aria-label="Pause" title="Pause"><ControlIcon name="pause"/></button>{failed}</>;
  return <><ConfirmButton label={<ControlIcon name="pause"/>} ariaLabel="Pause" title="Pause" className={className} question={`Pause ${app.name}? People who have it open lose it until you resume it.`}
    confirm="Pause" cancel="Keep running" groupLabel={`Pause ${app.name}`} wait disabled={busy} onConfirm={run}/>{failed}</>;
}

/** Resume a paused app at the same link; its program starts at the next request. */
export function ResumeAppButton({app, className = 'pane-icon-button', onDone}: {app: {id: string}; className?: string;
  onDone?: (result: Awaited<ReturnType<typeof appAction>>) => void}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async () => {
    setBusy(true); setError('');
    try { const result = await appAction(app.id, 'resume'); setError(result.error); onDone?.(result); } finally { setBusy(false); }
  };
  return <><button type="button" className={className} disabled={busy} onClick={() => void run()} aria-label="Resume" title="Resume"><ControlIcon name="play"/></button>
    {error && <span className="small error" role="alert">{error}</span>}</>;
}

/** Stop app for the owner. An app that other people can open asks first, because their open
 * visits end; a private app stops at once. */
export function StopAppButton({app, className = 'pane-icon-button', onDone}: {app: {id: string; name: string; visibility?: string};
  className?: string; onDone?: (result: Awaited<ReturnType<typeof stopApp>>) => void}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const run = async () => {
    setBusy(true); setError('');
    try {
      const result = await stopApp(app.id);
      setError(result.error);
      onDone?.(result);
    } finally { setBusy(false); }
  };
  const failed = error && <span className="small error" role="alert">{error}</span>;
  if (app.visibility === 'private') return <>
    <button type="button" className={className} disabled={busy} onClick={() => void run()} aria-label="Stop app" title="Stop app"><ControlIcon name="stop"/></button>{failed}</>;
  return <><ConfirmButton label={<ControlIcon name="stop"/>} ariaLabel="Stop app" title="Stop app" className={className} question={`Stop ${app.name}? People who have it open lose it.`}
    confirm="Stop app" cancel="Keep running" groupLabel={`Stop ${app.name}`} danger wait disabled={busy} onConfirm={run}/>{failed}</>;
}

/** The member's running apps as last read by any reader, with no read of its own. */
export function useRunningApps(): Live[] {
  const [, setTick] = useState(0);
  useEffect(() => {
    const listener = () => setTick(value => value + 1);
    listeners.add(listener);
    return () => { listeners.delete(listener); };
  }, []);
  return apps?.active ?? [];
}

/** The members-only apps that colleagues share with this member, from the same list; no read of its own. */
export function useSharedApps(): Shared[] {
  useRunningApps();
  return (apps?.company ?? []).filter(item => !item.mine);
}

export function appTitle(id: string) {
  return apps?.active.find(item => item.id === id)?.name || apps?.company.find(item => item.id === id)?.name
    || apps?.paused.find(item => item.id === id)?.name || apps?.stopped.find(item => item.id === id)?.name || 'App';
}

/** The visit path of a members-only app while `enabled`, renewed before it ends. */
function useVisit(app: string, enabled: boolean) {
  const [visit, setVisit] = useState<Visit | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!enabled) return;
    let live = true, timer = 0;
    const ask = async (renew?: string) => {
      try {
        const response = await fetch(VISIT_API, {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
          body: JSON.stringify(renew ? {id: app, renew} : {id: app})});
        const value = await response.json();
        if (!response.ok || typeof value?.path !== 'string' || typeof value?.expires_at !== 'number') throw new Error();
        if (!live) return;
        setError(false);
        if (!renew) setVisit(value);
        const code = value.path.split('/~')[1]?.replace(/\/$/, '');
        timer = window.setTimeout(() => void ask(code), Math.max(10, value.expires_at - Date.now() / 1000 - RENEW_BEFORE_S) * 1000);
      } catch { if (live) setError(true); }
    };
    void ask();
    return () => { live = false; window.clearTimeout(timer); };
  }, [app, enabled, attempt]);
  return {visit, error, retry: () => { setVisit(null); setError(false); setAttempt(value => value + 1); }};
}

/** The edge holds a request while the app's computer wakes (ADR 0138), so a frame can
 * stay empty for up to 30 seconds. The load event ends the wait; the pane sends no probe. */
function AppFrame({src, title, onAsk}: {src: string; title: string; onAsk?: (text: string) => void}) {
  const [loaded, setLoaded] = useState(false);
  const ref = useRef<HTMLIFrameElement>(null);
  // Only this frame's own window may ask, with plain text, at most once a second. The app
  // never sees or presses the card, so text from mail or a web page in the app cannot start a turn.
  useEffect(() => {
    if (!onAsk) return;
    let last = 0;
    const heard = (event: MessageEvent) => {
      if (event.source !== ref.current?.contentWindow || event.data?.type !== 'dezk-ask' || typeof event.data.text !== 'string') return;
      const text = event.data.text.trim();
      if (!text || text.length > ASK_LIMIT || Date.now() - last < ASK_EVERY_MS) return;
      last = Date.now();
      onAsk(text);
    };
    window.addEventListener('message', heard);
    return () => window.removeEventListener('message', heard);
  }, [onAsk]);
  // Owner, 2026-11-11: the app may use Dezk's colours. The pane posts them when the app loads and
  // again when the member changes the theme. They are colours and a font name, nothing private.
  const sendTheme = () => ref.current?.contentWindow?.postMessage({type: 'dezk-theme', ...themeTokens()}, '*');
  useEffect(() => {
    const observer = new MutationObserver(sendTheme);
    observer.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'style', 'class']});
    return () => observer.disconnect();
  }, []);
  return <div className="pane-app-view">
    {!loaded && <p className="muted small pane-app-waiting" role="status">Waiting for the app. If its computer is asleep, this can take up to 30 seconds.</p>}
    <iframe ref={ref} className="pane-app-frame" title={title} src={src} sandbox={APP_FRAME_SANDBOX} referrerPolicy="no-referrer" allow=""
      onLoad={() => { setLoaded(true); sendTheme(); }}/>
  </div>;
}

/* The owner (2026-11-07): the app's reach and Reload ride in the pane's own header row, so the app
 * keeps the height a second bar took. The reach is a short label; its title gives the whole sentence. */
function PaneTools({slot, name, reach, detail, children}: {slot: string; name: string; reach: ReactNode; detail: string; children: ReactNode}) {
  const [target, setTarget] = useState<Element | null>(null);
  useLayoutEffect(() => setTarget(document.getElementById(slot)), [slot]);
  const tools = <span className="pane-app-bar" role="toolbar" aria-label={`${name} controls`}>
    {typeof reach === 'string' ? <span className="pane-app-reach muted small" title={detail}>{reach}<span className="visually-hidden">. {detail}</span></span> : reach}
    {children}</span>;
  return target ? createPortal(tools, target) : tools;
}

/** Copies a share link; the label says whether the copy worked. */
export function CopyLink({link, className}: {link: string; className?: string}) {
  const [label, setLabel] = useState('Copy link');
  async function copy() {
    try { await navigator.clipboard.writeText(link); setLabel('Copied'); }
    catch { setLabel('Copy failed'); }
    setTimeout(() => setLabel('Copy link'), 1800);
  }
  return <button type="button" className={className} onClick={() => void copy()}>{label}</button>;
}

/* The owner (2026-11-07): the member shares an own app from its pane, not only from Computers.
 * The same reach change as Computers; the server refuses a public link that the company does not allow.
 * A share is to view or to edit; the edge lets a viewer only read. A new share is to view.
 * Owner, 2026-11-07: Share opens a dialog. A members-only app goes to the whole company,
 * to several of the owner's groups, or both, each to view or to edit; a colleague in more than one
 * gets the highest access. Each group shows its member count, so a group is not read as the company. */
const CAN = (access?: string) => access === 'view' ? 'can view' : 'can edit';
type Share = {group: string | null; name?: string | null; access: string};
const MEMBERS = (count: number) => `${count} member${count === 1 ? '' : 's'}`;
/** Who a members-only app reaches, in plain words. */
export function audience(shares: Share[] | undefined, access?: string) {
  if (!shares?.length) return `Members of your company ${CAN(access)} this app`;
  return shares.map(share => `${share.group ? `Members of ${share.name || 'a group'}` : 'Members of your company'} ${CAN(share.access)}`)
    .join('; ');
}
/** The Share button's title: who can open the app now. The owner (2026-11-08): the button itself
 * reads only Share, because a group name and an access beside Copy link and Reload were confusing. */
function reachTitle(visibility: string, access: string | undefined, shares: Share[] | undefined) {
  if (visibility === 'private') return 'Only you can open this app.';
  if (visibility === 'public') return `Anyone with the link ${CAN(access)} this app.`;
  return `${audience(shares, access)}.`;
}

function ShareDialog({app, groups, snapshot, onChanged, shown}: {app: Live; groups: Group[]; snapshot: unknown;
    onChanged: () => Promise<void>; shown?: string}) {
  const dialog = useRef<HTMLDialogElement>(null);
  // The pane passes the visibility it shows; an older list entry has none.
  const visibility = shown || app.visibility || 'company';
  const current = (app.shares ?? []).length ? app.shares! : visibility === 'company' ? [{group: null, access: app.access || 'edit'}] : [];
  // A group the owner has since left still shows while it is shared.
  const known = [...groups, ...current.filter(share => share.group && !groups.some(group => group.id === share.group))
    .map(share => ({id: share.group!, name: share.name || 'A group', members: -1}))];
  const [reach, setReach] = useState(visibility);
  const [access, setAccess] = useState(app.access === 'edit' ? 'edit' : 'view');
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  function open() {
    setReach(visibility); setAccess(app.access === 'edit' && visibility === 'public' ? 'edit' : 'view'); setError('');
    setOptions({});
    setChosen(Object.fromEntries(current.map(share => [share.group ?? '', share.access])));
    dialog.current?.showModal();
  }
  const toggle = (key: string, on: boolean) => setChosen(value => {
    const next = {...value};
    if (on) next[key] = next[key] || 'view'; else delete next[key];
    return next;
  });
  async function save() {
    setBusy(true); setError('');
    const body = reach === 'company' ? {...options, id: app.id, visibility: 'company',
      shares: Object.entries(chosen).map(([group, value]) => ({group: group || null, access: value}))}
      : reach === 'public' ? {...options, id: app.id, visibility: 'public', access} : {id: app.id, visibility: 'private'};
    try {
      const response = await fetch(API + 'visibility/', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()}, body: JSON.stringify(body)});
      const result = await response.json();
      if (!response.ok || result.error) { setError(result.error || 'The change could not be confirmed.'); return; }
      await onChanged();
      dialog.current?.close();
    } catch { setError('The change could not be confirmed. Try again.'); }
    finally { setBusy(false); }
  }
  const row = (key: string, label: string, note: string) => <li key={key} className="share-row">
    <label className="share-row-name"><input type="checkbox" checked={key in chosen} onChange={event => toggle(key, event.target.checked)}/>
      <span><span>{label}</span>{note && <span className="muted small"> · {note}</span>}</span></label>
    <select aria-label={`${label}: access`} value={chosen[key] || 'view'} disabled={!(key in chosen)}
      onChange={event => setChosen(value => ({...value, [key]: event.target.value}))}>
      <option value="view">Can view</option><option value="edit">Can edit</option></select></li>;
  return <>
    <button type="button" className="pane-icon-button pane-app-share" aria-haspopup="dialog" aria-label="Share" title={'Share. ' + reachTitle(visibility, app.access, app.shares)}
      onClick={open}><ControlIcon name="share"/></button>
    <dialog ref={dialog} className="share-dialog" aria-labelledby={`share-title-${app.id}`}>
      <form method="dialog" onSubmit={event => { event.preventDefault(); void save(); }}>
        <h2 id={`share-title-${app.id}`}>Share {app.name}</h2>
        <fieldset className="share-reach"><legend className="visually-hidden">Who can open it</legend>
          <label><input type="radio" name="reach" checked={reach === 'private'} onChange={() => setReach('private')}/> {REACH_NAME.private}</label>
          <label><input type="radio" name="reach" checked={reach === 'company'} onChange={() => setReach('company')}/> {reachLine('company')}</label>
          {(offeredReaches(['public'], snapshot).includes('public') || visibility === 'public') && <label><input type="radio" name="reach" checked={reach === 'public'}
            onChange={() => setReach('public')}/> {reachLine('public')}</label>}
        </fieldset>
        {reach === 'company' && <>
          <ul className="share-rows" aria-label="Who in your company">
            {row('', 'Everyone in your company', '')}
            {known.map(group => row(group.id, group.name, group.members < 0 ? 'you are not in it now' : MEMBERS(group.members)))}
          </ul>
          {!groups.length && <p className="muted small">You are not in any group. Administrators make groups in People.</p>}
          <p className="muted small">Someone in more than one choice gets the highest access. The app learns who opens it.
            Opening it starts your computer when it is off.</p></>}
        {reach === 'public' && <label className="share-public">Anyone with the link
          <select value={access} onChange={event => setAccess(event.target.value)}>
            <option value="view">Can view</option><option value="edit">Can edit</option></select></label>}
        <Slot name="share.options" props={{kind: 'app', reach, snapshot, item: app, options, setOptions, disabled: busy}}/>
        {error && <p className="error" role="alert">{error}</p>}
        <div className="share-actions">
          {visibility !== 'private' && <CopyLink link={app.link} className="secondary share-copy"/>}
          <button type="button" className="secondary" onClick={() => dialog.current?.close()}>Cancel</button>
          <button type="submit" disabled={busy || reach === 'company' && !Object.keys(chosen).length}>Save</button>
        </div>
      </form>
    </dialog></>;
}

/** What an own app asks its agent. Send starts the turn in that agent's chat, Edit puts the
 * text in its message box, Cancel removes the card. A new ask replaces the card. */
function AskCard({name, text, bot, onClose}: {name: string; text: string; bot: string; onClose: () => void}) {
  const hand = (send: boolean) => { window.dispatchEvent(new CustomEvent(APP_ASK_EVENT, {detail: {bot, text, send}})); onClose(); };
  return <div className="app-ask" role="group" aria-label={`${name} asks your agent`}>
    <p className="small"><strong>{name}</strong> asks your agent:</p>
    <p className="app-ask-text">{text}</p>
    <div className="app-actions">
      <button type="button" className="small-button" onClick={() => hand(true)}>Send</button>
      <button type="button" className="secondary small-button" onClick={() => hand(false)}>Edit</button>
      <button type="button" className="quiet small-button" onClick={onClose}>Cancel</button>
    </div>
  </div>;
}

/** The app in a sandboxed frame, with Reload and Open in a new tab. A replaced link
 * moves the pane to its successor; a stopped or unknown app says so. */
export function AppPane({app, onReplace, tools = ''}: {app: string; onReplace: (next: string) => void; tools?: string}) {
  const {apps: list, failed: error, reload} = useApps(true);
  const [frame, setFrame] = useState(0);
  const [ask, setAsk] = useState<string | null>(null);
  const own = list?.active.find(item => item.id === app);
  // Only the member's own app asks, and only its own agent; a colleague's app shows no card.
  const onAsk = own?.bot ? setAsk : undefined;
  const askCard = own?.bot && ask ? <AskCard name={own.name} text={ask} bot={own.bot} onClose={() => setAsk(null)}/> : null;
  const shared = list?.company.find(item => item.id === app);
  const live = own || (shared ? {id: shared.id, name: shared.name, link: '', visibility: 'company'} : undefined);
  const membersOnly = live?.visibility === 'company' || live?.visibility === 'private';
  // The owner (2026-11-12): the owner of a public app opens it with a visit too, so the app lets them edit.
  const ownerVisit = !!own && own.visibility === 'public';
  const visit = useVisit(app, !!live && (membersOnly || ownerVisit));
  const stopped = list?.stopped.find(item => item.id === app);
  const paused = list?.paused.find(item => item.id === app);
  const successor = stopped?.request ? list?.active.find(item => item.request === stopped.request) : undefined;
  useEffect(() => { if (successor) onReplace(successor.id); }, [successor?.id]);
  // The shared list can be up to one refresh old: read it again before a pane says that a
  // just published app does not exist.
  const [checked, setChecked] = useState('');
  const unknown = !!list && !live && !stopped && !paused;
  useEffect(() => { if (unknown && checked !== app) void reload().finally(() => setChecked(app)); }, [unknown, app, checked]);
  if (!list || unknown && checked !== app) return <div className="pane-body pane-app-state" role="status">
    {error ? <><p>Your apps could not be loaded.</p><button type="button" className="secondary small-button" onClick={() => void reload()}>Try again</button></>
      : <p className="muted">Loading…</p>}
  </div>;
  // A paused app says so and resumes from here at the same link.
  if (!live && paused) return <div className="pane-body pane-app-state" role="status">
    <p><strong>{paused.name}</strong> is paused. Its link opens nothing until you resume it.</p>
    <div className="app-actions"><ResumeAppButton app={paused}/><StopAppButton app={paused}/></div>
  </div>;
  if (!live) return <div className="pane-body pane-app-state" role="status">
    {stopped ? <p><strong>{stopped.name}</strong> is not running: {stopped.reason}.</p>
      : <p>This app is not available. It was removed, or it is not one of your apps or your company's.</p>}
    <p className="muted small">{list.allowed ? 'Ask an agent to share the app again. You approve it in the conversation or in Computers.'
      : 'Your company or group does not allow inbound apps.'}</p>
  </div>;
  const reloadButton = <button type="button" className="pane-icon-button" aria-label="Reload" title="Reload" onClick={() => setFrame(value => value + 1)}><ControlIcon name="reload"/></button>;
  if (membersOnly) return <div className="pane-body pane-app">
    <PaneTools slot={tools} name={live.name}
      reach={own && list.shareAllowed && !own.owner_only ? <ShareDialog app={own} groups={list.groups} snapshot={list.snapshot} onChanged={reload}/>
        : live.visibility === 'private' ? REACH_NAME.private : shared && !shared.mine ? `Shared by ${shared.owner}` : REACH_NAME.company}
      detail={own?.owner_only ? 'Only you can open this app. It cannot be shared.'
        : live.visibility === 'private' ? 'Only you can open this app.'
        : shared && !shared.mine ? `Shared by ${shared.owner}${shared.groups?.length ? ` with ${shared.groups.join(', ')}` : ''}. You ${CAN(shared.access)} this app; it learns who opens it.`
        : `${audience(own?.shares, own?.access)}; it learns who opens it.`}>
      {reloadButton}{own && <><PauseAppButton app={own}/><StopAppButton app={own}/></>}</PaneTools>
    {visit.error ? <div className="pane-app-state" role="status"><p>The app could not be opened.</p>
      <button type="button" className="secondary small-button" onClick={visit.retry}>Try again</button></div>
      : visit.visit ? <>{askCard}<AppFrame key={visit.visit.path + ':' + frame} title={live.name} src={visit.visit.path} onAsk={onAsk}/></>
      : <p className="muted" role="status">Opening…</p>}
  </div>;
  return <div className="pane-body pane-app">
    <PaneTools slot={tools} name={live.name} detail="Anyone with the link can reach this app."
      reach={own ? <ShareDialog app={own} groups={list.groups} snapshot={list.snapshot} onChanged={reload} shown="public"/>
        : 'Anyone with the link'}>
      {reloadButton}<a className="quiet small-button" href={live.link} target="_blank" rel="noreferrer">Open in new tab</a>
      {own && <><PauseAppButton app={own}/><StopAppButton app={own}/></>}</PaneTools>
    {ownerVisit && !visit.visit && !visit.error ? <p className="muted" role="status">Opening…</p>
      : <>{askCard}<AppFrame key={(ownerVisit && visit.visit ? visit.visit.path : live.link) + ':' + frame} title={live.name}
          src={ownerVisit && visit.visit ? visit.visit.path : live.link} onAsk={onAsk}/></>}
  </div>;
}
