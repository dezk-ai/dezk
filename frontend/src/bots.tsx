import {usePhone} from './media-queries';
import {isNonBotView} from './app/shell';
import {useServiceUnavailable} from './service-health';
import {useRailView} from './rail-sections';
import {useSimpleMode} from './interface-mode';
import {createRoot} from 'react-dom/client';
import {ConfirmButton, ConfirmDialog} from './confirm';
import {createPortal} from 'react-dom';
import {useEffect, useLayoutEffect, useMemo, useRef, useState, type LiHTMLAttributes, type RefObject} from 'react';
import {moveBot, orderBots, useBotOrder} from './bot-order';
import {accentOf, setAccentBots, useAccents} from './bot-accents';
import {ICONS, TEMPLATES, templateBlurb, templateByName, templateInstructions, templateRoutines, templateSkills, type TemplateRoutine} from './bot-presets';
import {diffLines, hasDiff} from './text-diff';
/** Owner, 2026-11-04: the New agent grid shows the templates by name, with Getting Started, the starting
 * point for a new member, first. TEMPLATES keeps each template's content in the order it was added. */
const SHOWN_TEMPLATES = [...TEMPLATES].sort((a, b) => Number(b.name === 'Getting Started') - Number(a.name === 'Getting Started')
  || a.name.localeCompare(b.name, 'en'));
import {BotIcon as Icon} from './bot-icon';
import {BotModelField, isNewPickAllowed, ModelDetails, type ModelDraft, modelDraftChanged, ModelSelect, saveModelDraft, setBotModel, setCurrentBot, useCurrentBot, useModelPicker} from './model-pill';
import {PAST_EVENT} from './past-conversations';
import {stopApp, useRunningApps, useSharedApps} from './app-pane';
import {openBeside} from './panes';
import {parseRoute} from './route';
import {isNavIconName, NavIcon} from './nav-icons';
import {slotText, extensionText, useSlot} from './slots';
import {CONTENT_FREE_ROOT, RegionBoundary} from './region-boundary';
import {modelSentence} from './assistant-about';
import {routinesAbout} from './assistant-routines';
import {ADMIN_RETENTION_DAYS, adminAreaNames, useAdminAssistantMeta} from './admin-assistant';
import {checkQuery, clearSearch, ConversationSearchResults, searchConversations, useConversationSearch} from './conversation-search';
export type Bot = {id: string; name: string; bot_version?: string; instructions?: string; icon?: string; default?: boolean; shared?: boolean; suspended?: boolean; owner?: string; shares?: string[];
  // The skills the bot reads at the start of every turn, as Hermes skills.auto_load.
  catalog_skills?: boolean;
  // The agent browses in its own hidden browser session; its owner chooses. Off by default.
  own_browser?: boolean;
  job_spend_micros?: number | null;
  // The tools the agent may use; null for all of them.
  tools?: string[] | null;
  // ADR 0209 phase 2: an assistant bot's reserved kind; the platform fixes its name and instructions.
  kind?: string};
// The tag, the glyph and the fixed description of each assistant bot: its stored instructions are empty, because the
// platform pins them. docs/editions.md (amendment of 2026-11-26): an extension's assistant bot gives them as the text entries
// `assistant.KIND.tag`, `assistant.KIND.glyph` and `assistant.KIND.about`.
const ADMIN_ASSISTANT = {tag: 'Admin', glyph: 'settings', about: 'Helps you manage your company. Proposes changes for you to confirm.'};
const assistant = (kind: string, field: keyof typeof ADMIN_ASSISTANT) =>
  kind === 'admin_assistant' ? ADMIN_ASSISTANT[field] : (extensionText(`assistant.${kind}.${field}`) ?? '');
/** The assistant bots first, at the top of the rail, then every other bot in the member's own order. */
// An assistant bot opens from its own entry above this list, so it has no row here.
const railOrder = (bots: Bot[], order: readonly string[]) => orderBots(bots.filter(bot => !bot.kind), order);
// A row's place in the member's order, and its drag and drop handlers.
type Reorder = {index: number; count: number; by: (delta: number) => void; row: LiHTMLAttributes<HTMLLIElement> & {[key: `data-${string}`]: string | undefined}};
type Mutation = 'bot_create' | 'bot_delete' | 'bot_update' | 'bot_catalog_skills' | 'bot_own_browser' | 'bot_job_spend' | 'bot_share' | 'bot_unshare';
export type BotActions = {computerSetup?: {size: string; setup_url: string | null}; choose: (id: string) => void; prefetch?: (id: string) => void; reset: (id: string) => Promise<void>;
  // Optional paused starter routines bundled with a ready-made agent template.
  seedTemplateRoutines?: (botId: string, routines: readonly TemplateRoutine[]) => Promise<number>;
  // ADR 0317: the member's own choice for one agent; without `on` it is only read.
  memoryCapture?: (id: string, on?: boolean) => Promise<boolean>;
  mutate: (action: Mutation, payload: Record<string, string | string[] | boolean | number | null>) => Promise<unknown>};
// `running` names the bots with a turn in flight, for the rail's state dot.
type State = {bots: Bot[]; current: string | null; previews: Record<string, string>; disabled: boolean; running?: string[]};
function Avatar({bot}: {bot: Pick<Bot, 'id' | 'name' | 'icon' | 'kind'>}) {
  const accent = useAccents();
  if (bot.kind) {
    const glyph = assistant(bot.kind, 'glyph');
    if (isNavIconName(glyph)) return <span className="avatar assistant-avatar" aria-hidden="true"><NavIcon name={glyph}/></span>;
  }
  return <span className="avatar" data-accent={accent(bot.id)}><Icon icon={bot.icon} name={bot.name}/></span>;
}
function IconPicker({value, change, label, disabled}: {value: string; change: (icon: string) => void; label: string; disabled: boolean}) {
  return <div className="icon-picker" role="radiogroup" aria-label={label}>{['', ...ICONS].map(icon =>
    <button key={icon} type="button" role="radio" aria-checked={value === icon} aria-label={icon || 'Initial'} title={icon || 'Initial'} data-icon={icon} disabled={disabled} onClick={() => change(icon)}>{icon ? <Icon icon={icon}/> : 'Aa'}</button>)}</div>;
}
function AdminAboutDetails() {
  const meta = useAdminAssistantMeta();
  const names = adminAreaNames();
  const lookUp = meta.areas
    .map(area => names[area])
    .filter((name): name is string => Boolean(name))
    .map(name => name.replace(/^./, first => first.toUpperCase()));
  return <>
    <section id="admin-assistant-about" className="bot-edit-section assistant-about" aria-label="About this assistant">
      <div className="instructions assistant-about-text">
        <p>The Admin assistant helps you manage your company in plain words.</p>
        <p>{slotText('assistant.who-can-use', 'Administrators and owners can use it, each within what their roles allow.')} Each person sees only their own conversations.</p>
        {lookUp.length > 0
          ? <><p>It can look up:</p><ul className="assistant-about-areas">{lookUp.map(item => <li key={item}>{item}</li>)}</ul></>
          : <p>It can look up only what your current roles allow.</p>}
        <p>It never changes anything by itself. It prepares a proposal, and nothing changes until you confirm it on its card.</p>
        <p>{modelSentence(meta.model)}</p>
        <p>Conversations are kept for {ADMIN_RETENTION_DAYS} days after the last change. New conversation starts a fresh one.</p>
      </div>
    </section>
    <section className="bot-edit-section" aria-label="Routines">
      <h4>Routines</h4>
      <div className="instructions assistant-about-text assistant-about-routines">
        {routinesAbout(meta.routineCost).map((line, index) => <p key={index}>{line}</p>)}
      </div>
    </section>
    <p className="muted small">The platform sets its name, instructions, and tools. It has no browser, no web access, and no terminal. You cannot rename, share, or delete it.</p>
  </>;
}
// ADR 0052 amendment 2026-10-12: the share form names a colleague from the
// company's active members; the page shares one recent read of them and names shares by them.
// The read was kept for the page's life, so a colleague who joined
// later could not be picked; it now expires, and the share form reads afresh on focus.
export type Colleague = {subject: string; name: string; handle: string};
const COLLEAGUE_READ_MS = 60_000;
let colleagueRead: Promise<Colleague[]> | null = null, colleagueReadAt = 0;
if (typeof window !== 'undefined') {
  const clearColleagues = () => { colleagueRead = null; colleagueReadAt = 0; };
  window.addEventListener('platform-signed-out', clearColleagues);
  window.addEventListener('pagehide', clearColleagues);
}
function loadColleagues(fresh = false) {
  if (fresh || Date.now() - colleagueReadAt > COLLEAGUE_READ_MS) colleagueRead = null;
  if (!colleagueRead) {
    colleagueReadAt = Date.now();
    colleagueRead = fetch('/account/colleagues/api/', {credentials: 'same-origin', headers: {Accept: 'application/json'}})
      .then(response => response.ok ? response.json() : Promise.reject(new Error(String(response.status))))
      .then((body: {colleagues?: unknown}) => Array.isArray(body.colleagues) ? body.colleagues as Colleague[] : [])
      .catch(() => { colleagueRead = null; return [] as Colleague[]; });
  }
  return colleagueRead;
}
function useColleagues(wanted = true): [Colleague[] | null, () => void] {
  const [list, setList] = useState<Colleague[] | null>(null);
  const live = useRef(true);
  useEffect(() => {
    live.current = true;
    if (wanted) void loadColleagues().then(rows => { if (live.current) setList(rows); });
    return () => { live.current = false; };
  }, [wanted]);
  // A failed fresh read keeps the list the form already shows.
  const refresh = () => { void loadColleagues(true).then(rows => { if (live.current && rows.length) setList(rows); }); };
  return [list, refresh];
}
const colleagueName = (list: Colleague[] | null, subject?: string) =>
  list?.find(person => person.subject === subject)?.name || (list ? 'a former colleague' : 'a colleague');
/** The agent's icon as a button; the icon choices open in a small popover under it. */
function IconMenu({bot, icon, change, disabled}: {bot: Bot; icon: string; change: (icon: string) => void; disabled: boolean}) {
  const [open, setOpen] = useState(false);
  const holder = useRef<HTMLDivElement>(null), button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) {
        if (event.key !== 'Escape') return;
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        button.current?.focus();
        return;
      }
      if (!holder.current?.contains(event.target as Node)) setOpen(false);
    };
    const onClosed = () => setOpen(false);
    document.addEventListener('pointerdown', close, true);
    document.addEventListener('keydown', close, true);
    window.addEventListener('platform:agent-settings-closed', onClosed);
    return () => {
      document.removeEventListener('pointerdown', close, true);
      document.removeEventListener('keydown', close, true);
      window.removeEventListener('platform:agent-settings-closed', onClosed);
    };
  }, [open]);
  return <div className="bot-icon-menu" ref={holder}>
    <button ref={button} type="button" className="quiet bot-icon-button" aria-label={'Icon for ' + bot.name} aria-haspopup="true" aria-expanded={open}
      disabled={disabled} onClick={() => setOpen(!open)}><Avatar bot={{...bot, icon}}/><svg className={'bot-icon-chev' + (open ? ' is-open' : '')} width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M6 9l6 6 6-6"/></svg></button>
    <div className="bot-icon-popover" hidden={!open}><IconPicker value={icon} label={'Icon for ' + bot.name} disabled={disabled}
      change={next => {change(next); setOpen(false); button.current?.focus();}}/></div>
  </div>;
}
function SharePicker({bot, busy, share}: {bot: Bot; busy: boolean; share: (subject: string) => Promise<boolean>}) {
  const [colleagues, refreshColleagues] = useColleagues(), [query, setQuery] = useState(''), [problem, setProblem] = useState('');
  const shared = new Set(bot.shares || []);
  const choices = (colleagues || []).filter(person => !shared.has(person.subject));
  const label = (person: Colleague) => person.name === person.handle ? person.handle : `${person.name} (${person.handle})`;
  const list = 'share-colleagues-' + bot.id;
  if (colleagues && !colleagues.length) return <p className="muted small">No colleagues in your company to share with yet.</p>;
  return <form className="bot-share" onSubmit={async event => {
    event.preventDefault();
    const text = query.trim().toLowerCase();
    const named = (item: Colleague) => [item.handle, item.name, label(item)].some(value => value.toLowerCase() === text);
    const person = choices.find(named);
    if (!person) { setProblem(text && colleagues?.some(item => shared.has(item.subject) && named(item))
      ? 'This agent is already shared with that colleague.' : 'Choose a colleague from the list.'); return; }
    setProblem('');
    if (await share(person.subject)) setQuery('');
  }}>
    <label htmlFor={list + '-input'}>Share with a colleague</label>
    <input id={list + '-input'} list={list} placeholder={colleagues ? 'Type a name or email' : 'Loading colleagues…'} autoComplete="off"
      aria-describedby={problem ? list + '-problem' : undefined} aria-invalid={!!problem} value={query}
      disabled={busy || !colleagues} onFocus={refreshColleagues} onChange={event => { setProblem(''); setQuery(event.target.value); }}/>
    <datalist id={list}>{choices.map(person => <option key={person.subject} value={label(person)}/>)}</datalist>
    <button className="secondary" type="submit" disabled={busy || !colleagues}>Share</button>
    {problem && <p id={list + '-problem'} className="small" role="alert">{problem}</p>}
  </form>;
}
function useMutation() {
  const [busy, setBusy] = useState(false), [error, setError] = useState('');
  const locked = useRef(false);
  async function run(action: () => Promise<unknown>) {
    if (locked.current) return false;
    locked.current = true; setBusy(true); setError('');
    try {await action(); return true;}
    catch {setError('The change could not be confirmed. Refresh before trying again.'); return false;}
    finally {locked.current = false; setBusy(false);}
  }
  return {busy, error, run, clearError: () => setError('')};
}
type BotIntent = {action: 'reset'; sequence: number};
type RailApp = {id: string; name: string; visibility?: string};
// Owner, 2026-11-07: an agent's running apps as a menu by its opener, in the icon strip and the chat header.
// A choice opens the app in a pane beside the chat; Esc or Tab returns to the opener; a click outside closes it.
function useAppsMenu(opener: RefObject<HTMLElement | null>) {
  const [at, setAt] = useState<{left: number; top: number} | null>(null);
  // The app whose Stop asks "for everyone?" before it acts, and the last stop error.
  const [asking, setAsking] = useState('');
  const [failed, setFailed] = useState('');
  const box = useRef<HTMLDivElement>(null);
  const close = (focus = false) => {setAt(null); setAsking(''); if (focus) opener.current?.focus();};
  const stop = async (app: RailApp) => {
    if (app.visibility !== 'private' && asking !== app.id) {setAsking(app.id); return;}
    setAsking('');
    const result = await stopApp(app.id);
    setFailed(result.error);
    if (!result.error) close(true);
  };
  useLayoutEffect(() => {
    if (!at || !box.current) return;
    box.current.querySelector<HTMLElement>('[role="menuitem"]')?.focus();
    const bounds = box.current.getBoundingClientRect();
    const left = Math.max(8, Math.min(at.left, innerWidth - bounds.width - 8)), top = Math.max(8, Math.min(at.top, innerHeight - bounds.height - 8));
    if (left !== at.left || top !== at.top) setAt({left, top});
    const outside = (event: PointerEvent) => {if (!box.current?.contains(event.target as Node) && !opener.current?.contains(event.target as Node)) close();};
    const hide = (event: Event) => {if (event.type !== 'scroll' || !box.current?.contains(event.target as Node)) close();};
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', hide);
    window.addEventListener('scroll', hide, true);
    return () => {document.removeEventListener('pointerdown', outside, true); window.removeEventListener('resize', hide); window.removeEventListener('scroll', hide, true);};
  }, [at]);
  const menu = (id: string, name: string, apps: RailApp[]) => at && createPortal(<div ref={box} id={id} className="bot-row-menu bot-apps-menu" role="menu" aria-label={`Apps by ${name}`} style={at}
    onClick={event => event.stopPropagation()} onKeyDown={event => {
      const items = [...box.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')], index = items.indexOf(document.activeElement as HTMLElement);
      if (event.key === 'ArrowDown') items[(index + 1) % items.length].focus();
      else if (event.key === 'ArrowUp') items[(index - 1 + items.length) % items.length].focus();
      else if (event.key === 'Escape' || event.key === 'Tab') {event.preventDefault(); event.stopPropagation(); close(true); return;}
      else return;
      event.preventDefault();
    }}>
    <div className="bot-apps-menu-head" aria-hidden="true">{name}</div>
    {apps.map(app => <div key={app.id} className="bot-apps-menu-row">
      <button type="button" role="menuitem" tabIndex={-1} onClick={() => {close(); openBeside({kind: 'app', app: app.id});}}>{app.name}<span aria-hidden="true"> ↗</span></button>
      <button type="button" role="menuitem" tabIndex={-1} className={asking === app.id ? 'danger' : 'quiet'}
        aria-label={asking === app.id ? `Stop ${app.name} for everyone who has it open` : `Stop ${app.name}`}
        onClick={() => void stop(app)}>{asking === app.id ? 'Stop for everyone?' : 'Stop'}</button></div>)}
    {failed && <p className="small error" role="alert">{failed}</p>}
  </div>, document.body);
  return {at, setAt, close, menu};
}
const appCount = (count: number) => `${count} running app${count === 1 ? '' : 's'}`;
// The apps an agent built and that run now, each one opened in a pane beside the chat (ADR 0138, ADR 0201).
// In the icon strip the count is a badge on the agent's icon, and it opens the apps as a menu just right
// of the strip; in the full list they open under the agent.
function BotApps({bot, apps}: {bot: Bot; apps: RailApp[]}) {
  const [open, setOpen] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const {at, setAt, close, menu} = useAppsMenu(toggle);
  if (!apps.length) return null;
  const label = `${appCount(apps.length)} by ${bot.name}`;
  const strip = () => toggle.current?.closest('.bot-rail-row')?.querySelector('.bot-text')?.getClientRects().length === 0;
  const press = () => {
    if (!strip()) {setOpen(value => !value); return;}
    if (at) {close(); return;}
    const row = toggle.current!.closest('.bot-rail-row')!.getBoundingClientRect();
    setAt({left: toggle.current!.closest('.rail')!.getBoundingClientRect().right + 4, top: row.top});
  };
  return <>
    <button ref={toggle} type="button" className="quiet bot-apps-toggle" aria-label={label} title={label} aria-expanded={open || !!at} aria-controls={`bot-apps-${bot.id}`} onClick={event => {event.stopPropagation(); press();}}><span aria-hidden="true">▣</span> {apps.length}</button>
    {open && !at && <ul id={`bot-apps-${bot.id}`} className="bot-apps" aria-label={`Apps by ${bot.name}`}>{apps.map(app =>
      <li key={app.id}><button type="button" className="quiet" onClick={() => openBeside({kind: 'app', app: app.id})}>{app.name}<span aria-hidden="true"> ↗</span></button></li>)}</ul>}
    {menu(`bot-apps-${bot.id}`, bot.name, apps)}
  </>;
}
/** Owner, 2026-11-07: the chat header shows the shown agent's running apps, and opens them as a menu. */
/** Owner, 2026-11-07: the apps that colleagues share with this member, in the rail under the agents.
 * Each row names the app and who shared it, and opens it beside the chat. An app leaves the list when
 * its owner stops it or stops sharing it with the member. Folded, the rail keeps one icon for each. */
export function SharedApps() {
  const shared = useSharedApps();
  if (!shared.length) return null;
  return <section id="shared-apps" className="shared-apps" aria-labelledby="shared-apps-name">
    <h2 className="eyebrow rail-group-name shared-apps-name" id="shared-apps-name">Shared with you</h2>
    <ul className="shared-apps-list">{shared.map(app => {
      const by = `Shared by ${app.owner}${app.groups?.length ? ` with ${app.groups.join(', ')}` : ''}`;
      return <li key={app.id}><button type="button" className="shared-app" title={`${app.name} · ${by}`} aria-label={`${app.name}, ${by}`}
        onClick={() => openBeside({kind: 'app', app: app.id})}>
        <span className="shared-app-icon" aria-hidden="true">▣</span>
        <span className="shared-app-text"><span className="shared-app-title">{app.name}</span><span className="shared-app-by">{by}</span></span>
      </button></li>;
    })}</ul>
  </section>;
}

export function AgentApps() {
  const bot = useCurrentBot(), running = useRunningApps();
  const button = useRef<HTMLButtonElement>(null);
  const {at, setAt, close, menu} = useAppsMenu(button);
  const apps = bot ? running.filter(app => app.bot === bot) : [];
  if (!apps.length) return null;
  const name = document.getElementById('chat-bot-line')?.textContent?.trim() || 'this agent';
  const label = `${appCount(apps.length)} by ${name}`;
  return <>
    <button ref={button} type="button" className="agent-apps-chip" aria-label={label} title={label} aria-haspopup="menu" aria-expanded={!!at} aria-controls="agent-apps-menu"
      onClick={() => {
        if (at) {close(); return;}
        const bounds = button.current!.getBoundingClientRect();
        setAt({left: bounds.left, top: bounds.bottom + 4});
      }}><span aria-hidden="true">▣</span> {apps.length} app{apps.length === 1 ? '' : 's'}</button>
    {menu('agent-apps-menu', name, apps)}
  </>;
}
/** A state that an extension marks on an agent in the rail (`bot.state`): its words in the row and in the agent's label. */
type BotMark = {state: string; note: string};

function BotRailRow({bot, preview, current, mark, running = false, actions, disabled, reorder, apps = [], onDelete}: {bot: Bot; preview: string; current: boolean; mark?: BotMark; running?: boolean; actions: BotActions; disabled: boolean; reorder?: Reorder; apps?: RailApp[]; onDelete: (bot: Bot, opener: HTMLElement | null) => void}) {
  const attention = !!mark;
  const [colleagues] = useColleagues(!!bot.shared);
  const simple = useSimpleMode();
  const [menu, setMenu] = useState<{left: number; top: number} | null>(null);
  const trigger = useRef<HTMLButtonElement>(null), box = useRef<HTMLDivElement>(null), focusLast = useRef(false);
  const hoverPrefetch = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const cancelPrefetch = () => { clearTimeout(hoverPrefetch.current); hoverPrefetch.current = undefined; };
  useEffect(() => cancelPrefetch, []);
  const close = (focus = false) => {setMenu(null); if (focus) trigger.current?.focus();};
  const state = bot.suspended ? 'Suspended' : mark ? mark.state : running ? 'Running' : 'Idle';
  const sharedBy = bot.shared ? 'Shared by ' + colleagueName(colleagues, bot.owner) : '';
  const entries: {label: string; action?: 'delete'; section?: 'routines' | 'skills'; move?: number}[] = [
    {label: bot.shared || bot.default || bot.kind ? 'View agent' : 'Edit agent'},
    ...(!bot.kind && !bot.suspended ? [{label: 'Routines', section: 'routines' as const}, {label: 'Skills', section: 'skills' as const}] : []),
    ...(reorder && reorder.index > 0 ? [{label: 'Move up', move: -1}] : []),
    ...(reorder && reorder.index < reorder.count - 1 ? [{label: 'Move down', move: 1}] : []),
    ...(!bot.shared && !bot.default && !bot.kind ? [{label: 'Delete agent…', action: 'delete' as const}] : []),
  ];
  const view = useRailView();
  useEffect(() => setMenu(null), [current, disabled, view, simple]);
  useLayoutEffect(() => {
    if (!menu) return;
    const items = box.current?.querySelectorAll<HTMLElement>('[role="menuitem"]');
    items?.[focusLast.current ? items.length - 1 : 0]?.focus();
    const bounds = box.current!.getBoundingClientRect();
    const left = Math.max(8, Math.min(menu.left, innerWidth - bounds.width - 8));
    const top = Math.max(8, Math.min(menu.top, innerHeight - bounds.height - 8));
    if (left !== menu.left || top !== menu.top) setMenu({left, top});
    const outside = (event: PointerEvent) => {if (!box.current?.contains(event.target as Node) && !trigger.current?.contains(event.target as Node)) close();};
    const hide = (event: Event) => {if (event.type !== 'scroll' || !box.current?.contains(event.target as Node)) close();};
    document.addEventListener('pointerdown', outside, true);
    window.addEventListener('resize', hide);
    window.addEventListener('scroll', hide, true);
    return () => {document.removeEventListener('pointerdown', outside, true); window.removeEventListener('resize', hide); window.removeEventListener('scroll', hide, true);};
  }, [menu]);
  const open = (last = false) => {
    focusLast.current = last;
    if (disabled) return;
    if (menu) {close(true); return;}
    const bounds = trigger.current!.getBoundingClientRect();
    setMenu({left: Math.max(8, Math.min(bounds.right - 192, innerWidth - 200)), top: Math.max(8, Math.min(bounds.bottom + 4, innerHeight - entries.length * 44 - 16))});
  };
  const edit = (index: number) => {
    const entry = entries[index];
    close();
    if (trigger.current?.closest('dialog[open]')) document.getElementById('close-navigation')?.click();
    if (entry.action === 'delete') {
      onDelete(bot, trigger.current);
      return;
    }
    if (entry.section) {
      if (!current) actions.choose(bot.id);
      window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: bot.id, section: entry.section, opener: trigger.current}}));
      return;
    }
    window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {bot: bot.id, opener: trigger.current}}));
  };
  return <li className="bot-rail-row" data-current={current} data-accent={accentOf(bot.id)} {...reorder?.row}>
    <button type="button" className={'bot-item' + (current ? ' active' : '')} data-bot={bot.id} data-rail-tooltip={bot.name + (mark ? ' · ' + mark.note : '') + (apps.length ? ` · ${apps.length} app${apps.length === 1 ? '' : 's'}` : '')}
      disabled={disabled || !!bot.suspended} aria-label={bot.name + (mark ? ' · ' + mark.note : '')} aria-describedby={`bot-state-${bot.id}`} aria-pressed={current}
      onPointerEnter={event => {
        if (event.pointerType !== 'mouse' || current || disabled || bot.suspended || !actions.prefetch) return;
        cancelPrefetch();
        hoverPrefetch.current = setTimeout(() => { hoverPrefetch.current = undefined; actions.prefetch?.(bot.id); }, 50);
      }}
      onPointerDown={() => {
        if (current || disabled || bot.suspended || !actions.prefetch) return;
        cancelPrefetch();
        actions.prefetch(bot.id);
      }}
      onPointerLeave={cancelPrefetch}
      onClick={() => { cancelPrefetch(); actions.choose(bot.id); }}>
      <span className="bot-avatar-shell" aria-hidden="true"><Avatar bot={bot}/><span className={'bot-state-dot ' + (attention ? 'attention' : running ? 'running' : 'idle')}/>{attention && <span className="bot-attention-dot">!</span>}</span>
      <span className="bot-text"><span className="bot-name"><span className="bot-title">{bot.name}</span>{bot.kind ? <span className="bot-tag">{assistant(bot.kind, 'tag')}</span>
        : (bot.shared || bot.suspended || bot.default) && <span className={'bot-tag' + (bot.default ? ' bot-default-tag' : '')}
          title={bot.default && !bot.suspended && !bot.shared ? 'Default agent' : undefined}>{bot.suspended ? 'Suspended' : bot.shared ? sharedBy
            : <><span aria-hidden="true">★</span><span className="visually-hidden">Default</span></>}</span>}</span><span className="bot-preview">{preview}</span></span>
      <span id={`bot-state-${bot.id}`} className="visually-hidden">{state}{sharedBy && ` · ${sharedBy}`}</span>
    </button>
    <BotApps bot={bot} apps={apps}/>
    <button ref={trigger} type="button" className="quiet bot-row-actions" aria-label={`Actions for ${bot.name}`} aria-haspopup="menu" aria-expanded={!!menu} aria-controls={`bot-menu-${bot.id}`} disabled={disabled}
      onClick={event => {event.stopPropagation(); open();}} onKeyDown={event => {if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {event.preventDefault(); open(event.key === 'ArrowUp');}}}>⋯</button>
    {menu && !disabled && createPortal(<div ref={box} id={`bot-menu-${bot.id}`} className="bot-row-menu" role="menu" aria-label={`Actions for ${bot.name}`} style={menu}
      onClick={event => event.stopPropagation()} onKeyDown={event => {
        const items = [...box.current!.querySelectorAll<HTMLElement>('[role="menuitem"]')], index = items.indexOf(document.activeElement as HTMLElement);
        if (event.key === 'ArrowDown') items[(index + 1) % items.length].focus();
        else if (event.key === 'ArrowUp') items[(index - 1 + items.length) % items.length].focus();
        else if (event.key === 'Home') items[0].focus();
        else if (event.key === 'End') items.at(-1)!.focus();
        else if (event.key === 'Escape') close(true);
        else if (event.key === 'Tab') {close(true); return;}
        else return;
        event.preventDefault(); event.stopPropagation();
      }}>{entries.map(({label, action, move}, index) => <button type="button" role="menuitem" tabIndex={-1} className={'quiet' + (action === 'delete' ? ' danger' : '')} key={label}
        onClick={() => {if (move && reorder) {close(); reorder.by(move);} else edit(index);}}>{label}</button>)}</div>, trigger.current?.closest('dialog[open]') || document.body)}
  </li>;
}
// ADR 0316: the spend limits that Edit agent offers for each background job, in US dollars; the first is the default.
const JOB_SPEND_DOLLARS = [1, 0.5, 2, 5, 10, 20];
const dollars = (micros: number) => '$' + (micros / 1e6).toFixed(micros % 1e6 ? 2 : 0);
function JobSpendField({value, change, disabled}: {value: number | null; change: (value: number | null) => void; disabled: boolean}) {
  const [standard, ...others] = JOB_SPEND_DOLLARS.map(amount => amount * 1e6);
  const kept = value !== null && !others.includes(value) ? [value] : [];
  return <label>Spend limit for each background job<select value={value ?? ''} disabled={disabled}
    title="A background job stops near this estimated model cost and reports what it did. It applies from the next job. A model with no price has no spend limit."
    onChange={event => change(event.target.value ? Number(event.target.value) : null)}>
    <option value="">{dollars(standard)} (default)</option>
    {[...others, ...kept].sort((a, b) => a - b).map(micros => <option key={micros} value={micros}>{dollars(micros)}</option>)}
  </select></label>;
}
function BotRow({bot, actions, disabled, intent, taken = []}: {bot: Bot; actions: BotActions; disabled: boolean; intent?: BotIntent | null; taken?: string[]}) {
  const mutation = useMutation(), deletion = useMutation();
  // The names of the member's other own agents, so a rename to one of them says so before it is sent.
  const [nameTaken, setNameTaken] = useState('');
  const [colleagues] = useColleagues(!bot.default);
  const [saved, setSaved] = useState(false), [saveError, setSaveError] = useState(''), [saving, setSaving] = useState(false), [modelError, setModelError] = useState('');
  // Every change in Edit agent goes into one draft; the Save bar shows while it differs from the agent.
  const [draftName, setDraftName] = useState(bot.name), [draftInstructions, setDraftInstructions] = useState(bot.instructions || '');
  const [draftIcon, setDraftIcon] = useState(bot.icon || ''), [draftBrowser, setDraftBrowser] = useState(bot.own_browser === true);
  const [draftSpend, setDraftSpend] = useState<number | null>(bot.job_spend_micros ?? null);
  const [draftModel, setDraftModel] = useState<ModelDraft>({});
  const [showTemplateDiff, setShowTemplateDiff] = useState(false);
  // ADR 0317: the member's saved choice, null until it is read.
  const [memory, setMemory] = useState<boolean | null>(null), [draftMemory, setDraftMemory] = useState(false);
  const [memoryUnread, setMemoryUnread] = useState(false);
  const remembers = !!actions.memoryCapture && !bot.kind && (!bot.tools || bot.tools.includes('memory'));
  useEffect(() => {
    let shown = true;
    setMemory(null); setDraftMemory(false); setMemoryUnread(false);
    if (remembers) actions.memoryCapture!(bot.id).then(on => {if (shown) {setMemory(on); setDraftMemory(on);}}, () => {if (shown) setMemoryUnread(true);});
    return () => {shown = false;};
  }, [bot.id, remembers]);
  // What the last save sent, until the agent list confirms it; a slow list must not show the saved draft as unsaved.
  const [sent, setSent] = useState<{name: string; instructions: string; icon: string; browser: boolean; spend: number | null} | null>(null);
  const base = sent ?? {name: bot.name, instructions: bot.instructions || '', icon: bot.icon || '', browser: bot.own_browser === true,
    spend: bot.job_spend_micros ?? null};
  const offline = useServiceUnavailable();
  const busy = disabled || mutation.busy || deletion.busy || saving;
  const discard = () => {setDraftName(bot.name); setDraftInstructions(bot.instructions || ''); setDraftIcon(bot.icon || '');
    setDraftBrowser(bot.own_browser === true); setDraftSpend(bot.job_spend_micros ?? null); setDraftModel({}); setDraftMemory(memory === true); setSent(null); setNameTaken(''); setSaveError(''); setModelError(''); setShowTemplateDiff(false);};
  useEffect(discard, [bot.id, bot.name, bot.instructions, bot.icon, bot.own_browser, bot.job_spend_micros]);
  const identityChanged = draftName !== base.name || draftInstructions !== base.instructions || draftIcon !== base.icon;
  const browserChanged = draftBrowser !== base.browser, spendChanged = draftSpend !== base.spend;
  const memoryChanged = memory !== null && draftMemory !== memory;
  const dirty = identityChanged || browserChanged || spendChanged || memoryChanged || modelDraftChanged(bot.id, draftModel);
  const edit = (change: () => void) => {setSaved(false); setSaveError(''); setModelError(''); change();};
  const save = async () => {
    if (identityChanged && taken.includes(draftName.trim().toLowerCase())) { setNameTaken(`You already have an agent named ${draftName.trim()}. Choose another name.`); return; }
    setSaveError(''); setModelError(''); setSaving(true);
    try {
      // The model first: a refused model returns to the saved one and nothing else is sent, so the rest of the draft waits.
      try { await saveModelDraft(bot.id, draftModel); }
      catch (error) { setDraftModel({}); setModelError(error instanceof Error ? error.message : 'The model was not changed.'); return; }
      setDraftModel({});
      if (identityChanged) await actions.mutate('bot_update', {bot: bot.id, name: draftName, instructions: draftInstructions, icon: draftIcon});
      if (browserChanged) await actions.mutate('bot_own_browser', {bot: bot.id, on: draftBrowser});
      if (spendChanged) await actions.mutate('bot_job_spend', {bot: bot.id, micros: draftSpend});
      if (memoryChanged) {const on = await actions.memoryCapture!(bot.id, draftMemory); setMemory(on); setDraftMemory(on);}
      setSent({name: draftName, instructions: draftInstructions, icon: draftIcon, browser: draftBrowser, spend: draftSpend});
      setSaved(true);
    } catch { setSaveError('The change could not be confirmed. Refresh before trying again.'); }
    finally { setSaving(false); }
  };
  if (bot.kind) return <li className="chat-bot"><div className="bot-details-heading"><Avatar bot={bot}/><div><h3>{bot.name}</h3>
    <span className="muted small">Built-in assistant</span></div></div>
    {bot.kind === 'admin_assistant' ? <AdminAboutDetails/> : <section className="bot-edit-section" aria-label="About this assistant">
      <p className="instructions">{assistant(bot.kind, 'about')}</p>
      <p className="muted small">The platform sets its name, instructions, and tools. It uses the company model. It has no browser, no web access, and no terminal. You cannot rename, share, or delete it.</p>
    </section>}
    <ConfirmButton key={intent?.action === 'reset' ? intent.sequence : 'reset'} initiallyOpen={intent?.action === 'reset'} label="New conversation" confirm="Start new conversation" cancel="Keep conversation" disabled={busy || offline || !!bot.suspended}
      question={`Start a new conversation with ${bot.name}? The current one is kept for your records.`}
      onConfirm={() => void mutation.run(() => actions.reset(bot.id))}/>
    {mutation.error && <p role="alert">{mutation.error}</p>}
  </li>;
  const editable = !bot.shared && !bot.default;
  const matchedTemplate = editable ? templateByName(bot.name) : undefined;
  const latestTemplateInstructions = matchedTemplate ? templateInstructions(matchedTemplate) : '';
  const templateUpdated = Boolean(matchedTemplate && (bot.instructions || '') !== latestTemplateInstructions);
  const templateDiff = showTemplateDiff && templateUpdated ? diffLines(bot.instructions || '', latestTemplateInstructions) : [];
  return <li className="chat-bot bot-edit-pane">
    <div className="bot-details-heading">
      {editable ? <IconMenu bot={bot} icon={draftIcon} disabled={busy} change={icon => edit(() => setDraftIcon(icon))}/> : <Avatar bot={bot}/>}
      {editable ? <input className="bot-name-input" aria-label="Agent name" required maxLength={80} value={draftName} disabled={busy}
          onChange={event => edit(() => {setNameTaken(''); setDraftName(event.target.value);})}/>
        : <div><h3>{bot.name}</h3><span className="muted small">{bot.default ? 'Default agent' : 'Shared with you'}</span>
          {bot.shared && <span className="muted small"> · Shared by {colleagueName(colleagues, bot.owner)}</span>}</div>}
    </div>
    {nameTaken && <p className="small" role="alert">{nameTaken}</p>}
    <section className="bot-edit-section" aria-labelledby={'bot-instructions-' + bot.id}>
      <h4 id={'bot-instructions-' + bot.id}>Instructions</h4>
      {editable ? <><textarea aria-label="Agent instructions" rows={5} maxLength={8192} value={draftInstructions} disabled={busy}
          onChange={event => edit(() => setDraftInstructions(event.target.value))}/>
        <p className="muted small">Used from the agent's next turn.</p>
        {templateUpdated && matchedTemplate && <>
          <button type="button" className="quiet small bot-template-diff-trigger" disabled={busy}
            aria-expanded={showTemplateDiff} onClick={() => setShowTemplateDiff(open => !open)}>Compare with template</button>
          {showTemplateDiff && <div className="diff-preview template-diff-preview" role="region" aria-label={`Template changes for ${matchedTemplate.name}`}>
            <div className="diff-head"><span>Your instructions → {matchedTemplate.name} template</span>
              <button type="button" className="quiet small" onClick={() => setShowTemplateDiff(false)}>Close</button></div>
            {!hasDiff(templateDiff) ? <p className="muted small">No line differences.</p>
              : <div className="diff-lines" tabIndex={0}>{templateDiff.map((line, index) =>
                <div key={index} className={`diff-line ${line.kind}`}>{line.kind === 'add' ? '+ ' : line.kind === 'remove' ? '− ' : line.kind === 'same' ? '  ' : ''}{line.text}</div>)}</div>}
            <p className="muted small">Loading the template updates your draft instructions only. Save agent to keep them; your conversations stay unchanged.</p>
            <div className="diff-actions">
              <button type="button" className="small" disabled={busy} onClick={() => {
                edit(() => setDraftInstructions(latestTemplateInstructions));
                setShowTemplateDiff(false);
              }}>Load template into draft</button>
              <button type="button" className="secondary small" onClick={() => setShowTemplateDiff(false)}>Close</button>
            </div>
          </div>}
        </>}</>
        : <p className="instructions">{bot.instructions || (bot.default ? "The platform's own instructions." : 'No instructions.')}</p>}
    </section>
    <section className="bot-edit-section" aria-labelledby={'bot-model-' + bot.id}>
      <h4 id={'bot-model-' + bot.id}>Model</h4>
      <BotModelField bot={bot.id} draft={draftModel} change={next => edit(() => setDraftModel(next))} disabled={busy}/>
      {!bot.shared && <div className="bot-job-spend"><JobSpendField value={draftSpend} change={next => edit(() => setDraftSpend(next))} disabled={busy}/></div>}
      {modelError && <p role="alert">{modelError}</p>}
    </section>
    {!bot.shared && <section className="bot-edit-section bot-switch-field bot-browser-field" aria-labelledby={'bot-browser-' + bot.id}>
      <h4 id={'bot-browser-' + bot.id}>Browser</h4>
      <label className="check"><input type="checkbox" aria-describedby={'bot-browser-about-' + bot.id} checked={draftBrowser} disabled={busy}
        onChange={event => {const on = event.currentTarget.checked; edit(() => setDraftBrowser(on));}}/> Give this agent its own browser</label>
      <details className="small"><summary className="muted" id={'bot-browser-about-' + bot.id}>Does not wait for your other agents; no saved sign-ins.</summary>
        <p className="muted small">The agent browses in a hidden browser of its own. That browser does not have the sign-ins of your browser.
          Watch agent does not show its pages.
          While you have the computer open, the agent uses your browser as before.</p></details>
    </section>}
    {remembers && <section className="bot-edit-section bot-switch-field bot-memory-field" aria-labelledby={'bot-memory-' + bot.id}>
      <h4 id={'bot-memory-' + bot.id}>Memory</h4>
      <label className="check" title="Reads your messages every 4 turns and saves lasting facts to this agent's notes. Off while notes are shared with a room.">
        <input type="checkbox" checked={draftMemory} disabled={busy || memory === null}
          onChange={event => {const on = event.currentTarget.checked; edit(() => setDraftMemory(on));}}/> Save lasting facts from my messages</label>
      {memoryUnread && <p className="small" role="alert">Could not read this setting. Reopen the agent to try again.</p>}
    </section>}
    {editable && <section className="bot-edit-section" aria-labelledby={'bot-sharing-' + bot.id}>
      <h4 id={'bot-sharing-' + bot.id}>Sharing</h4>
      {!bot.shares?.length && <p className="muted small">Not shared.</p>}
      {bot.shares?.map(recipient => <span className="muted bot-recipient" key={recipient}>Shared with {colleagueName(colleagues, recipient)} <button className="secondary" type="button" disabled={busy} aria-label={'Stop sharing ' + bot.name + ' with ' + colleagueName(colleagues, recipient)}
        onClick={() => void mutation.run(() => actions.mutate('bot_unshare', {bot: bot.id, subject: recipient}))}>Stop sharing</button></span>)}
      <SharePicker bot={bot} busy={busy} share={subject => mutation.run(() => actions.mutate('bot_share', {bot: bot.id, subject}))}/>
    </section>}
    {!bot.suspended && <section className="bot-edit-section bot-conversation-section" aria-labelledby={'bot-conversation-' + bot.id}>
      <h4 id={'bot-conversation-' + bot.id}>Conversation</h4>
      <p className="muted small">Start fresh without deleting history. The current thread moves to Past conversations, where you can reopen it.</p>
      <div className="bot-conversation-actions">
        <ConfirmButton key={intent?.action === 'reset' ? intent.sequence : 'reset'} initiallyOpen={intent?.action === 'reset'}
          label="New conversation" confirm="Start new conversation" cancel="Keep conversation" disabled={busy || offline}
          question={`Start a new conversation with ${bot.name}? The agent starts fresh. This conversation moves to the agent's Past conversations, where you can reopen it.`}
          onConfirm={() => void mutation.run(() => actions.reset(bot.id))}/>
        <button type="button" className="secondary" disabled={busy}
          onClick={() => window.dispatchEvent(new CustomEvent(PAST_EVENT, {detail: {bot: bot.id, name: bot.name}}))}>
          Past conversations…
        </button>
      </div>
    </section>}
    {editable && <details className="bot-danger-zone">
      <summary>Delete agent</summary>
      <p className="muted small">Stops this agent’s routines. Past conversations remain in history.</p>
      <ConfirmButton modal
        label={deletion.busy ? 'Deleting…' : 'Delete agent'} className="danger" danger confirm="Delete agent" cancel="Keep agent"
        heading={`Delete ${bot.name}?`}
        disabled={busy || !!deletion.error} question="This stops its routines and removes it from your agent list. Past conversations remain in history. This cannot be undone."
        onConfirm={() => void deletion.run(() => actions.mutate('bot_delete', {bot: bot.id}))}/>
      {deletion.error && <p role="alert">{deletion.error}</p>}
    </details>}
    {mutation.error && <p role="alert">{mutation.error}</p>}
    {saveError && <p role="alert">{saveError}</p>}
    {(dirty || saved || saving) && <div className="bot-save-bar" role="group" aria-label="Unsaved changes">
      {saving ? <span className="muted small" role="status">Saving…</span> : dirty ? <><span className="muted small"><span className="bot-save-dot" aria-hidden="true"/>Unsaved changes</span>
        <button className="secondary" type="button" disabled={busy} onClick={() => {setSaved(false); discard();}}>Discard</button>
        <button type="button" disabled={busy || (editable && !draftName.trim())} onClick={() => void save()}>Save agent</button></>
        : <span className="muted small" role="status">Saved</span>}
    </div>}
  </li>;
}
function BotEditor({actions, disabled}: {actions: BotActions; disabled: boolean}) {
  const [name, setName] = useState(''), [instructions, setInstructions] = useState(''), [icon, setIcon] = useState('');
  const [selectedTemplate, setSelectedTemplate] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null), mutation = useMutation();
  const busy = disabled || mutation.busy;
  // GUI sweep: a new bot is confirmed and opened, and may get its model
  // here when the member's groups allow more than one.
  const picker = useModelPicker(), [model, setModel] = useState(''), [added, setAdded] = useState('');
  const newPicker = picker ? {...picker, choices: picker.choices.filter(isNewPickAllowed)} : null;
  const choices = newPicker && newPicker.choices.length > 1 ? newPicker : null;
  async function create() {
    let id = null as string | null;
    let label = name.trim();
    if (!await mutation.run(async () => {
      const created = await actions.mutate('bot_create', {name, instructions, ...(icon ? {icon} : {})}) as {id?: unknown; name?: unknown} | null;
      if (typeof created?.id === 'string') id = created.id;
      // A name another agent has gets a number, so say the name that was saved.
      if (typeof created?.name === 'string') label = created.name;
    })) return;
    let note = `${label} was added.`;
    if (id && selectedTemplate && actions.seedTemplateRoutines) {
      const chosen = templateByName(selectedTemplate);
      const routines = chosen ? templateRoutines(chosen) : [];
      if (routines.length > 0) {
        try {
          const seeded = await actions.seedTemplateRoutines(id, routines);
          if (seeded < routines.length) note = `${label} was added; its starter routine could not be created.`;
        } catch {
          note = `${label} was added; its starter routine could not be created.`;
        }
      }
    }
    if (id && choices && model && model !== choices.default) {
      try { await setBotModel(id, model, choices.default); }
      catch { note = `${label} was added; its model could not be set, so it uses the default. Change it in Edit agent.`; }
    }
    setName(''); setInstructions(''); setIcon(''); setModel(''); setSelectedTemplate(null); setAdded(note);
    if (id) { actions.choose(id); window.dispatchEvent(new CustomEvent('platform:close-drawer')); }
  }
  return <><section id="bot-templates" aria-label="Agent templates">
    <span className="create-agent-pane-heading">Templates</span>
    <p className="muted small create-agent-pane-intro">Start from a template, or write your own on the right. A template agent gets the skills it uses that your company offers.</p>
    <div className="template-grid">{SHOWN_TEMPLATES.map((template, index) =>
    <button type="button" className={'template' + (selectedTemplate === template.name ? ' is-selected' : '')} key={template.name} data-autofocus={index === 0 ? '' : undefined} disabled={busy} onClick={() => {setSelectedTemplate(template.name); setName(template.name); setInstructions(templateInstructions(template)); setIcon(template.icon); input.current?.focus();}}>
      <Avatar bot={{...template, id: template.name}}/><span>{template.name}<small>{templateBlurb(template)}</small>
        {templateSkills(template).length > 0 && <small className="template-skills">Uses: {templateSkills(template).join(', ')}</small>}
        {templateRoutines(template).length > 0 && <small className="template-routines">{templateRoutines(template).length === 1 ? 'Starter routine (paused)' : 'Starter routines (paused)'}: {templateRoutines(template).map(routine => routine.name).join(', ')}</small>}
</span>
    </button>)}</div></section>
    <form id="bot-form" className="inline-form" onSubmit={e => {e.preventDefault(); void create();}}>
      <div className="bot-form-field">
        <label htmlFor="bot-name">Agent name</label>
        <input ref={input} id="bot-name" name="name" aria-label="Agent name" maxLength={80} placeholder="For example, Research helper" required value={name} disabled={busy} onChange={e => {setAdded(''); setName(e.target.value);}}/>
      </div>
      <div className="bot-form-field">
        <label htmlFor="bot-instructions">Description / instructions</label>
        <textarea id="bot-instructions" name="instructions" aria-label="Agent instructions" rows={4} maxLength={8192} placeholder="Describe what this agent should do" value={instructions} disabled={busy} onChange={e => setInstructions(e.target.value)}/>
        <p className="muted small bot-form-hint">These instructions are included in the agent’s prompt on each turn. You can view and edit them later.</p>
      </div>
      {choices && <div className="bot-model-field"><span className="muted small">Model</span>
        <ModelSelect picker={choices} value={model || choices.default} disabled={busy}
          ariaLabel="Model for the new agent" onChange={setModel}/></div>}
      {choices && <ModelDetails choice={choices.choices.find(choice => choice.key === (model || choices.default))}/>}
      {instructions === TEMPLATES.find(template => template.name === 'Data Scientist')?.instructions && <aside className="muted small create-agent-size-note" aria-label="Data Scientist computer">
        {/* docs/editions.md: an extension's slot text can replace this help. */}
        <p>{slotText('agents.size-help', 'Suggested computer: Large · 16 GB memory, 8 processors. All your agents share this computer.')}</p>
        {actions.computerSetup && <p>Current computer: {actions.computerSetup.size}.</p>}
        {actions.computerSetup?.setup_url ? <a href={actions.computerSetup.setup_url}>Review Large computer in People</a>
          : <p>Ask a company administrator to choose Large for you in Admin → People.</p>}
        <p>Save size in People to confirm. The change applies at the next cold start; open windows and unsaved work are lost then, and files are kept.</p>
      </aside>}
      <div className="bot-form-field">
        <span className="bot-form-label">Icon</span>
        <IconPicker value={icon} change={setIcon} label="Icon" disabled={busy}/>
      </div>
      <div className="bot-form-actions">
        <button id="bot-create" className="create-agent-submit" disabled={busy}>Add agent</button>
        {added && <p className="muted small" role="status">{added}</p>}
        {mutation.error && <p role="alert">{mutation.error}</p>}
      </div>
    </form></>;
}
export function mountBots(actions: BotActions) {
  const rail = document.getElementById('bot-list');
  const search = document.getElementById('bot-search')?.parentElement;
  const searchAction = document.getElementById('bot-search-action');
  const roomSearchAction = document.getElementById('room-search-action');
  // ADR 0204: the results of a conversation search, under the search box.
  const searchResults = document.getElementById('conversation-search');
  const editor = document.getElementById('bot-editor') || document.getElementById('bot-form');
  const editorHost = document.createElement('div'); editorHost.id = 'bot-editor';
  if (editor && editor.id !== 'bot-editor') {document.getElementById('bot-templates')?.remove(); editor.replaceWith(editorHost);}
  const editorTarget = editor?.id === 'bot-editor' ? editor : editor ? editorHost : null;
  const avatar = document.getElementById('chat-bot-avatar'), editPane = document.getElementById('chat-bot-edit');
  for (const target of [rail, search, searchResults, editorTarget, avatar, editPane]) target?.replaceChildren();
  const root = createRoot(document.createElement('div'), CONTENT_FREE_ROOT);
  function Bots({state}: {state: State}) {
    const [filter, setFilter] = useState(''), [editId, setEditId] = useState<string | null>(null);
    const [searchOpen, setSearchOpen] = useState(false);
    const [activeIndex, setActiveIndex] = useState(-1);
    const [roomItems, setRoomItems] = useState<{id: string; name: string; meta: string; attention: boolean}[]>([]);
    const conversationSearch = useConversationSearch();
    const dialogRef = useRef<HTMLDialogElement>(null);
    const searchButton = useRef<HTMLButtonElement>(null), roomSearchButton = useRef<HTMLButtonElement>(null), searchInput = useRef<HTMLInputElement>(null);
    const [intent, setIntent] = useState<BotIntent | null>(null);
    const [deleteTarget, setDeleteTarget] = useState<{id: string; opener: HTMLElement | null} | null>(null);
    const railDeletion = useMutation();
    const sequence = useRef(0), view = useRailView(), phone = usePhone();
    // The status pills read the apps; the rail shows their copy.
    const runningApps = useRunningApps();
    const roomsView = view === 'rooms' && !!document.getElementById('room-rail');
    const roomSearch = roomsView && !phone;
    const collapsible = Boolean(searchAction || roomSearchAction);
    const expandedSearch = !collapsible || searchOpen || !!filter;
    useLayoutEffect(() => {
      if (!collapsible && search) search.dataset.searchOpen = String(expandedSearch);
    }, [collapsible, expandedSearch]);
    useLayoutEffect(() => {
      if (!collapsible) return;
      const dialog = dialogRef.current;
      if (!dialog) return;
      if (searchOpen) {
        if (!dialog.open) dialog.showModal();
        requestAnimationFrame(() => searchInput.current?.focus());
      } else if (dialog.open) {
        dialog.close();
      }
    }, [collapsible, searchOpen]);
    useEffect(() => {
      if (!collapsible || !searchOpen || !roomSearch) return;
      const readRooms = () => {
        const nodes = [...document.querySelectorAll<HTMLButtonElement>('#room-list button[data-room]')];
        setRoomItems(nodes.map(btn => ({
          id: btn.dataset.room || '',
          name: btn.querySelector('.bot-title')?.textContent?.trim() || 'Room',
          meta: btn.querySelector('.bot-preview')?.textContent?.trim() || '',
          attention: Boolean(btn.querySelector('.bot-attention-dot')),
        })).filter(item => item.id));
      };
      readRooms();
      const roomList = document.getElementById('room-list');
      if (!roomList) return;
      const observer = new MutationObserver(readRooms);
      observer.observe(roomList, {childList: true, subtree: true, characterData: true});
      return () => observer.disconnect();
    }, [collapsible, searchOpen, roomSearch]);
    const closeMobileNav = () => {
      const mobileNav = document.getElementById('mobile-navigation') as HTMLDialogElement | null;
      if (mobileNav?.open) mobileNav.close();
    };
    const openSearch = () => {
      setActiveIndex(-1);
      setSearchOpen(true);
    };
    const closeSearch = (restoreFocus = true) => {
      clearSearch();
      setFilter('');
      setActiveIndex(-1);
      setSearchOpen(false);
      if (restoreFocus) requestAnimationFrame(() => (roomSearch ? roomSearchButton : searchButton).current?.focus());
    };
    const dismissSearch = () => {
      if (dialogRef.current?.open) dialogRef.current.close();
      clearSearch();
      setFilter('');
      setActiveIndex(-1);
      setSearchOpen(false);
      closeMobileNav();
    };
    const prevCurrentRef = useRef<string | null>(state.current);
    useEffect(() => {
      const edit = (event: Event) => {
        if (isNonBotView()) return;
        const {bot: id, action} = (event as CustomEvent)?.detail || {};
        setEditId(typeof id === 'string' ? id : null);
        setIntent(action === 'reset' ? {action, sequence: ++sequence.current} : null);
      };
      const resetEdit = () => { setEditId(null); setIntent(null); };
      const onHash = () => {
        const route = parseRoute(location.hash);
        if (route.drawer === 'agent-settings' && (route.section === 'routines' || route.section === 'skills')) {
          resetEdit();
        }
      };
      window.addEventListener('platform:bot-edit', edit);
      window.addEventListener('platform:agent-settings-closed', resetEdit);
      window.addEventListener('platform:bot-skills', resetEdit);
      window.addEventListener('hashchange', onHash);
      return () => {
        window.removeEventListener('platform:bot-edit', edit);
        window.removeEventListener('platform:agent-settings-closed', resetEdit);
        window.removeEventListener('platform:bot-skills', resetEdit);
        window.removeEventListener('hashchange', onHash);
      };
    }, []);
    useEffect(() => {
      const prev = prevCurrentRef.current;
      prevCurrentRef.current = state.current;
      if (prev !== null && prev !== state.current) { setEditId(null); setIntent(null); }
    }, [state.current]);
    // ADR 0083 amendment 2026-10-11: the status row's model pill names the shown bot's model.
    useEffect(() => setCurrentBot(state.current), [state.current]);
    // Accents follow the member's bot list; the header icon repeats the shown bot's accent.
    useEffect(() => {
      setAccentBots(state.bots.map(bot => bot.id));
    }, [state.bots]);
    useEffect(() => {
      if (!avatar) return;
      const currentBot = state.bots.find(item => item.id === state.current);
      avatar.classList.toggle('assistant-head-avatar', Boolean(currentBot?.kind));
      if (state.current && !currentBot?.kind) avatar.dataset.accent = accentOf(state.current); else delete avatar.dataset.accent;
    }, [state.current, state.bots]);
    // docs/editions.md: each `bot.state` entry's hook gives the agents that it marks; the open rail marks none.
    const marks = useSlot('bot.state').filter(entry => entry.hook)
      .map(entry => ({bots: entry.hook!(undefined) as ReadonlySet<string>, ...entry.data as BotMark}));
    const markOf = (id: string) => marks.find(mark => mark.bots.has(id));
    // ADR 0204: `/search <text>` fills this box and shows the same results.
    useEffect(() => {
      const show = (event: Event) => {
        const detail = (event as CustomEvent<{query?: unknown; run?: unknown}>).detail;
        const text = detail?.query;
        if (typeof text !== 'string') return;
        setFilter(text); setSearchOpen(true);
        if (detail?.run) void searchConversations(text).catch(() => {});
        requestAnimationFrame(() => searchInput.current?.focus());
      };
      window.addEventListener('platform:conversation-search', show);
      return () => window.removeEventListener('platform:conversation-search', show);
    }, []);
    const checkedFilter = checkQuery(filter);
    const searchable = 'query' in checkedFilter, filterQuery = 'query' in checkedFilter ? checkedFilter.query : '';
    const searchFor = () => { if (searchable) void searchConversations(filter).catch(() => {}); };
    const query = filter.trim().toLowerCase();
    // The rail search also filters the rooms list (GUI sweep).
    useEffect(() => { window.dispatchEvent(new CustomEvent('platform:rail-filter', {detail: {query}})); }, [query]);
    const previewOf = (bot: Bot) => state.previews[bot.id] || (bot.kind ? assistant(bot.kind, 'about') : bot.instructions
      || (bot.default ? "The platform's own instructions." : 'No conversation yet.'));
    const botOrder = useBotOrder();
    const ordered = useMemo(() => railOrder(state.bots, botOrder.order), [state.bots, botOrder.order]);
    const matching = useMemo(
      () => ordered.filter(bot => !query || (bot.name + ' ' + previewOf(bot)).toLowerCase().includes(query)),
      [ordered, query, state.previews],
    );
    const matchingRooms = useMemo(
      () => roomItems.filter(room => !query || (room.name + ' ' + room.meta).toLowerCase().includes(query)),
      [roomItems, query],
    );
    const activeCount = roomSearch ? matchingRooms.length : matching.length;
    const selectRoom = (roomId: string) => {
      dismissSearch();
      window.dispatchEvent(new CustomEvent('platform:open-room', {detail: {room: roomId}}));
    };
    const selectBot = (botId: string) => {
      dismissSearch();
      actions.choose(botId);
    };
    // The member places their bots by drag and drop, or with Move up and Move down in a bot's menu.
    // A filtered list is not reordered, because a move among some bots has no clear place among the others.
    const [dragging, setDragging] = useState<string | null>(null), [drop, setDrop] = useState<{id: string; after: boolean} | null>(null);
    const [moved, setMoved] = useState('');
    const shown = ordered.map(bot => bot.id);
    const place = (id: string, to: number) => {
      const name = state.bots.find(bot => bot.id === id)?.name || 'Bot';
      void moveBot(shown, id, to).then(saved => {
        if (saved) setMoved(`${name} moved to position ${to + 1} of ${shown.length}.`);
        // The moved row keeps keyboard focus on its menu button.
        requestAnimationFrame(() => document.querySelector<HTMLElement>(`#bot-list [aria-controls="bot-menu-${id}"]`)?.focus());
      });
    };
    const reorder = (bot: Bot): Reorder | undefined => {
      const index = shown.indexOf(bot.id);
      if (query || state.disabled || bot.kind || index < 0) return undefined;
      const end = () => {setDragging(null); setDrop(null);};
      return {index, count: shown.length, by: delta => place(bot.id, index + delta), row: {
        draggable: true, 'data-dragging': dragging === bot.id ? 'true' : undefined,
        'data-drop': drop?.id === bot.id ? (drop.after ? 'after' : 'before') : undefined,
        onDragStart: event => {event.dataTransfer.effectAllowed = 'move'; event.dataTransfer.setData('text/plain', bot.name); setDragging(bot.id);},
        onDragOver: event => {
          if (!dragging || dragging === bot.id) return;
          event.preventDefault(); event.dataTransfer.dropEffect = 'move';
          const bounds = event.currentTarget.getBoundingClientRect(), after = event.clientY > bounds.top + bounds.height / 2;
          if (drop?.id !== bot.id || drop.after !== after) setDrop({id: bot.id, after});
        },
        onDragLeave: event => {if (!event.currentTarget.contains(event.relatedTarget as Node)) setDrop(current => current?.id === bot.id ? null : current);},
        onDrop: event => {
          event.preventDefault();
          if (dragging && drop && dragging !== drop.id) place(dragging, shown.filter(id => id !== dragging).indexOf(drop.id) + (drop.after ? 1 : 0));
          end();
        },
        onDragEnd: end}};
    };
    const deleteBot = deleteTarget ? state.bots.find(bot => bot.id === deleteTarget.id) ?? null : null;
    useEffect(() => {
      if (deleteTarget && !deleteBot) {
        setDeleteTarget(null);
        railDeletion.clearError();
      }
    }, [deleteTarget, deleteBot]);
    const openDelete = (bot: Bot, opener: HTMLElement | null) => {
      railDeletion.clearError();
      setDeleteTarget({id: bot.id, opener});
    };
    const cancelDelete = () => {
      const opener = deleteTarget?.opener;
      setDeleteTarget(null);
      railDeletion.clearError();
      requestAnimationFrame(() => {
        if (opener?.isConnected && opener.getClientRects().length > 0) {
          opener.focus();
          return;
        }
        const fallback = [...document.querySelectorAll<HTMLElement>('#open-navigation, #bot-list .bot-item.active, #bot-list .bot-item')]
          .find(el => el.getClientRects().length > 0);
        fallback?.focus();
      });
    };
    const confirmDelete = async () => {
      if (!deleteBot) return;
      const id = deleteBot.id;
      const ok = await railDeletion.run(() => actions.mutate('bot_delete', {bot: id}));
      if (ok) {
        setDeleteTarget(null);
        requestAnimationFrame(() => {
          if (!document.activeElement || document.activeElement === document.body) {
            document.querySelector<HTMLElement>('#bot-list .bot-item.active, #bot-list .bot-item')?.focus();
          }
        });
      }
    };
    const current = state.bots.find(bot => bot.id === state.current);
    const edited = editId === null ? current : state.bots.find(bot => bot.id === editId);
    // Each agent's running apps, from the member's own app list.
    const appsBy = new Map<string, RailApp[]>();
    for (const app of runningApps) if (app.bot) appsBy.set(app.bot, [...appsBy.get(app.bot) ?? [], app]);
    return <>
      {searchAction && createPortal(<button ref={searchButton} type="button" className="icon bot-search-toggle"
          aria-label="Search agents" title="Search agents" aria-haspopup="dialog"
          aria-expanded={searchOpen} aria-controls="rail-search-modal"
          disabled={state.disabled} onClick={openSearch}><NavIcon name="search"/></button>, searchAction)}
      {roomSearchAction && createPortal(<button ref={roomSearchButton} type="button" className="icon bot-search-toggle"
          aria-label="Search rooms" title="Search rooms" aria-haspopup="dialog"
          aria-expanded={searchOpen} aria-controls="rail-search-modal"
          disabled={state.disabled} onClick={openSearch}><NavIcon name="search"/></button>, roomSearchAction)}
      {collapsible ? createPortal(<dialog ref={dialogRef} id="rail-search-modal" className="morphing-search-dialog"
          aria-label={roomSearch ? 'Search rooms' : 'Search agents'}
          onCancel={event => {
            event.preventDefault();
            if (conversationSearch.status !== 'idle') { clearSearch(); setFilter(''); setActiveIndex(-1); }
            else closeSearch(true);
          }}
          onClick={event => { if (event.target === event.currentTarget) closeSearch(true); }}>
          <div className="morphing-search-surface">
            <div className="morphing-search-bar">
              <NavIcon name="search"/>
              <input ref={searchInput} id="bot-search" type="search"
                placeholder={roomSearch ? 'Find a room…' : 'Find an agent or conversations…'}
                aria-label="Search agents and rooms" autoComplete="off" disabled={state.disabled} value={filter}
                aria-describedby={roomSearch ? undefined : 'conversation-search-hint'} enterKeyHint="search"
                onChange={e => { setFilter(e.target.value); setActiveIndex(-1); if (!e.target.value.trim()) clearSearch(); }}
                onKeyDown={event => {
                  if (event.key === 'ArrowDown' && conversationSearch.status === 'idle' && activeCount > 0) {
                    event.preventDefault(); setActiveIndex(index => (index + 1) % activeCount); return;
                  }
                  if (event.key === 'ArrowUp' && conversationSearch.status === 'idle' && activeCount > 0) {
                    event.preventDefault(); setActiveIndex(index => (index <= 0 ? activeCount - 1 : index - 1)); return;
                  }
                  if (event.key === 'Enter') {
                    if (conversationSearch.status === 'idle' && activeIndex >= 0) {
                      event.preventDefault();
                      if (roomSearch) { const target = matchingRooms[activeIndex]; if (target) selectRoom(target.id); }
                      else { const target = matching[activeIndex]; if (target) selectBot(target.id); }
                      return;
                    }
                    if (!roomSearch) { event.preventDefault(); searchFor(); return; }
                    if (matchingRooms.length === 1) { event.preventDefault(); selectRoom(matchingRooms[0].id); return; }
                  }
                  if (event.key === 'Escape') {
                    event.preventDefault(); event.stopPropagation();
                    if (conversationSearch.status !== 'idle') { clearSearch(); setFilter(''); setActiveIndex(-1); }
                    else closeSearch(true);
                  }
                }}/>
              {filter && <button type="button" className="morphing-search-clear" aria-label="Clear search"
                onClick={() => { clearSearch(); setFilter(''); setActiveIndex(-1); searchInput.current?.focus(); }}>×</button>}
              <button type="button" className="morphing-search-close" aria-label="Close search" onClick={() => closeSearch(true)}>×</button>
              <span id="conversation-search-hint" className="visually-hidden">Filters your agents. Press Enter to search your conversations.</span>
            </div>
            <div className="morphing-search-body" onClick={event => {
              if ((event.target as Element).closest('.conversation-search-result')) dismissSearch();
            }}>
              {!roomSearch && conversationSearch.status !== 'idle' ? (
                <ConversationSearchResults onClear={() => { setFilter(''); setActiveIndex(-1); searchInput.current?.focus(); }}/>
              ) : roomSearch ? (
                <>
                  {matchingRooms.length > 0 && <ul className="morphing-search-list" role="listbox" aria-label="Rooms">
                    {matchingRooms.map((room, index) => <li key={room.id} role="option" aria-selected={index === activeIndex}>
                      <button type="button" className="morphing-search-item" data-active={index === activeIndex ? 'true' : undefined}
                        onMouseMove={() => { if (activeIndex !== index) setActiveIndex(index); }}
                        onClick={() => selectRoom(room.id)}>
                        <span className="morphing-search-avatar morphing-search-room-avatar" aria-hidden="true">{room.name.slice(0, 1).toUpperCase()}</span>
                        <span className="morphing-search-text">
                          <span className="morphing-search-title">{room.name}{room.attention ? ' · needs review' : ''}</span>
                          {room.meta && <span className="morphing-search-meta">{room.meta}</span>}
                        </span>
                      </button>
                    </li>)}
                  </ul>}
                  {!matchingRooms.length && <p className="muted small morphing-search-empty" role="status">
                    {query ? `No rooms match “${filter.trim()}”.` : 'No rooms yet.'}
                  </p>}
                </>
              ) : (
                <>
                  {matching.length > 0 && <ul className="morphing-search-list" role="listbox" aria-label="Agents">
                    {matching.map((bot, index) => <li key={bot.id} role="option" aria-selected={index === activeIndex}>
                      <button type="button" className="morphing-search-item" data-active={index === activeIndex ? 'true' : undefined}
                        onMouseMove={() => { if (activeIndex !== index) setActiveIndex(index); }}
                        onClick={() => selectBot(bot.id)}>
                        <span className="morphing-search-avatar" data-accent={accentOf(bot.id)} aria-hidden="true"><Icon icon={bot.icon} name={bot.name}/></span>
                        <span className="morphing-search-text">
                          <span className="morphing-search-title">{bot.name}</span>
                          <span className="morphing-search-meta">{previewOf(bot)}</span>
                        </span>
                      </button>
                    </li>)}
                  </ul>}
                  {query && !matching.length && <p className="muted small morphing-search-empty" role="status">No agents match “{filter.trim()}”.</p>}
                  {searchable && conversationSearch.query !== filterQuery && <div className="morphing-search-convo-action">
                    <button type="button" className="quiet" disabled={state.disabled} onClick={searchFor}>Search conversations for “{filter.trim()}”</button>
                  </div>}
                </>
              )}
            </div>
            <div className="morphing-search-footer" aria-hidden="true">
              <span><kbd>↑</kbd><kbd>↓</kbd> Navigate</span>
              <span><kbd>↵</kbd> {roomSearch ? 'Open room' : 'Search conversations'}</span>
              <span><kbd>Esc</kbd> Close</span>
            </div>
          </div>
        </dialog>, document.body) : <>
        {search && createPortal(<>
          <NavIcon name="search"/><input ref={searchInput} id="bot-search" type="search" hidden={!expandedSearch}
            placeholder={phone ? 'Search agents and rooms' : roomsView ? 'Find a room' : 'Find an agent'} aria-label="Search agents and rooms" autoComplete="off" disabled={state.disabled} value={filter}
            aria-describedby={roomSearch ? undefined : 'conversation-search-hint'} enterKeyHint="search"
            onChange={e => { setFilter(e.target.value); if (!e.target.value.trim()) clearSearch(); }}
            onKeyDown={event => {
              if (event.key === 'Enter' && !roomSearch) { event.preventDefault(); searchFor(); return; }
              if (event.key === 'Escape' && conversationSearch.status !== 'idle') { event.preventDefault(); event.stopPropagation(); clearSearch(); setFilter(''); return; }
            }}/>
          <span id="conversation-search-hint" className="visually-hidden">Filters your agents. Press Enter to search your conversations.</span></>, search)}
        {searchResults && createPortal(<ConversationSearchResults onClear={() => { setFilter(''); searchInput.current?.focus(); }}/>, searchResults)}
      </>}
      {rail && createPortal(<>{matching.map(bot =>
        <BotRailRow key={bot.id} bot={bot} preview={previewOf(bot)} current={bot.id === state.current} mark={markOf(bot.id)}
          running={!!state.running?.includes(bot.id)} actions={actions} disabled={state.disabled} reorder={reorder(bot)} apps={appsBy.get(bot.id)} onDelete={openDelete}/>)}
        {moved && <li className="visually-hidden" role="status">{moved}</li>}
        {botOrder.failed && <li className="muted small rail-no-match" role="alert">The new order could not be saved. Refresh before trying again.</li>}
        {!collapsible && query && !matching.length && conversationSearch.query !== filterQuery && <li className="muted small rail-no-match" role="status">No agents match “{filter.trim()}”.</li>}
        {!collapsible && searchable && !roomSearch && conversationSearch.query !== filterQuery && <li className="rail-search-conversations">
          <button type="button" className="quiet" disabled={state.disabled} onClick={searchFor}>Search conversations for “{filter.trim()}”</button></li>}</>, rail)}
      {editPane && createPortal(edited ? <ul className="bot-details-list"><BotRow key={edited.id} bot={edited} actions={actions} disabled={state.disabled} intent={intent}
        taken={state.bots.filter(other => !other.shared && other.id !== edited.id).map(other => other.name.trim().toLowerCase())}/></ul>
        : <p className="muted">Select an agent to view its settings.</p>, editPane)}
      {editorTarget && createPortal(<BotEditor actions={actions} disabled={state.disabled}/>, editorTarget)}
      {avatar && createPortal(<Icon icon={current?.icon} name={current?.name || 'Assistant'}/>, avatar)}
      {deleteBot && <ConfirmDialog
        heading={`Delete ${deleteBot.name}?`}
        question="This stops its routines and removes it from your agent list. Past conversations remain in history. This cannot be undone."
        confirm={railDeletion.busy ? 'Deleting…' : 'Delete agent'}
        cancel="Keep agent"
        danger
        disabled={state.disabled || !!railDeletion.error}
        pending={railDeletion.busy}
        error={railDeletion.error || undefined}
        onConfirm={() => void confirmDelete()}
        onCancel={cancelDelete}/>}
    </>;
  }
  return {update(state: State) {
    const resetKey = `${state.disabled ? '1' : '0'}:${state.current || ''}:${(state.bots || []).map(bot => bot.id).join(',')}`;
    root.render(<RegionBoundary name="The agent list" into={rail} item resetKey={resetKey}>
      <Bots key={state.disabled ? 'disabled' : 'active'} state={state}/></RegionBoundary>);
  }};
}
