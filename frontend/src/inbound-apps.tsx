/* Published apps (ADR 0138) and shared pages and files on the Shared page. The server answers only
 * the signed-in member's own requests and shares, and the colleagues' members-only shares. */
import {memo, useEffect, useId, useRef, useState} from 'react';
import {pageCsrf} from './client';
import {CopyLink, ResumeAppButton, shareApps, StopAppButton, useAppsSnapshot} from './app-pane';
import {openBeside} from './pane-state';
import type {PaneSpec} from './pane-spec';
import {followedChanged, PagePane} from './page-preview';
import {SharedFile} from './file-preview';
import {useOnScreen} from './clock-store';
import {useAccents} from './bot-accents';
import {REACH_NAME, offeredReaches, reachLine} from './reach';
import {Slot} from './slots';
import {StarButton} from './library-store';

type Pending = {id: string; name: string; port: number; command: string; cwd: string; bot: string; created_at: string};
type Live = {id: string; name: string; port: number; command: string; cwd: string; bot: string; link: string; created_at: string; request?: string | null; visibility?: string;
  owner_only?: boolean;
  shares?: {group: string | null; name?: string | null; access: string}[]};
type Stopped = {id: string; name: string; port: number; bot: string; reason: string; stopped_at: string | null; request?: string | null};
type Paused = {id: string; name: string; port: number; bot: string; link: string; visibility?: string; paused_at: string | null; request?: string | null};
type Bots = {bots: {id: string; name: string}[]; current: string | null};
type Shared = {id: string; name?: string; title?: string; owner: string; mine: boolean; groups?: string[]};
type Snapshot = {allowed: boolean; share_allowed?: boolean; pending: Pending[]; active: Live[]; paused?: Paused[]; stopped: Stopped[]; company?: Shared[]};

const API = '/account/apps/api/';
// Who can open an app; a new app is for company members, inside Dezk, unless the member chooses public.
// A colleague's visit starts the owner's computer, also while the owner is signed out.
const REACH = {company: `${reachLine('company')}. The app learns who opens it. Opening it starts your computer when it is off.`,
  public: `${reachLine('public')}.`, private: `${reachLine('private')}.`};

function Visibility({value, onChange, snapshot, name}: {value: string; onChange: (value: string) => void; snapshot: unknown; name: string}) {
  return <fieldset className="app-visibility"><legend className="small">Who can open it</legend>
    {(offeredReaches(['company', 'public'], snapshot) as ('company' | 'public')[]).map(item =>
      <label key={item} className="small"><input type="radio" name={name} value={item} checked={value === item}
        onChange={() => onChange(item)}/> {REACH[item]}</label>)}
  </fieldset>;
}

function age(iso: string) {
  const minutes = Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 60000));
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  return hours < 24 ? `${hours} h ago` : `${Math.round(hours / 24)} d ago`;
}

function useBots(): Bots {
  const [bots, setBots] = useState<Bots>(() => (window as Window & {__platformBots?: Bots}).__platformBots || {bots: [], current: null});
  useEffect(() => {
    const update = (event: Event) => setBots((event as CustomEvent<Bots>).detail);
    window.addEventListener('platform-bots', update);
    return () => window.removeEventListener('platform-bots', update);
  }, []);
  return bots;
}

/* The Shared page (owner, 2026-11-10): one gallery of the member's shared apps, pages and files,
 * and the colleagues' members-only shares (ADR 0138, ADR 0280). A card previews its
 * page or file, opens it beside the chat, and keeps its link actions in one Manage menu. */
type PublishedPage = {id: string; title: string; kind?: string; state: string; link: string; created_at: string; stopped_reason: string;
  visibility?: string; path?: string; follows?: boolean; updated_at?: string; waiting_at?: string; bot?: string};
type Kind = 'app' | 'page' | 'file';
type Reach = 'public' | 'company' | 'private';
type Item = {key: string; kind: Kind; id: string; title: string; at: string; reach: Reach; mine: boolean; owner?: string;
  app?: Live; page?: PublishedPage; stopped?: string; paused?: boolean; bot?: string};
const PAGES_API = '/pages/published/api/';
const KIND: Record<Kind, string> = {app: 'App', page: 'Page', file: 'File'};
const WHO: Record<Reach, string> = REACH_NAME;
const ICON: Record<Reach | Kind, string> = {
  public: 'M10 2.5a7.5 7.5 0 1 0 0 15a7.5 7.5 0 1 0 0-15z M2.5 10h15 M10 2.5c-2.5 2.2-2.5 12.8 0 15 M10 2.5c2.5 2.2 2.5 12.8 0 15',
  company: 'M7 9a2.5 2.5 0 1 0 0-5a2.5 2.5 0 1 0 0 5z M2.5 16c0-2.8 2-4.5 4.5-4.5s4.5 1.7 4.5 4.5 M13.5 9a2 2 0 1 0 0-4 M13 11.5c2.5 0 4.5 1.5 4.5 4.5',
  private: 'M5 9h10v8h-10z M7 9v-2.5a3 3 0 0 1 6 0v2.5',
  app: 'M3 4h14v12h-14z M3 7h14 M5 5.5h.01 M7 5.5h.01',
  page: 'M5 2.5h7l3 3v12h-10z M12 2.5v3h3 M7.5 10h5 M7.5 13h5',
  file: 'M5 2.5h7l3 3v12h-10z M12 2.5v3h3'};
function Glyph({name, label}: {name: Reach | Kind; label?: string}) {
  return <svg className="shared-glyph" data-glyph={name} viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.4"
    strokeLinecap="round" strokeLinejoin="round" role={label ? 'img' : undefined} aria-label={label} aria-hidden={label ? undefined : true}>
    {label && <title>{label}</title>}<path d={ICON[name]}/></svg>;
}

/* A page or file draws its own small copy once its card is on screen; an app is not previewed,
 * because a preview would start the computer it runs on. */
function Preview({item}: {item: Item}) {
  const [ref, shown] = useOnScreen<HTMLDivElement>();
  const [seen, setSeen] = useState(false);
  useEffect(() => { if (shown) setSeen(true); }, [shown]);
  const drawn = seen && item.kind !== 'app' && !item.stopped;
  return <div ref={ref} className={'shared-thumb shared-thumb-' + item.kind} aria-hidden="true" inert>
    {drawn ? <div className="shared-preview"><PagePane id={item.id} bare file={file => <SharedFile file={file}/>}/></div>
      : <div className="shared-tile"><Glyph name={item.kind}/><span>{KIND[item.kind]}</span></div>}
  </div>;
}

function Manage({item, busy, choices, snapshot, onRefresh, act}: {item: Item; busy: boolean; choices: Reach[]; snapshot?: unknown;
    onRefresh: () => void; act: (item: Item, action: string, value?: string) => void}) {
  const menu = useRef<HTMLDetailsElement>(null);
  const name = useId();
  // The menu closes on a click outside it, like any other menu.
  useEffect(() => {
    const away = (event: MouseEvent) => { if (menu.current?.open && !menu.current.contains(event.target as Node)) menu.current.open = false; };
    document.addEventListener('click', away);
    return () => document.removeEventListener('click', away);
  }, []);
  const {app, page} = item;
  const link = app ? (item.reach !== 'private' ? app.link : '') : page?.link || '';
  // A paused app resumes at the same link, or stops for good.
  if (item.paused) return <details className="shared-menu" ref={menu}>
    <summary aria-label={`Manage ${item.title}`} title="Manage">⋯</summary>
    <div className="shared-menu-body">
      <p className="muted small">Paused. Its link opens nothing, and its setup is kept until you resume or stop it.</p>
      <div className="app-actions"><button type="button" disabled={busy} onClick={() => act(item, 'resume')}>Resume</button>
        <button type="button" className="secondary danger" disabled={busy} onClick={() => act(item, 'stop')}>Stop sharing</button></div>
    </div>
  </details>;
  return <details className="shared-menu" ref={menu}>
    <summary aria-label={`Manage ${item.title}`} title="Manage">⋯</summary>
    <div className="shared-menu-body">
      {link && <div className="app-actions"><CopyLink link={link}/>
        {item.reach === 'public' && <a className="button-like secondary-link" href={link} target="_blank" rel="noreferrer">Open in new tab</a>}</div>}
      {choices.length > 1 && <fieldset className="app-visibility"><legend className="small">Who can open it</legend>
        {choices.map(value => <label key={value} className="small"><input type="radio" name={name} value={value} checked={item.reach === value}
          disabled={busy} onChange={() => act(item, app ? 'visibility' : value, value)}/> {WHO[value]}</label>)}</fieldset>}
      <Slot name="share.item" props={{place: 'manage', kind: item.kind, item: app || page || item, reach: item.reach, snapshot, busy, onRefresh}}/>
      {page?.path && <label className="small check"><input type="checkbox" checked={!!page.follows} disabled={busy}
        onChange={() => act(item, page.follows ? 'pause' : 'follow')}/> Keep up to date with {page.path}
        {page.follows && page.updated_at ? <span className="muted"> · updated {age(page.updated_at)}</span> : null}</label>}
      {app && <p className="muted small">Runs on your computer: port {app.port}, <code>{app.command}</code> in <code>~/{app.cwd}</code>.
        {item.reach !== 'public' && ' Opening it starts your computer when it is off.'}</p>}
      {link && <div><button type="button" className="secondary" disabled={busy} onClick={() => act(item, app ? 'rotate' : 'replace')}>Get a new link</button>
        <p className="muted small">The old link stops working.</p></div>}
      {app && <div><button type="button" className="secondary" disabled={busy} onClick={() => act(item, 'pause')}>Pause</button>
        <p className="muted small">It stops until you resume it; its link and setup stay.</p></div>}
      <button type="button" className="secondary danger" disabled={busy} onClick={() => act(item, 'stop')}>Stop sharing</button>
    </div>
  </details>;
}

type View = 'all' | 'yours' | 'shared';
export const SharedGallery = memo(function SharedGallery({csrf, open, onOpen = openBeside}: {csrf: string; open: boolean; onOpen?: (pane: PaneSpec) => void}) {
  const bots = useBots();
  const names = Object.fromEntries(bots.bots.map(bot => [bot.id, bot.name]));
  const accent = useAccents();
  const builtBy = (bot: string) => bot ? <span className="muted small app-bot">Built by {names[bot] || 'a removed agent'}</span> : null;
  const appsStore = useAppsSnapshot(open);
  const [data, setData] = useState<Snapshot | null>(() => {
    const s = appsStore.snapshot as Snapshot | null;
    return s && Array.isArray(s.pending) ? s : null;
  });
  const [pages, setPages] = useState<{pages: PublishedPage[]; company: Shared[]; snapshot: unknown} | null>(null);
  const [message, setMessage] = useState<{text: string; error: boolean} | null>(null);
  const [busy, setBusy] = useState('');
  const [view, setView] = useState<View>('all');
  const [query, setQuery] = useState('');
  const [showStopped, setShowStopped] = useState(false);
  const [chosen, setChosen] = useState<Record<string, string>>({});
  const [pendingOptions, setPendingOptions] = useState<Record<string, Record<string, unknown>>>({});

  function loadPages() {
    return fetch(PAGES_API, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(response => response.ok ? response.json() : Promise.reject(response.status))
      .then(value => {
        if (Array.isArray(value?.pages)) setPages({pages: value.pages, company: Array.isArray(value.company) ? value.company : [], snapshot: value});
      });
  }

  function refreshGallery() {
    void appsStore.refresh();
    void loadPages().catch(() => undefined);
    followedChanged();
  }

  useEffect(() => {
    const s = appsStore.snapshot as Snapshot | null;
    if (s === null) { setData(null); return; }
    if (Array.isArray(s.pending)) setData(s);
    else if (open) setMessage({text: 'Your apps could not be loaded.', error: true});
  }, [appsStore.snapshot, open]);

  useEffect(() => {
    if (!open) return;
    let live = true;
    void appsStore.refresh().then(ok => {
      if (live && !ok) setMessage({text: 'Your apps could not be loaded.', error: true});
    });
    fetch(PAGES_API, {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(response => response.ok ? response.json() : Promise.reject(response.status))
      .then(value => {
        if (!live || !Array.isArray(value?.pages)) return;
        setPages({pages: value.pages, company: Array.isArray(value.company) ? value.company : [], snapshot: value});
      })
      .catch(() => { if (live) setMessage({text: 'Your shared pages could not be loaded.', error: true}); });
    return () => { live = false; };
  }, [open]);

  async function act(item: Item, action: string, value?: string, extra?: Record<string, unknown>) {
    setBusy(item.key); setMessage(null);
    try {
      if (item.kind === 'app' || action === 'approve' || action === 'decline') {
        const response = await fetch(API + action + '/', {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrf},
          body: JSON.stringify(value ? {...(extra || {}), id: item.id, visibility: value} : {id: item.id})});
        const result = await response.json();
        if (result.snapshot && Array.isArray(result.snapshot.active)) { shareApps(result.snapshot); setData(result.snapshot); }
        setMessage(result.error ? {text: result.error, error: true} : {text: result.notice, error: false});
      } else {
        const response = await fetch(`${PAGES_API}${item.id}/${action}`, {method: 'POST', credentials: 'same-origin', headers: {'X-CSRFToken': csrf}});
        const result = await response.json();
        if (typeof result.error === 'string') { setMessage({text: result.error, error: true}); return; }
        if (!response.ok || !Array.isArray(result.pages)) throw new Error();
        setPages(previous => previous && {...previous, pages: result.pages});
        // The chat's cards say whether a share follows their file; pause, resume and stop change it.
        followedChanged();
      }
    } catch {
      setMessage({text: 'The change could not be confirmed. Reload to see the current state.', error: true});
    } finally { setBusy(''); }
  }

  if (!data && !pages) {
    if (message) return <p className="muted" role={message.error ? 'alert' : 'status'}>{message.text}</p>;
    return <div className="skel-region">
      <span className="visually-hidden" role="status">Loading…</span>
      {[0, 1, 2].map(i => <div key={i} className="skel-row" aria-hidden="true">
        <span className="skel-bar" style={{width: `${55 + (i % 2) * 18}%`}}/>
        <span className="skel-bar sm" style={{width: '35%'}}/>
      </div>)}
    </div>;
  }
  const reachOf = (value?: string): Reach => value === 'company' ? 'company' : value === 'private' ? 'private' : 'public';
  const items: Item[] = [
    ...(data?.active || []).map(app => ({key: 'app' + app.id, kind: 'app' as const, id: app.id, title: app.name, at: app.created_at,
      reach: reachOf(app.visibility), mine: true, app, bot: app.bot})),
    ...(data?.paused || []).map(app => ({key: 'app' + app.id, kind: 'app' as const, id: app.id, title: app.name, at: app.paused_at || '',
      reach: reachOf(app.visibility), mine: true, paused: true, bot: app.bot})),
    ...(pages?.pages || []).filter(page => page.state === 'active' || showStopped).map(page => ({key: 'page' + page.id,
      kind: page.kind === 'file' ? 'file' as const : 'page' as const, id: page.id, title: page.title, at: page.created_at,
      // An expired public link is listed as `private`, so choosing "public" starts a new life.
      reach: reachOf(page.visibility), mine: true, page, bot: page.bot,
      stopped: page.state === 'active' ? undefined : page.stopped_reason || 'Stopped'})),
    ...(data?.company || []).filter(app => !app.mine).map(app => ({key: 'app' + app.id, kind: 'app' as const, id: app.id,
      title: app.name || '', at: '', reach: 'company' as const, mine: false, owner: app.owner})),
    ...(pages?.company || []).filter(page => !page.mine).map(page => ({key: 'page' + page.id,
      kind: (page as {kind?: string}).kind === 'file' ? 'file' as const : 'page' as const, id: page.id, title: page.title || '', at: '',
      reach: 'company' as const, mine: false, owner: page.owner})),
    ...(showStopped ? data?.stopped || [] : []).map(app => ({key: 'app' + app.id, kind: 'app' as const, id: app.id, title: app.name,
      at: app.stopped_at || '', reach: 'private' as const, mine: true, stopped: app.reason, bot: app.bot})),
  ].sort((a, b) => (Date.parse(b.at) || 0) - (Date.parse(a.at) || 0));
  const words = query.trim().toLowerCase();
  const shown = items.filter(item => (view === 'all' || (view === 'yours') === item.mine) && (!words || item.title.toLowerCase().includes(words)));
  // Owner, 2026-11-11: the member's own items under the agent that made each one, in the agent's
  // accent; an item from no known agent under Other, last. A colleague's items under that person.
  const agentName = (bot?: string) => (bot && names[bot]) || '';
  const sections: {key: string; label: string; accent?: string; items: Item[]}[] = [];
  const mine = shown.filter(item => item.mine), theirs = shown.filter(item => !item.mine);
  for (const bot of [...new Set(mine.map(item => agentName(item.bot) ? item.bot! : ''))]
      .sort((a, b) => !a ? 1 : !b ? -1 : agentName(a).localeCompare(agentName(b)))) {
    sections.push({key: 'agent' + bot, label: bot ? agentName(bot) : 'Other', accent: bot ? accent(bot) : undefined,
      items: mine.filter(item => (agentName(item.bot) ? item.bot : '') === bot)});
  }
  for (const owner of [...new Set(theirs.map(item => item.owner || ''))].sort((a, b) => a.localeCompare(b))) {
    sections.push({key: 'owner' + owner, label: owner ? `From ${owner}` : 'From a colleague',
      items: theirs.filter(item => (item.owner || '') === owner)});
  }
  const stoppedCount = (data?.stopped.length || 0) + (pages?.pages.filter(page => page.state !== 'active').length || 0);
  // An owner-only app is never shared, so it offers no reach.
  const choices = (item: Item): Reach[] => item.app
    ? data?.share_allowed && !item.app.owner_only ? offeredReaches([...(item.reach === 'private' ? ['private' as const] : []), 'company', 'public'], data) : []
    : offeredReaches(['company', 'public'], pages?.snapshot);
  const pending = data?.pending || [];
  // A new version of a link for anyone waits here until the member publishes it.
  const versions = items.filter(item => item.page?.waiting_at && !item.stopped);
  return <div className="shared-gallery">
    <div className="shared-toolbar">
      <div className="tabs" role="tablist" aria-label="Show">
        {([['all', 'All'], ['yours', 'Yours'], ['shared', 'Shared with you']] as [View, string][]).map(([value, label]) =>
          <button key={value} type="button" role="tab" className={'tab' + (view === value ? ' active' : '')} aria-selected={view === value}
            onClick={() => setView(value)}>{label}</button>)}
      </div>
      <input type="search" className="shared-search" placeholder="Search" aria-label="Search shared items" value={query}
        onChange={event => setQuery(event.target.value)}/>
      {stoppedCount > 0 && <button type="button" className="quiet" aria-pressed={showStopped} onClick={() => setShowStopped(!showStopped)}>
        {showStopped ? 'Hide stopped' : `Show stopped (${stoppedCount})`}</button>}
    </div>
    {message && <p className={'security-message ' + (message.error ? 'error' : 'ok')} role={message.error ? 'alert' : 'status'}>{message.text}</p>}
    {pending.length + versions.length > 0 && <section className="shared-notice" aria-labelledby="apps-waiting-title">
      <h3 id="apps-waiting-title">Waiting for your approval</h3>
      <ul className="security-rows">{versions.map(item => <li key={item.key}>
        <div className="row-main"><strong>{item.title}</strong><span className="pill wait">New version</span></div>
        <p className="muted app-meta">Your agent showed a new version of {item.page?.path} {age(item.page?.waiting_at || '')}.
          {' '}Anyone with the link sees the earlier version until you publish this one.</p>
        <div className="app-actions">
          <button type="button" className="secondary" onClick={() => onOpen({kind: 'page', page: item.id})}>Open the link's version</button>
          <button type="button" disabled={!!busy} onClick={() => void act(item, 'publish-version')}>Publish it</button>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => void act(item, 'keep-version')}>Keep the current one</button>
        </div>
      </li>)}{pending.map(item => <li key={item.id}>
        <div className="row-main"><strong>{item.name}</strong><span className="pill wait">App</span>{builtBy(item.bot)}</div>
        <p className="muted app-meta">Port {item.port} · starts with <code>{item.command}</code> in <code>~/{item.cwd}</code> · asked {age(item.created_at)}</p>
        <p className="muted small">The command starts it when a request finds nothing listening.</p>
        {data?.share_allowed ? <><Visibility name={'reach-' + item.id} value={chosen[item.id] || 'company'} snapshot={data}
          onChange={value => setChosen({...chosen, [item.id]: value})}/>
          <Slot name="share.options" props={{kind: 'app', reach: chosen[item.id] || 'company', snapshot: data, options: pendingOptions[item.id] || {},
            setOptions: (next: Record<string, unknown>) => setPendingOptions(previous => ({...previous, [item.id]: next})), disabled: !!busy}}/></>
          : <p className="muted small">Only you can open it. Your group does not share apps with others.</p>}
        <div className="app-actions">
          <button type="button" disabled={!!busy || !data?.allowed} onClick={() => void act({key: 'pending' + item.id, kind: 'app', id: item.id,
            title: item.name, at: '', reach: 'private', mine: true}, 'approve', data?.share_allowed ? chosen[item.id] || 'company' : 'private',
            data?.share_allowed ? pendingOptions[item.id] : undefined)}>
            {data?.share_allowed ? 'Share' : 'Run it for me'}</button>
          <button type="button" className="secondary" disabled={!!busy} onClick={() => void act({key: 'pending' + item.id, kind: 'app', id: item.id,
            title: item.name, at: '', reach: 'private', mine: true}, 'decline')}>Decline</button>
        </div>
      </li>)}</ul>
    </section>}
    {shown.length ? sections.map(section => <section key={section.key} className="shared-section"
        data-accent={section.accent} aria-label={section.label}>
      <h3 className="shared-section-title">{section.accent && <span className="shared-section-dot" aria-hidden="true"/>}
        {section.label} <span className="muted small">({section.items.length})</span></h3>
      <ul className="shared-grid" aria-label={section.label}>{section.items.map(item => <li key={item.key}
        className={'shared-card' + (item.stopped ? ' stopped' : '')} aria-label={item.title}>
      <Preview item={item}/>
      <div className="shared-card-foot">
        <div className="shared-card-text">
          {item.stopped ? <strong>{item.title}</strong>
            : <button type="button" className="shared-card-open" onClick={() => onOpen(item.kind === 'app' ? {kind: 'app', app: item.id} : {kind: 'page', page: item.id})}>{item.title}</button>}
          <span className="muted small">{KIND[item.kind]} · {item.stopped || (item.paused ? `paused ${age(item.at)}`
            : item.mine ? `shared ${age(item.at)}` : `from ${item.owner}`)}</span>
          {!item.stopped && <Slot name="share.item" props={{place: 'card', kind: item.kind, item: item.app || item.page || item,
            reach: item.reach, mine: item.mine, snapshot: item.kind === 'app' ? data : pages?.snapshot}}/>}
        </div>
        {!item.stopped && <Glyph name={item.reach} label={WHO[item.reach]}/>}
        {!item.stopped && <StarButton kind="dashboard" title={item.title}
          metadata={item.kind === 'app'
            ? {app_id: item.id, dashboard_kind: 'app', ...(item.bot ? {bot: item.bot} : {})}
            : {page_id: item.id, dashboard_kind: item.kind === 'file' ? 'file' : 'page', ...(item.bot ? {bot: item.bot} : {})}}/>}
        {item.mine && !item.stopped && <Manage item={item} busy={busy === item.key} choices={choices(item)}
          snapshot={item.kind === 'app' ? data : pages?.snapshot} onRefresh={refreshGallery}
          act={(target, action, value) => void act(target, action, value)}/>}
      </div>
    </li>)}</ul></section>)
    : <p className="muted shared-empty">{view === 'shared' ? 'Nothing is shared with you yet.'
      : data && !data.allowed && !pages?.pages.length ? 'Your company or group does not allow shared apps.'
      : words ? 'Nothing matches your search.' : 'Nothing shared yet. Ask an agent to share a page, a file or an app; you approve apps here.'}</p>}
  </div>;
});


/* A bot's app.publish request, answered where it was asked: in the conversation.
 * Once the request is closed (declined, superseded, or its app stopped) the card goes away. */
/* ADR 0138 amendment 2026-11-07 (owner): an app that only the member can open, from a request made
 * in the last two minutes, opens beside the chat by itself, once in this browser, while the page is
 * visible. An older request, as in a past conversation, waits for Open. */
const AUTO_OPEN_MS = 2 * 60 * 1000;
const fresh = (at: string) => { const made = Date.parse(at); return Number.isFinite(made) && Date.now() - made < AUTO_OPEN_MS; };
const openedKey = (request: string) => 'dezk.app-auto-open.' + request;
function opened(request: string) { try { return sessionStorage.getItem(openedKey(request)) === '1'; } catch { return true; } }
function remember(request: string) { try { sessionStorage.setItem(openedKey(request), '1'); } catch { /* opened once anyway */ } }

const snapshotHasRequest = (s: Snapshot | null, request: string) => Boolean(
  s && Array.isArray(s.pending) && (
    s.pending.some(item => item.id === request)
    || s.active.some(item => item.request === request)
    || Boolean(s.paused?.some(item => item.request === request))
    || s.stopped.some(item => item.request === request)
  ),
);

export function AppApprovalCard({request, run = false}: {request: string; run?: boolean}) {
  const appsStore = useAppsSnapshot();
  const [data, setData] = useState<Snapshot | null>(() => {
    const s = appsStore.snapshot as Snapshot | null;
    return snapshotHasRequest(s, request) ? s : null;
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [reach, setReach] = useState(run ? 'private' : 'company');
  const [options, setOptions] = useState<Record<string, unknown>>({});
  const autoOpened = useRef(false);
  const hasDataRef = useRef(data !== null);
  hasDataRef.current = data !== null;
  const settledRef = useRef(data !== null);
  useEffect(() => {
    const s = appsStore.snapshot as Snapshot | null;
    if (s === null) { setData(null); return; }
    if (Array.isArray(s.pending) && (settledRef.current || snapshotHasRequest(s, request))) {
      setData(s);
    }
  }, [appsStore.snapshot, request]);
  useEffect(() => {
    let live = true;
    const initial = appsStore.snapshot as Snapshot | null;
    const hasInitial = snapshotHasRequest(initial, request);
    settledRef.current = hasInitial;
    setData(hasInitial ? initial : null);
    const load = async () => {
      const coalesced = appsStore.isLoading();
      let ok = await appsStore.refresh();
      if (!live) return;
      if (ok && coalesced) {
        const snap = appsStore.currentSnapshot() as Snapshot | null;
        if (!snapshotHasRequest(snap, request)) {
          ok = await appsStore.refresh();
          if (!live) return;
        }
      }
      if (ok) {
        settledRef.current = true;
        const snap = appsStore.currentSnapshot() as Snapshot | null;
        if (snap && Array.isArray(snap.pending)) setData(snap);
        setError(prev => prev === 'The app request could not be loaded.' ? '' : prev);
      } else if (!hasDataRef.current) {
        setError('The app request could not be loaded.');
      }
    };
    void load();
    // A request shared, declined, or stopped elsewhere is reflected when the page is seen again.
    const visible = () => { if (document.visibilityState === 'visible') void load(); };
    document.addEventListener('visibilitychange', visible);
    return () => { live = false; document.removeEventListener('visibilitychange', visible); };
  }, [request]);
  useEffect(() => {
    if (!run || !data || autoOpened.current) return;
    const pending = data.pending.find(item => item.id === request);
    if (!pending || !fresh(pending.created_at) || document.visibilityState !== 'visible' || opened(request)) return;
    autoOpened.current = true;
    remember(request);
    void decide('approve');
  }, [data, run, request]);
  async function decide(action: 'approve' | 'decline') {
    setBusy(true); setError('');
    try {
      const response = await fetch(API + action + '/', {method: 'POST', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRFToken': pageCsrf()},
        body: JSON.stringify(action === 'approve' ? {...options, id: request, visibility: reach} : {id: request})});
      const result = await response.json();
      if (result.snapshot && Array.isArray(result.snapshot.pending)) { shareApps(result.snapshot); setData(result.snapshot); }
      if (result.error) setError(result.error);
      const started = run ? result.snapshot?.active?.find((item: Live) => item.request === request) : undefined;
      if (started) openBeside({kind: 'app', app: started.id});
    } catch {
      setError('The change could not be confirmed. Check Computers for the current state.');
    } finally { setBusy(false); }
  }
  if (!data) return error ? <section className="app-approval-card"><p className="muted small">{error}</p></section> : null;
  const pending = data.pending.find(item => item.id === request);
  const published = data.active.find(item => item.request === request);
  // The owner stops the app here too; the answer's list shows the card as stopped.
  const stop = published && <StopAppButton app={published}
    onDone={result => {
      const next = result.snapshot as Snapshot | undefined;
      if (next && Array.isArray(next.pending)) setData(next);
    }}/>;
  if (published?.visibility === 'private') return <section className="app-approval-card compact" aria-label="Running app">
    <p><strong>{published.name}</strong> is running. Only you can open it.</p>
    <div className="app-actions"><button type="button" className="secondary" onClick={() => openBeside({kind: 'app', app: published.id})}>Open</button>{stop}</div>
  </section>;
  if (published) return <section className="app-approval-card compact" aria-label="Shared app">
    <p><strong>{published.name}</strong> is shared.</p>
    <div className="app-actions"><CopyLink link={published.link}/>
      <button type="button" className="secondary" onClick={() => openBeside({kind: 'app', app: published.id})}>Open in pane</button>
      {published.visibility !== 'company' && <a className="button-like secondary-link" href={published.link} target="_blank" rel="noreferrer">Open in new tab</a>}{stop}</div>
  </section>;
  const resting = !pending && data.paused?.find(item => item.request === request);
  if (resting) return <section className="app-approval-card compact" aria-label="Paused app">
    <p><strong>{resting.name}</strong> is paused. Its link opens nothing until you resume it.</p>
    <div className="app-actions"><ResumeAppButton app={resting}
      onDone={result => {
        const next = result.snapshot as Snapshot | undefined;
        if (next && Array.isArray(next.pending)) setData(next);
      }}/></div>
  </section>;
  const ended = !pending && data.stopped.find(item => item.request === request);
  if (ended) return <section className="app-approval-card compact" aria-label="Stopped app">
    <p className="muted"><strong>{ended.name}</strong> is stopped.</p>
  </section>;
  if (!pending) return null;
  if (run) return <section className="app-approval-card compact" aria-label="Running app">
    <p><strong>{pending.name}</strong> is ready. Only you can open it.</p>
    <div className="app-actions"><button type="button" className="secondary" disabled={busy} onClick={() => void decide('approve')}>Open</button></div>
    {error && <p className="muted small">{error}</p>}
  </section>;
  return <section className="app-approval-card" aria-label="App share request">
    <p className="eyebrow">SHARE AN APP</p>
    <p><strong>{pending.name}</strong> on port {pending.port}</p>
    <p className="muted small">Starts with <code>{pending.command}</code> in <code>~/{pending.cwd}</code>.
      Its requests reach your workspace.</p>
    <Visibility name={'reach-card-' + request} value={reach} snapshot={data} onChange={setReach}/>
    <Slot name="share.options" props={{kind: 'app', reach, snapshot: data, options, setOptions, disabled: busy}}/>
    <div className="app-actions">
      <button type="button" disabled={busy || !data.allowed} onClick={() => void decide('approve')}>Share</button>
      <button type="button" className="secondary" disabled={busy} onClick={() => void decide('decline')}>Decline</button>
    </div>
    {!data.allowed && <p className="muted small">Your company or group does not allow inbound apps.</p>}
    {error && <p className="security-message error" role="alert">{error}</p>}
  </section>;
}
