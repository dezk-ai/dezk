// docs/editions.md (amendment of 2026-11-26): first, so the extension registers its slot entries before a page reads a slot.
// The bundle's global also carries the extension's own page functions; the open edition has none.
import '@extensions/chat';
export * from '@extensions/chat';
import {createRoot} from 'react-dom/client';
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {useVirtualizer, observeElementRect} from '@tanstack/react-virtual';
import type {Turn} from './history';
import {TurnView, running, type ChatTurn, type TurnActions} from './turn';
import {useApprovals} from './approvals';
import {useServiceUnavailable} from './service-health';
import {publishTurns} from './panes';
import {followTurns} from './read-aloud';
import {turnsAt, useMoment} from './moment';
import {dayLabel, timeOfDay} from './time';
import {Said, YOU} from './speaker';
import {messageText} from './text';
import {clearLocalNotices, useLocalNotices, type LocalNotice} from './command-notices';
export {mountComposer} from './composer';
// Loaded for its effect: it starts the activity heartbeat when the page carries its marker.
import './activity';
// Loaded for its effect: it applies the remembered sidebar sections on both clients.
import './rail-sections';

type Options = {actions: TurnActions; loadOlder: () => Promise<void>};
type State = {conversation: string; turns: Turn[]; hasOlder: boolean; botNames: Record<string, string>; botName?: string | null};

const observeChatRect: typeof observeElementRect = (instance, callback) =>
  observeElementRect(instance, rect => {
    const previous = instance.scrollRect;
    const element = instance.scrollElement;
    // Preserve following across a keyboard/window height change. Checking the
    // new viewport would mistake its smaller height for a reader scrolling up.
    const followed = previous && element &&
      element.scrollHeight - previous.height - element.scrollTop <= 64;
    callback(rect);
    if (followed && previous.height !== rect.height) instance.scrollToEnd();
  });

/* ADR 0178: a turn whose answer was still being written at the timeline's moment. */
function PastTurn({turn}: {turn: ChatTurn}) {
  return <article className="chat-turn chat-turn-past">
    <Said who={turn.agent || YOU} at={turn.started_at} person className="log-row you"><p className="chat-user">{messageText(turn.text)}</p></Said>
    <p className="muted chat-past-note">The agent was still answering at this moment.{turn.finished_at
      ? ` It finished at ${timeOfDay(turn.finished_at * 1000, {seconds: true})}.` : ''}</p>
  </article>;
}

/* A local row for a command's outcome, such as a saved note. It is not a message. */
function NoticeRow({notice}: {notice: LocalNotice}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const action = notice.action;
  return <div className={'chat-local-notice ' + notice.tone} data-notice={notice.id}>
    <svg className="chat-local-notice-icon" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
      <path d="M3 8.5l3.2 3L13 4.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/></svg>
    <span className="chat-local-notice-body">
      <strong className="chat-local-notice-title">{notice.title}</strong>
      {notice.quote && <q className="chat-local-notice-quote" title={notice.quote}>{notice.quote}</q>}
    </span>
    {action && <button type="button" className="secondary small-button chat-local-notice-action" disabled={busy}
      onClick={async () => {
        setBusy(true); setError('');
        try { await action.run(); }
        catch (exc) { setError(exc instanceof Error && exc.message ? exc.message : `${action.label} did not work.`); }
        finally { setBusy(false); }
      }}>{action.label}</button>}
    {error && <p className="chat-local-notice-error" role="alert">{error}</p>}
  </div>;
}

type Row = {kind: 'turn'; turn: Turn} | {kind: 'notice'; notice: LocalNotice};
/** The turns with the local rows placed after the turn that was newest when each was made. */
function withNotices(turns: Turn[], notices: LocalNotice[], moment: number | null): Row[] {
  const shown = moment === null ? notices : notices.filter(notice => notice.at <= moment * 1000);
  if (!shown.length) return turns.map(turn => ({kind: 'turn', turn}));
  const rows: Row[] = [], placed = new Set<string>();
  const place = (after: string | null) => { for (const notice of shown) if (notice.after === after) { rows.push({kind: 'notice', notice}); placed.add(notice.id); } };
  place(null);
  for (const turn of turns) { rows.push({kind: 'turn', turn}); place(turn.message); }
  for (const notice of shown) if (!placed.has(notice.id)) rows.push({kind: 'notice', notice});
  return rows;
}

/* Owner 2026-11-18: a centred date and time above the first turn and above a turn that starts more than
 * 15 minutes after the one before it, as messengers show; each message then needs no time of its own. */
const DIVIDER_GAP_SECONDS = 15 * 60;
function timeDivider(rows: Row[], index: number): {text: string; iso: string} | null {
  const row = rows[index];
  const at = row.kind === 'turn' ? (row.turn as ChatTurn).started_at : null;
  if (typeof at !== 'number') return null;
  let before: number | null = null;
  for (let i = index - 1; i >= 0 && before === null; i--) {
    const earlier = rows[i];
    if (earlier.kind === 'turn' && typeof (earlier.turn as ChatTurn).started_at === 'number') before = (earlier.turn as ChatTurn).started_at as number;
  }
  if (before !== null && at - before < DIVIDER_GAP_SECONDS && dayLabel(at * 1000) === dayLabel(before * 1000)) return null;
  return {text: `${dayLabel(at * 1000)} · ${timeOfDay(at * 1000)}`, iso: new Date(at * 1000).toISOString()};
}

function Conversation({state: live, options}: {state: State; options: Options}) {
  // ADR 0178: at a moment in the past the chat shows what existed then.
  const moment = useMoment();
  const past = turnsAt(live.turns, moment);
  const state = moment === null ? live : {...live, turns: past.turns};
  const offline = useServiceUnavailable();
  const approvals = useApprovals(state.conversation, state.botNames, offline);
  const scroll = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [following, setFollowing] = useState(true);
  // The start marker sits above the scrolling list, so it says so only while the list is at its top;
  // deeper in a conversation it would otherwise claim the thread starts above the current message.
  const [atStart, setAtStart] = useState(true);
  // Whether the list followed the latest message when a full page (Admin)
  // covered it; returning puts it back there (GUI sweep).
  const followed = useRef(true);
  const initialized = useRef(false);
  const notices = useLocalNotices(state.conversation);
  const rows = useMemo(() => withNotices(state.turns, notices, moment), [state.turns, notices, moment]);
  const key = useCallback((index: number) => { const row = rows[index]; return row.kind === 'turn' ? row.turn.message : 'notice-' + row.notice.id; }, [rows]);
  // The owner (2026-10-19, phone): the start marker scrolls with the messages, so it takes no row once
  // the reader has scrolled away from the start.
  const START = state.hasOlder ? 0 : 44;
  const virtual = useVirtualizer({count: rows.length, getScrollElement: () => scroll.current,
    estimateSize: () => 260, getItemKey: key, overscan: 4, paddingStart: START,
    anchorTo: 'end', followOnAppend: true, scrollEndThreshold: 64,
    observeElementRect: observeChatRect,
    onChange: instance => { setFollowing(instance.isAtEnd()); setAtStart((instance.scrollOffset ?? 0) <= 8); },
  });
  useEffect(() => {
    const hidden = () => { followed.current = virtual.isAtEnd(); };
    const shown = () => requestAnimationFrame(() => { if (followed.current) virtual.scrollToEnd(); });
    window.addEventListener('platform-chat-hidden', hidden);
    window.addEventListener('platform-chat-shown', shown);
    return () => { window.removeEventListener('platform-chat-hidden', hidden); window.removeEventListener('platform-chat-shown', shown); };
  }, [virtual]);
  useLayoutEffect(() => {
    if (initialized.current) virtual.scrollToEnd();
  }, [moment, virtual]);
  useLayoutEffect(() => {
    if (!initialized.current && state.turns.length) {
      initialized.current = true; virtual.scrollToEnd();
    }
  }, [state.turns, virtual]);
  async function older() {
    if (loading) return;
    setLoading(true); setError('');
    try { await options.loadOlder(); }
    catch { setError('Older messages could not be loaded. Try again.'); }
    finally { setLoading(false); }
  }
  return <>
    {approvals.summary}
    {state.hasOlder && <button type="button" className="secondary history-older" disabled={loading || offline} onClick={older}>
      {loading ? 'Loading…' : 'Load older messages'}</button>}
    {error && <p role="alert">{error}</p>}
    <div ref={scroll} className="history-scroll" tabIndex={0} aria-label="Conversation messages">
      <div style={{height: virtual.getTotalSize(), position: 'relative', width: '100%'}}>
        {!state.hasOlder && <span className="history-start muted" style={{position: 'absolute', top: 0, left: 0, right: 0, height: START,
          visibility: atStart ? 'visible' : 'hidden'}} aria-hidden={!atStart}>Beginning of conversation</span>}
        {virtual.getVirtualItems().map(item => { const row = rows[item.index]; const divider = timeDivider(rows, item.index);
          return <div key={item.key} data-index={item.index}
          ref={virtual.measureElement} style={{position: 'absolute', top: 0, left: 0, width: '100%',
            transform: `translateY(${item.start}px)`, paddingBottom: item.index === rows.length - 1 ? 4 : 18}}>
          {divider && <p className="chat-time-divider num"><time dateTime={divider.iso}>{divider.text}</time></p>}
          {row.kind === 'notice' ? <NoticeRow notice={row.notice}/>
          : past.open.has(row.turn.message) ? <PastTurn turn={row.turn as ChatTurn}/>
          : <TurnView turn={row.turn as ChatTurn} conversation={state.conversation} actions={options.actions} offline={offline} approvals={approvals.cards(row.turn.run as string | undefined, !running(row.turn as ChatTurn))} botName={state.botName}/>}
        </div>; })}
      </div>
    </div>
    {!following && state.turns.length > 0 && <button className="history-latest" type="button"
      aria-label="Jump to latest" title="Jump to latest"
      onClick={() => virtual.scrollToEnd()}>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false"><path d="M12 5v14M5 12l7 7 7-7"/></svg>
    </button>}
  </>;
}

export function mount(container: HTMLElement, options: Options) {
  const root = createRoot(container);
  document.getElementById('write-approvals')?.replaceChildren();
  container.classList.add('react-history');
  // A viewport resize from the phone keyboard affects the shell, never the
  // noVNC iframe. Zoom remains available; do not treat pinch zoom as a keyboard.
  const viewport = window.visualViewport;
  const resize = () => {
    if (!viewport || viewport.scale !== 1) return;
    const root = document.documentElement;
    root.style.setProperty('--chat-viewport-height', `${viewport.height}px`);
    root.toggleAttribute('data-short-chat-viewport', viewport.height <= 500);
  };
  viewport?.addEventListener('resize', resize); resize();
  return {
    update(conversation: string, turns: Turn[], hasOlder: boolean, botNames: Record<string, string> = {}, botName: string | null = null) {
      root.render(<Conversation key={conversation} state={{conversation, turns, hasOlder, botNames, botName}} options={options}/>);
      // ADR 0178: the panes beside the chat follow the same turns.
      publishTurns(conversation, turns);
      // ADR 0305: Auto-read follows every turn of the open conversation, mounted or not.
      followTurns(conversation, turns as ChatTurn[]);
    },
    clear() { clearLocalNotices(); root.render(null); publishTurns('', []); },
  };
}

export {mountBots} from './bots';
export {mountRoutines} from './routines';
export {mountSkills} from './skills';

export {mountConnections} from './connections';


export {mountCompany} from './company';
export {mountSecurity} from './security';
export {mountConnectorCatalog} from './connector-catalog';
export {mountCompanyPlugins} from './company-plugins';
export {mountNetwork} from './network';
export {mountModelsPage} from './model-setup';
export {mountGroups} from './groups';
export {setFeatures} from './features';
// docs/editions.md (amendment of 2026-11-26): a page or a test harness that mounts a view without startApp records its
// offered slot entries.
export {offerSlots} from './slots';
export {mountRoomShell} from './rooms';
export {mountDesktopControls} from './desktop';
export {mountAuthShell, mountSessionRecovery} from './auth';
export {startChat} from './chat-controller';
export {startDesktop} from './desktop-controller';
export {setAgentLookup} from './agent-directory';
export {startApp} from './app';
// ADR 0224: the shell's answer on interactive pages; app.tsx sets it at start.
export {setPagesAllowed} from './page-preview';
// ADR 0305: the shell's company browser voice setting; app.tsx sets it at start.
export {setReadAloudCompany, mountReadAloudSettings} from './read-aloud';
export {setDictation, setWakeWordPolicy, mountDictationSettings} from './dictation';
export {setStreamingDictation} from './speech-stream';
export {mountVoiceSettings} from './voice-settings';
export {mountAlertCenter} from './alert-center';
export {mountAlertSettings} from './alert-settings';
export {mountSharedFile} from './shared-file';
export {resolveAlert} from './alerts';
export {mountVmRecovery} from './vm-recovery';
export {wireMobileNavigation} from './navigation';

export {mountAssistantShell} from './admin-assistant';
