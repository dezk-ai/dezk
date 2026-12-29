import {createPortal} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {memo, useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import {authorizeChatToken, getSharedChatToken, rejectSharedChatToken} from './chat-token';
import {post, type ClientError} from './client';
import {roomOpen} from './chat/types';
import {markdown} from './markdown';
import {formatRoute, parseRoute} from './route';
import {Slot, useSlot} from './slots';
import {poll} from './polling';
import {onMemberChange, pushing, SAFETY_NET_MS} from './feed';

type Level = 'info' | 'warning' | 'critical';
/** An alert of the history page. An extension's kind may carry more fields; the page passes them to its entry. */
export type AlertEvent = {event: string; kind: string; created: number; text: string | null;
  markdown: string | null; severity: Level; read: boolean; conversation?: string | null;
  routine?: string | null};
type Event = AlertEvent;
type Page = {events: Event[]; before: number | null; unread: number};
/** The agent of an alert's conversation, as the chat edge gives it to its owner. */
export type AlertBot = {bot: string; name: string};
type BotContext = AlertBot;
const UUID = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
// The alert notifier ingests its sources every five seconds; a visible page
// checks every ten, so a new or resolved alert shows within about fifteen.
const ALERT_POLL_MS = 10000;
const FALLBACK: Record<string,string> = {
  'turn-finished':'Your agent finished a reply.', 'turn-failed':'An agent turn could not finish.',
  'reconnect-required':'A connection needs reconnecting. Open Connections to see which one.',
  'clarification-required':'Open the conversation to read and answer the agent’s question.',
  'bot-requested':'Your agent sent you an alert.',
  'turn-paused':'A scheduled run paused at its limits. Open the conversation to continue it.',
  'routine-paused':'A routine that posts to a room is paused until you approve it again.',
  'routine-ended':'A routine ended because its room was deleted.',
  'write-approval':'An agent is waiting for your approval.',
  'write-approval-expired':'A request expired before you approved it. Nothing was sent.',
  'admin-routine':'An Admin assistant routine finished.', 'sign-in-policy':'The sign-in rule of your company changed.'};
// A write approval's alert opens the chat, where its card is.
const CHAT_LINK: Record<string,string> = {'write-approval':'Review request', 'write-approval-expired':'Open chat'};
// An assistant routine's alert links to its results in that assistant.
const ROUTINE_ASSISTANT: Record<string,string> = {'admin-routine':'admin'};
/** What an extension's kind may do in the history list: read the chat edge, mark its alert read, and show a problem. */
export type AlertActions = {bot?: AlertBot; chatToken: () => Promise<string>; markRead: () => Promise<void>;
  problem: (text: string) => void};
/** The state that an extension's kind reads on each render of the history: the alerts and their agents. */
export type AlertHistory = {events: AlertEvent[]; bots: Record<string, AlertBot>};
/* docs/editions.md (amendment of 2026-11-26): an extension's `alert.kind` entries. An entry describes the alert kind `kind`, or
 * its identifier when it gives no `kind`. It gives that kind's `text`, the `assistant` that holds its routine's
 * results, and a link that it renders under the alert. It may also give the alert's `body`, a `note` under it in the
 * history, the `actions` before the open ones, whether the source line links the conversation (`sourceLink`), and the
 * alerts that a history page withdrew (`withdrawn`). Its `hook` reads the history on each render.
 * This is display only: the server guards each alert and each action. */
type AlertKind = {kind?: string; text?: string; assistant?: string; body?: (event: AlertEvent, bot?: AlertBot) => string;
  note?: (event: AlertEvent, bot?: AlertBot) => string | null; actions?: (event: AlertEvent, context: AlertActions) => ReactNode;
  sourceLink?: boolean; withdrawn?: (page: unknown) => string[]};
const alertKinds = () => useSlot('alert.kind').map(entry => ({id: entry.id, ...entry.data as AlertKind}));
const alertKind = (kind: string): AlertKind | undefined => alertKinds().find(entry => (entry.kind ?? entry.id) === kind);
const fallbackText = (kind: string) => FALLBACK[kind] || alertKind(kind)?.text;
const routineAssistant = (kind: string) => ROUTINE_ASSISTANT[kind] || alertKind(kind)?.assistant;

function AlertBody({event,bot}: {event: Event;bot?: BotContext}) {
  const node = useRef<HTMLDivElement>(null);
  const kind = alertKind(event.kind);
  useLayoutEffect(() => {
    const value = kind?.body ? kind.body(event,bot)
      : event.markdown || event.text || fallbackText(event.kind) || 'Something changed.';
    const rich = markdown(value);
    node.current?.replaceChildren(rich || document.createTextNode(value));
  }, [event,bot,kind]);
  return <>{bot && event.conversation && UUID.test(event.conversation) &&
    <p className="alert-source">From {kind?.sourceLink === false
      ? bot.name : <a href={'/#conversation=' + event.conversation}>{bot.name}</a>}</p>}
    <div ref={node} className="alert-markdown md"/>
    {routineAssistant(event.kind) && event.routine && UUID.test(event.routine) &&
      <p className="alert-source"><a href={`/#assistant=${routineAssistant(event.kind)}&routine=${event.routine}`}>Open the routine's results</a></p>}
    <Slot name="alert.kind" props={{kind: event.kind}}/>
    {/* A sign-in rule change opens the Security page, where the change and its author are listed. */}
    {event.kind === 'sign-in-policy' && <p className="alert-source"><a href="/company/security/">Open Security</a></p>}</>;
}

function AlertNote({event,bot}: {event: Event;bot?: BotContext}) {
  const note = alertKind(event.kind)?.note?.(event,bot);
  return note ? <p className="muted small">{note}</p> : null;
}

/** Whether the page shows a new alert in its own popup. An extension whose client shows new alerts itself registers
 * its test once, when its module loads (`alertPopups`). This is display only. */
let showsPopups = () => true;
export function alertPopups(test: () => boolean) { showsPopups = test; }

export const AlertCenter = memo(function AlertCenter({csrf, open = true, onUnreadChange, onOpenConnections}: {csrf:string; open?:boolean; onUnreadChange:(count:number)=>void;
  onOpenConnections?:()=>void}) {
  const [events,setEvents] = useState<Event[]>([]);
  const [severityFilter,setSeverityFilter] = useState<Level|'all'>('all');
  const [unreadOnly,setUnreadOnly] = useState(false);
  const [older,setOlder] = useState<number|null>(null);
  const [unread,setUnread] = useState(0);
  const [popup,setPopup] = useState<Event|null>(null);
  const [problem,setProblem] = useState('');
  const [confirmingAll,setConfirmingAll] = useState(false);
  const [deletingAll,setDeletingAll] = useState(false);
  const [bots,setBots] = useState<Record<string,BotContext>>({});
  const seen = useRef<Set<string>|null>(null);
  const deleted = useRef(new Set<string>());
  const markingRead = useRef(new Set<string>());
  const loadedOlder = useRef(false);
  const deleteAllTrigger = useRef<HTMLButtonElement>(null);
  const historyGeneration = useRef(0);
  const sessionGen = useRef(0);
  const chatToken = useRef('');
  const authorization = useRef<Promise<string>|null>(null);
  const resolving = useRef(new Set<string>());
  const mounted = useRef(true);
  const popups = showsPopups();
  const kinds = useSlot('alert.kind');
  for (const entry of kinds) entry.hook?.({events, bots} satisfies AlertHistory);
  useEffect(()=>onUnreadChange(unread),[unread,onUnreadChange]);
  useEffect(() => {
    const onSignOut = () => {
      sessionGen.current++;
      chatToken.current = '';
      authorization.current = null;
      resolving.current.clear();
      setBots({});
      setEvents([]);
      setPopup(null);
    };
    window.addEventListener('platform-signed-out', onSignOut);
    return () => { mounted.current = false; window.removeEventListener('platform-signed-out', onSignOut); };
  }, []);

  async function chatCsrf() {
    if (chatToken.current) return chatToken.current;
    const shared = getSharedChatToken();
    if (shared) {
      chatToken.current = shared;
      return shared;
    }
    if (!authorization.current) {
      const gen = sessionGen.current;
      const pending = authorizeChatToken(csrf).then(value => {
        if (gen !== sessionGen.current) throw new Error('Signed out.');
        if (typeof value.csrf !== 'string' || !value.csrf) throw new Error('Chat unavailable.');
        chatToken.current = value.csrf;
        return value.csrf;
      }).finally(() => { if (authorization.current === pending) authorization.current = null; });
      authorization.current = pending;
    }
    return authorization.current;
  }
  useEffect(() => {
    const visibleTargets = open || kinds.length > 0
      ? events
      : events.filter(item => !item.read || item.event === popup?.event);
    for (const conversation of new Set(visibleTargets.map(item => item.conversation).filter((id): id is string =>
      typeof id === 'string' && UUID.test(id)))) {
      if (bots[conversation] || resolving.current.has(conversation)) continue;
      resolving.current.add(conversation);
      const gen = sessionGen.current;
      void (async () => {
        try {
          let token = await chatCsrf();
          if (gen !== sessionGen.current) return;
          let value: BotContext;
          try {value = await post<BotContext>('/chat/api/conversation_bot',token,{body:{conversation}});}
          catch (error) {
            if ((error as ClientError).status !== 403 || gen !== sessionGen.current) throw error;
            rejectSharedChatToken(token);
            chatToken.current = '';
            token = await chatCsrf();
            if (gen !== sessionGen.current) return;
            value = await post<BotContext>('/chat/api/conversation_bot',token,{body:{conversation}});
          }
          if (mounted.current && gen === sessionGen.current && UUID.test(value.bot) && typeof value.name === 'string' && value.name.trim())
            setBots(current => ({...current,[conversation]:{bot:value.bot,name:value.name}}));
        } catch { /* The owner-scoped conversation link remains available. */ }
        finally { if (gen === sessionGen.current) resolving.current.delete(conversation); }
      })();
    }
  }, [open,popup,events,bots,csrf,kinds.length]);

  async function page(before?:number) {
    const url = new URL('/api/alerts/history',location.href);
    if(before) url.searchParams.set('before',String(before));
    const response = await fetch(url,{credentials:'same-origin',headers:{Accept:'application/json'}});
    if(!response.ok) throw new Error('Alerts are unavailable.');
    const value = await response.json() as Page;
    if (!Array.isArray(value.events) || typeof value.unread !== 'number') throw new Error('Invalid alert history.');
    value.events = value.events.filter(item=>!deleted.current.has(item.event) && UUID.test(item.event)
      && ['info','warning','critical'].includes(item.severity));
    return value;
  }
  async function refresh() {
    const generation = historyGeneration.current;
    const next = await page();
    if (generation !== historyGeneration.current) return;
    const resolved = new Set(alertKinds().flatMap(entry => entry.withdrawn?.(next) ?? []).filter(id=>UUID.test(id)));
    if (seen.current) {
      // The open chat shows its own waiting card, so it needs no popup.
      const shown = roomOpen() ? null : parseRoute(location.hash).conversation;
      const fresh = next.events.filter(item=>!seen.current!.has(item.event) && !item.read
        && !(item.kind === 'write-approval' && item.conversation === shown));
      if (fresh.length && popups) setPopup(fresh[fresh.length-1]);
    }
    seen.current = new Set([...(seen.current || []),...next.events.map(item=>item.event)]);
    // An alert that the page would hold and does not hold has ended.
    const oldest = next.before === null ? 0 : next.events[next.events.length-1]?.created ?? Infinity;
    const ended = (item:Event) => resolved.has(item.event)
      || item.created > oldest && !next.events.some(first=>first.event===item.event);
    setEvents(previous=>next.before === null ? next.events : [...next.events,...previous.filter(item=>
      !deleted.current.has(item.event) && !ended(item)
      && !next.events.some(first=>first.event===item.event))]);
    setPopup(current=>current && ended(current) ? null : current);
    if (!loadedOlder.current || next.before === null) setOlder(next.before);
    if (next.before === null) loadedOlder.current = false;
    setUnread(next.unread);
    setProblem('');
  }
  // The badge and the list stay current without a reload: a check when the
  // stream says the member's rows changed, a short poll while the page is
  // visible and no stream pushes, a check on return to the tab, and a check when
  // this device's service worker receives a push. Neither push carries content
  // here; the history read is the only source.
  useEffect(()=>{
    const poller=poll(signal=>refresh().catch(()=>{if(!signal.aborted)setProblem('Alerts are unavailable. Try again.');}),
      {intervalMs:()=>pushing()?SAFETY_NET_MS:ALERT_POLL_MS});
    const unsubscribe=onMemberChange(()=>poller.wake(),ALERT_POLL_MS);
    const pushed=(message:MessageEvent)=>{if(message.data?.type==='alerts-changed') poller.wake();};
    // A browser without a usable service worker still polls.
    const worker = 'serviceWorker' in navigator && typeof navigator.serviceWorker?.addEventListener === 'function'
      ? navigator.serviceWorker : null;
    worker?.addEventListener('message',pushed);
    return ()=>{poller.stop();unsubscribe();worker?.removeEventListener('message',pushed);};
  },[]);
  async function markRead(event:string) {
    if (markingRead.current.has(event) || deleted.current.has(event)) return;
    markingRead.current.add(event);
    const generation = historyGeneration.current;
    const existing = events.find(row => row.event === event);
    const changedUnread = existing ? !existing.read : (popup?.event === event && !popup.read);
    if (existing) {
      setEvents(rows => rows.map(row => row.event === event ? {...row, read: true} : row));
    }
    if (changedUnread) setUnread(count => Math.max(0, count - 1));
    setPopup(current => current?.event === event ? {...current, read: true} : current);
    try {
      await post('/api/alerts/read',csrf,{body:{event}});
      setEvents(rows => rows.map(row => row.event === event ? {...row, read: true} : row));
      setPopup(current => current?.event === event ? {...current, read: true} : current);
    } catch {
      if (changedUnread && generation === historyGeneration.current && !deleted.current.has(event)) {
        setEvents(rows => rows.map(row => row.event === event ? {...row, read: false} : row));
        setUnread(count => count + 1);
        setPopup(current => current?.event === event ? {...current, read: false} : current);
      }
      setProblem('The alert could not be marked read.');
    } finally {
      markingRead.current.delete(event);
    }
  }
  async function deleteAlert(item:Event) {
    if (deleted.current.has(item.event)) return;
    const generation = historyGeneration.current;
    const removedIndex = events.findIndex(row => row.event === item.event);
    const removedPopup = popup?.event === item.event;
    deleted.current.add(item.event);
    if (removedIndex >= 0) {
      setEvents(rows => rows.filter(row => row.event !== item.event));
    }
    if (!item.read) setUnread(count => Math.max(0, count - 1));
    if (removedPopup) setPopup(null);
    setProblem('');
    try {
      await post('/api/alerts/delete',csrf,{body:{event:item.event}});
    } catch {
      if (generation !== historyGeneration.current) return;
      deleted.current.delete(item.event);
      if (removedIndex >= 0) {
        setEvents(rows => {
          if (rows.some(row => row.event === item.event)) return rows;
          const next = [...rows];
          next.splice(Math.min(removedIndex, next.length), 0, item);
          return next;
        });
      }
      if (!item.read) setUnread(count => count + 1);
      if (removedPopup) setPopup(current => current ?? item);
      setProblem('The alert could not be deleted.');
    }
  }
  async function deleteAll() {
    if (deletingAll || !confirmingAll) return;
    setDeletingAll(true);
    try {
      await post('/api/alerts/delete_all',csrf,{body:{}});
      historyGeneration.current += 1;
      seen.current = new Set();
      deleted.current.clear();
      loadedOlder.current = false;
      setEvents([]);
      setOlder(null);
      setUnread(0);
      setPopup(null);
      setProblem('');
      setConfirmingAll(false);
    } catch {setProblem('The alerts could not be deleted. Try again.');}
    finally {setDeletingAll(false);}
  }
  function cancelDeleteAll() {
    if (deletingAll) return;
    setConfirmingAll(false);
    deleteAllTrigger.current?.focus();
  }
  async function loadOlder() {
    if (!older) return;
    try {
      const generation = historyGeneration.current;
      const next=await page(older);
      if (generation !== historyGeneration.current) return;
      setEvents(rows=>[...rows,...next.events.filter(item=>!rows.some(row=>row.event===item.event))]);
      loadedOlder.current=true;
      setOlder(next.before);setProblem('');
    } catch {setProblem('Older alerts are unavailable.');}
  }
  const actions = (item:Event) => <div className="alert-item-actions">
    {alertKind(item.kind)?.actions?.(item, {bot: item.conversation ? bots[item.conversation] : undefined, chatToken: chatCsrf,
      markRead: () => item.read ? Promise.resolve() : markRead(item.event), problem: setProblem})}
    {item.kind === 'reconnect-required' &&
      <button type="button" className="secondary small" onClick={()=>{ if (!item.read) void markRead(item.event);
        // The app switches the drawer itself and keeps the conversation in the link (GUI sweep).
        if (onOpenConnections) onOpenConnections();
        else location.hash = formatRoute({...parseRoute(location.hash), drawer: 'connectors'}); }}>Open Connections</button>}
    {CHAT_LINK[item.kind] && item.conversation && UUID.test(item.conversation) &&
      <a href={'/#conversation=' + item.conversation}
        onClick={()=>{ if (!item.read) void markRead(item.event); setPopup(null); }}>{CHAT_LINK[item.kind]}</a>}
    {!item.read&&<button type="button" className="secondary small" onClick={()=>void markRead(item.event)}>Mark read</button>}
    <button type="button" className="secondary small" onClick={()=>void deleteAlert(item)}>Delete</button></div>;
  const shown = events.filter(item => (severityFilter === 'all' || item.severity === severityFilter)
    && (!unreadOnly || !item.read));
  return <section id="alert-history" aria-label="Alert history">
    <div className="alert-filters" role="group" aria-label="Filter alerts">
      {(['all','info','warning','critical'] as const).map(level => <button key={level} type="button"
        className={'alert-filter '+level} aria-pressed={severityFilter === level}
        onClick={()=>setSeverityFilter(level)}>{level === 'all' ? 'All' : level[0].toUpperCase()+level.slice(1)}</button>)}
      <button type="button" className="alert-filter unread" aria-pressed={unreadOnly}
        onClick={()=>setUnreadOnly(value=>!value)}>Unread only</button>
      <span className="alert-count">{unread} unread</span>
      <button ref={deleteAllTrigger} type="button" className="secondary small alert-delete-all"
        aria-label="Delete all alerts" aria-expanded={confirmingAll} aria-controls="alert-delete-confirm"
        disabled={deletingAll || (!events.length && !older)} onClick={()=>setConfirmingAll(true)}>Delete all</button>
    </div>
    {confirmingAll&&<div id="alert-delete-confirm" className="alert-delete-confirm room-confirm" role="group"
      aria-label="Confirm deleting all alerts" onKeyDown={event=>{if(event.key==='Escape') cancelDeleteAll();}}>
      <span className="small"><strong>Delete all alerts?</strong> This includes older alerts and alerts hidden by filters. This cannot be undone.</span>
      <div className="alert-delete-confirm-actions">
        <button type="button" className="secondary small-button danger alert-delete-confirm-action"
          disabled={deletingAll || (!events.length && !older)} onClick={()=>void deleteAll()}>Delete all alerts now</button>
        <button type="button" className="quiet small-button" autoFocus disabled={deletingAll}
          onClick={cancelDeleteAll}>Cancel</button>
      </div>
    </div>}
    {problem&&<p role="alert">{problem}</p>}
    {!events.length&&<p className="muted small">No recent alerts.</p>}
    {events.length > 0 && !shown.length && <p className="muted small">No alerts match these filters.</p>}
    {open && <ol className="alert-history-list">{shown.map(item=><li key={item.event} className={'alert-history-item '+item.severity+(item.read?' read':' unread')}>
      <div className="alert-item-head"><strong>{item.severity.toUpperCase()} · {item.read?'Read':'Unread'}</strong>
        <time dateTime={new Date(item.created*1000).toISOString()}>{new Date(item.created*1000).toLocaleString()}</time></div>
      <AlertBody event={item} bot={item.conversation ? bots[item.conversation] : undefined}/>
      <AlertNote event={item} bot={item.conversation ? bots[item.conversation] : undefined}/>
      {actions(item)}
    </li>)}</ol>}
    {older&&<button type="button" className="secondary" onClick={()=>void loadOlder()}>Older alerts</button>}
    {popup&&createPortal(<aside className={'alert-popup '+popup.severity} role="dialog" aria-label="New alert" aria-live="polite">
      <div className="alert-popup-head"><strong>{popup.severity.toUpperCase()} · New alert</strong>
        <button type="button" className="secondary small" onClick={()=>setPopup(null)}>Dismiss</button></div>
      <div className="alert-popup-scroll"><AlertBody event={popup} bot={popup.conversation ? bots[popup.conversation] : undefined}/></div>
      {actions(popup)}
    </aside>,document.body)}
  </section>;
});

export function mountAlertCenter(container:HTMLElement, csrf:string, onUnreadChange:(count:number)=>void) {
  const root=createRoot(container);
  root.render(<AlertCenter csrf={csrf} onUnreadChange={onUnreadChange}/>);
  return {unmount:()=>root.unmount()};
}
