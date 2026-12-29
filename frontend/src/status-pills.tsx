/* What the member's workspace currently reaches beyond itself: published apps, and the reach pills of an extension
 * (`status.pill`). Display only; a pill opens the page where it is turned off. It reads the same member-scoped APIs as
 * those pages. A failed refresh keeps the last confirmed display. */
import {useEffect, useRef, useState} from 'react';
import {ContextPill} from './context-pill';
import {pollVisible} from './polling';
// docs/editions.md (amendment of 2026-11-26): an extension adds pills to the row (`status.pill`). The data of an entry may give
// a feed of pills that fold with the published apps (PillFeed); the open edition has none.
import {Slot, useSlot} from './slots';
import {ACCOUNT_SAFETY_NET_MS, accountInterval, onAccountChange} from './feed';
import {shareApps} from './app-pane';
import {REACH_DETAIL} from './reach';

type Live = {id: string; name: string; visibility?: string};
export type StatusPill = {key: string; kind: string; text: string; title: string; membersOnly?: boolean; onlyYou?: boolean};
/** What a running turn reaches: 'browser', 'connectors', or the kind of an extension's feed. */
export type Activity = string;
export const ACTIVITY_EVENT = 'platform-turn-activity';

/** A feed of pills that the data of a `status.pill` entry gives. Its pills show before the published apps and fold with
 * them into one summary. */
export type PillFeed = {
  /** The items of the feed, `[]` where it has none, or null on a failed read. */
  read: (read: (url: string) => Promise<unknown>) => Promise<unknown[] | null>;
  pills: (items: unknown[], now: number) => StatusPill[];
  /** The times at which the items change with no notice; the row reads again then. */
  expiries: (items: unknown[]) => string[];
  summary: (count: (kind: string) => number, plural: (n: number, one: string, many: string) => string[]) => string[];
  /** The glyph of each pill kind of the feed. */
  glyphs: Record<string, string>;
  /** The activity pill that the tool calls of a running turn whose names match `pattern` show, if the feed has one. */
  activity?: {kind: string; pattern: RegExp; text: [string, string]};
  /** The Account page that a click on one of the feed's pills opens. */
  page: string;
  /** The account topic of the notices after which the feed reads again. */
  topic: string;
};
const feeds = () => useSlot('status.pill').filter(entry => entry.data).map(entry => entry.data as PillFeed);
/** The Account page of the feed that gives pills of `kind`, or null. */
export const reachPage = (kind: string) => feeds().find(feed => kind in feed.glyphs)?.page ?? null;

/* A running turn's activity: the browser first, then the activity of each feed, then connectors. */
function activities(): {kind: Activity; pattern: RegExp; text: [string, string]}[] {
  return [{kind: 'browser', pattern: /^browser[_.]/, text: ['Using the browser', 'The running turn is using the agent\'s browser.']},
    ...feeds().flatMap(feed => feed.activity ? [feed.activity] : []),
    {kind: 'connectors', pattern: /^connector\./, text: ['Using connectors', 'The running turn is calling your connected accounts.']}];
}
const activityText = (): Record<Activity, [string, string]> => Object.fromEntries(activities().map(item => [item.kind, item.text]));

/** What a running turn is reaching, from the tool calls the host observed so far. */
export function turnActivity(actions: {name?: unknown; type?: unknown; origin?: unknown}[] | undefined): Activity[] {
  const found = new Set<Activity>();
  const known = activities();
  for (const action of actions || []) {
    if (action.type !== 'tool_call' || action.origin !== 'host-observed' || typeof action.name !== 'string') continue;
    const match = known.find(item => item.pattern.test(action.name as string));
    if (match) found.add(match.kind);
  }
  return known.map(item => item.kind).filter(kind => found.has(kind));
}

const APPS = '/account/apps/api/';
const REFRESH_MS = 60_000;
const glyphs = (): Record<string, string> => ({...Object.assign({}, ...feeds().map(feed => feed.glyphs)), app: '◎', activity: '●'});

/** The pills of the published apps. */
export function appPills(apps: Live[]): StatusPill[] {
  const pills: StatusPill[] = [];
  // A members-only app opens only in Dezk; an app with no visibility is public.
  for (const app of apps) pills.push(app.visibility === 'private'
    ? {key: 'app' + app.id, kind: 'app', text: `${app.name} · only you`, onlyYou: true, title: `${app.name}: ${REACH_DETAIL.private}`}
    : app.visibility === 'company'
    ? {key: 'app' + app.id, kind: 'app', text: `${app.name} · members only`, membersOnly: true,
      title: `${app.name}: ${REACH_DETAIL.company}`}
    : {key: 'app' + app.id, kind: 'app', text: `${app.name} · public`, title: `${app.name}: ${REACH_DETAIL.public}`});
  return pills;
}

async function read(url: string) {
  const response = await fetch(url, {credentials: 'same-origin', headers: {Accept: 'application/json'}, signal: AbortSignal.timeout(15000)});
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

/* The owner (2026-11-02): several reach pills fold into one summary button with a popover. */
function reachSummary(pills: StatusPill[]) {
  const count = (kind: string) => pills.filter(pill => pill.kind === kind).length;
  const plural = (n: number, one: string, many: string) => n ? [`${n} ${n === 1 ? one : many}`] : [];
  const membersOnly = pills.filter(pill => pill.membersOnly).length;
  const onlyYou = pills.filter(pill => pill.onlyYou).length;
  return [...plural(count('app') - membersOnly - onlyYou, 'public app', 'public apps'),
    ...plural(membersOnly, 'members-only app', 'members-only apps'), ...plural(onlyYou, 'app only you can open', 'apps only you can open'),
    ...feeds().flatMap(feed => feed.summary(count, plural))].join(' · ');
}

export function StatusPills({onOpen}: {onOpen: (kind: StatusPill['kind']) => void}) {
  const [folded, setFolded] = useState(false);
  const fold = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!folded) return;
    const close = (event: Event) => {
      if (event instanceof KeyboardEvent) { if (event.key === 'Escape') { event.preventDefault(); setFolded(false); } return; }
      if (!fold.current?.contains(event.target as Node)) setFolded(false);
    };
    document.addEventListener('mousedown', close); document.addEventListener('keydown', close);
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', close); };
  }, [folded]);
  const [pills, setPills] = useState<StatusPill[]>([]);
  const [activity, setActivity] = useState<Activity[]>([]);
  useEffect(() => {
    // The chat controller says what the running turn is reaching; nothing when no turn runs.
    const onActivity = (event: Event) => {
      const detail = (event as CustomEvent).detail;
      const text = activityText();
      const next = Array.isArray(detail) ? detail.filter((kind): kind is Activity => kind in text) : [];
      setActivity(prev => prev.length === next.length && prev.every((item, index) => item === next[index]) ? prev : next);
    };
    document.addEventListener(ACTIVITY_EVENT, onActivity);
    return () => document.removeEventListener(ACTIVITY_EVENT, onActivity);
  }, []);
  useEffect(() => {
    let live = true;
    const sources = feeds();
    const lastItems: unknown[][] = sources.map(() => []);
    let lastApps: Live[] = [];
    let wakeNow = () => {}, expiry: ReturnType<typeof setTimeout> | undefined;
    async function load() {
      const [items, apps] = await Promise.all([Promise.all(sources.map(feed => feed.read(read))), read(APPS).catch(() => null)]);
      if (!live) return;
      const fresh = items.map(Array.isArray), appsFresh = Array.isArray(apps?.active);
      items.forEach((value, index) => { if (Array.isArray(value)) lastItems[index] = value; });
      if (appsFresh) { lastApps = apps.active; shareApps(apps); }
      // An empty valid reply clears its source; a failed read is not evidence of removal.
      const now = Date.now();
      const stale = (pill: StatusPill, current: boolean) => current ? pill : {
        ...pill, title: 'Last confirmed status. Refresh unavailable. ' + pill.title,
      };
      setPills([...sources.flatMap((feed, index) => feed.pills(lastItems[index], now).map(pill => stale(pill, fresh[index]))),
        ...appPills(lastApps).map(pill => stale(pill, appsFresh))]);
      // ADR 0225: an item that expires leaves the row without a write, so read again then.
      clearTimeout(expiry);
      const next = Math.min(...sources.flatMap((feed, index) => feed.expiries(lastItems[index]))
        .map(expires => Date.parse(expires) - Date.now()).filter(left => left > 0));
      if (next < ACCOUNT_SAFETY_NET_MS) expiry = setTimeout(() => wakeNow(), next + 1000);
    }
    // The row may be empty until a new item appears, so observe document visibility.
    // ADR 0225: a notice of the extension's topic or of the apps reads again; the timer is then a safety net.
    const stop = pollVisible(load, {selector: null, intervalMs: accountInterval(REFRESH_MS), wakeOn: wake => {
      wakeNow = wake;
      const items = sources.map(feed => onAccountChange(feed.topic, wake)), apps = onAccountChange('apps', wake);
      return () => { items.forEach(stop => stop()); apps(); };
    }});
    return () => { live = false; clearTimeout(expiry); stop(); };
  }, []);
  const text = activityText(), GLYPH = glyphs();
  const live: StatusPill[] = activity.map(kind => ({key: 'activity' + kind, kind: 'activity',
    text: text[kind]![0], title: text[kind]![1]}));
  // The row hides itself when empty; the model pill shows while the member has a choice (ADR 0083),
  // and an extension's pills show first (`status.pill`).
  // A published app opens the agent's computer, where Published apps are managed; the rest open your computer.
  const button = (pill: StatusPill) => <button key={pill.key} type="button" className={'status-pill ' + (pill.kind === 'app' ? 'published-app' : pill.kind)}
    title={pill.title} onClick={() => { setFolded(false); onOpen(pill.kind); }}><span aria-hidden="true">{GLYPH[pill.kind]}</span> {pill.text}</button>;
  return <div id="status-pills" className="status-pills" aria-label="What your workspace can reach">
    <Slot name="status.pill" props={{}}/>
    <ContextPill/>
    {live.map(pill => <span key={pill.key} className="status-pill activity" title={pill.title} role="status">
      <span aria-hidden="true">{GLYPH.activity}</span> {pill.text}</span>)}
    {pills.length > 1
      ? <span className="pill-holder status-reach" ref={fold}>
          <button type="button" className="status-pill reach" aria-expanded={folded} aria-controls="status-reach-list" onClick={() => setFolded(!folded)}>
            <span aria-hidden="true">{GLYPH.app}</span> {reachSummary(pills)} <span aria-hidden="true">▾</span></button>
          {folded && <div id="status-reach-list" className="pill-details status-reach-list" role="group" aria-label="What your workspace reaches">{pills.map(button)}</div>}
        </span>
      : pills.map(button)}
  </div>;
}
