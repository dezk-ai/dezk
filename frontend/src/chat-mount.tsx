import {createRoot} from 'react-dom/client';
import {flushSync} from 'react-dom';
import {createRef, useCallback, useEffect, useImperativeHandle, useLayoutEffect, useMemo, useRef, useState, type Ref} from 'react';
import {useVirtualizer, observeElementRect, type Virtualizer} from '@tanstack/react-virtual';
import {runningOf, type Turn} from './history';
import {JobQuestionRow, publishChatQuestions, questionKey, useJobQuestions, type JobQuestion} from './background-question';
import {TurnView, focusTurn, running, type ChatTurn, type TurnActions} from './turn';
import {useApprovals} from './approvals';
import {useServiceUnavailable} from './service-health';
import {publishTurns} from './panes';
import {CONTENT_FREE_ROOT, RegionBoundary} from './region-boundary';
import {JumpToLatestButton} from './jump-to-latest';
import {followTurns} from './read-aloud';
import {turnsAt, useMoment} from './moment';
import {dayLabel, timeOfDay} from './time';
import {Said, YOU} from './speaker';
import {messageText} from './text';
import {clearLocalNotices, useLocalNotices, type LocalNotice} from './command-notices';
import {clearRecap, recapOf, useRecapState, type RecapItem} from './recap';
import {RecapLine} from './recap-line';

type Options = {actions: TurnActions; loadOlder: () => Promise<void>};
type State = {conversation: string; turns: Turn[]; hasOlder: boolean; botNames: Record<string, string>; botName?: string | null; botId?: string | null; loading?: boolean};

// Bounded per-turn measured height cache (in-memory only, cleared on sign-out and unload)
// so revisiting an agent estimates exact row heights and starts at the bottom on frame 1.
const MAX_MEASURED_HEIGHTS = 512;
const DEFAULT_ROW_HEIGHT = 260;
const DEFAULT_NOTICE_HEIGHT = 64;
const measuredHeights = new Map<string, number>();
let lastScrollRect = {width: 0, height: 0};

function rememberHeight(key: string, height: number) {
  if (height <= 0) return;
  if (measuredHeights.has(key)) measuredHeights.delete(key);
  measuredHeights.set(key, height);
  while (measuredHeights.size > MAX_MEASURED_HEIGHTS) {
    const oldest = measuredHeights.keys().next().value;
    if (oldest === undefined) break;
    measuredHeights.delete(oldest);
  }
}

if (typeof window !== 'undefined') {
  const clearMeasured = () => { measuredHeights.clear(); };
  window.addEventListener('platform-signed-out', clearMeasured);
  window.addEventListener('pagehide', clearMeasured);
}

const observeChatRect: typeof observeElementRect = (instance, callback) =>
  observeElementRect(instance, rect => {
    if (rect.height > 0 && rect.width > 0) lastScrollRect = {width: rect.width, height: rect.height};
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

type Row = {kind: 'turn'; turn: Turn} | {kind: 'notice'; notice: LocalNotice} | {kind: 'question'; item: JobQuestion};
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

// Default height of the "Where was I" bar and the space around it (appearance.css).
const RECAP_ROOM = 56;

type ApprovalsHandle = ReturnType<typeof useApprovals>;
type Reveal = (message: string) => boolean;

function Conversation({state: live, options, approvals, offline, reveal, onCommitted}: {
    state: State; options: Options; approvals: ApprovalsHandle; offline: boolean; reveal: Ref<Reveal>; onCommitted?: () => void}) {
  // ADR 0178: at a moment in the past the chat shows what existed then.
  const moment = useMoment();
  const past = turnsAt(live.turns, moment);
  useLayoutEffect(() => { onCommitted?.(); }, [live.turns.length, onCommitted]);
  const state = moment === null ? live : {...live, turns: past.turns};
  const scroll = useRef<HTMLDivElement>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [following, setFollowing] = useState(true);
  // The start marker sits above the scrolling list, so it says so only while the list is at its top;
  // deeper in a conversation it would otherwise claim the thread starts above the current message.
  const [atStart, setAtStart] = useState(true);
  // Whether the list followed the latest message when a full page or Admin modal
  // covered it; returning puts it back there (GUI sweep).
  const followed = useRef(true);
  const followingRef = useRef(true);
  const chatHiddenRef = useRef(false);
  const chatDirtyWhileHiddenRef = useRef(false);
  const initialized = useRef(false);
  const notices = useLocalNotices(state.conversation);
  const stoppable = runningOf(state.turns);
  // ADR 0316 amendment of 2026-12-28: the questions that this agent's jobs ask now stand after the last message.
  const jobQuestions = useJobQuestions(state.conversation);
  const rows = useMemo<Row[]>(() => [...withNotices(state.turns, notices, moment),
    ...(moment === null ? jobQuestions : []).map(item => ({kind: 'question' as const, item}))], [state.turns, notices, moment, jobQuestions]);
  useEffect(() => {
    publishChatQuestions(state.conversation, moment === null ? jobQuestions.map(item => questionKey(item.question)) : []);
    return () => publishChatQuestions('', []);
  }, [state.conversation, moment, jobQuestions]);
  const key = useCallback((index: number) => { const row = rows[index]; return row.kind === 'turn' ? row.turn.message
    : row.kind === 'notice' ? 'notice-' + row.notice.id : 'question-' + questionKey(row.item.question); }, [rows]);
  // The owner (2026-10-19, phone): the start marker scrolls with the messages, so it takes no row once
  // the reader has scrolled away from the start.
  const START = state.hasOlder ? 0 : 44;
  const estimateSize = useCallback((index: number) => {
    const row = rows[index];
    if (!row) return DEFAULT_ROW_HEIGHT;
    return row.kind === 'turn' ? (measuredHeights.get(row.turn.message) ?? DEFAULT_ROW_HEIGHT) : DEFAULT_NOTICE_HEIGHT;
  }, [rows]);
  const initialRect = useMemo(() => (lastScrollRect.height > 0 ? lastScrollRect : {width: 800, height: 700}), []);
  const initialOffset = useMemo(() => {
    if (!rows.length) return 0;
    let total = START;
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i];
      total += row.kind === 'turn' ? (measuredHeights.get(row.turn.message) ?? DEFAULT_ROW_HEIGHT) : DEFAULT_NOTICE_HEIGHT;
    }
    return Math.max(0, total - initialRect.height);
  }, []);
  const measureElement = useCallback((element: Element, entry: ResizeObserverEntry | undefined, instance: Virtualizer<HTMLDivElement, Element>) => {
    const index = instance.indexFromElement(element);
    const itemKey = String(instance.options.getItemKey(index));
    if (entry?.borderBoxSize?.[0]) {
      const size = Math.round(entry.borderBoxSize[0].blockSize);
      if (size > 0) { rememberHeight(itemKey, size); return size; }
    }
    if (entry?.contentRect?.height) {
      const size = Math.round(entry.contentRect.height);
      if (size > 0) { rememberHeight(itemKey, size); return size; }
    }
    // During React's synchronous ref attach (`entry` is undefined), avoid calling
    // offsetHeight (which forces N synchronous layout reflows interleaved with DOM mutations).
    // ResizeObserver delivers exact borderBoxSize for all mounted items in one pass before paint.
    const cached = instance.itemSizeCache.get(itemKey) ?? measuredHeights.get(itemKey);
    if (cached !== undefined) return cached;
    return instance.options.estimateSize(index);
  }, []);
  // ADR 0106 amendment (Proposed): the line lies over the end of the list, which gets the same room.
  const recapState = useRecapState();
  const recap = useMemo(() => moment === null && recapState.visit?.conversation === live.conversation
    ? recapOf(live.turns, live.hasOlder, recapState, approvals.waiting) : null,
    [moment, live.conversation, live.turns, live.hasOlder, recapState, approvals.waiting]);
  const [recapRoom, setRecapRoom] = useState(RECAP_ROOM);
  const recapEl = useRef<HTMLDivElement | null>(null);
  const recapActive = !!recap;
  const recapKey = recapState.visit ? `${recapState.visit.conversation}:${recapState.visit.until}:${recapState.visit.asked}` : '';
  useLayoutEffect(() => {
    const el = recapEl.current;
    if (!recapActive || !el) return;
    const measure = () => {
      const next = Math.ceil(el.getBoundingClientRect().height) + 16;
      setRecapRoom(prev => prev === next ? prev : next);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [recapActive]);
  const virtual = useVirtualizer({count: rows.length, getScrollElement: () => scroll.current,
    estimateSize, getItemKey: key, overscan: 4, paddingStart: START, paddingEnd: recap ? recapRoom : 0,
    initialRect, initialOffset, measureElement,
    anchorTo: 'end', followOnAppend: true, scrollEndThreshold: 64,
    observeElementRect: observeChatRect,
    onChange: instance => {
      const atEnd = instance.isAtEnd();
      followingRef.current = atEnd;
      setFollowing(atEnd);
      setAtStart((instance.scrollOffset ?? 0) <= 8);
    },
  });
  // The list draws only the turns near the reader; a turn that is loaded but not drawn has no element to scroll to.
  useImperativeHandle(reveal, () => message => {
    const index = rows.findIndex(row => row.kind === 'turn' && row.turn.message === message);
    if (index < 0) return false;
    virtual.scrollToIndex(index, {align: 'center'});
    return true;
  }, [rows, virtual]);
  useEffect(() => {
    if (chatHiddenRef.current) chatDirtyWhileHiddenRef.current = true;
  }, [state.turns]);
  useEffect(() => {
    const el = scroll.current;
    const onScroll = () => { if (chatHiddenRef.current) chatDirtyWhileHiddenRef.current = true; };
    const hidden = () => {
      followed.current = followingRef.current;
      chatHiddenRef.current = true;
      chatDirtyWhileHiddenRef.current = false;
    };
    const shown = () => {
      chatHiddenRef.current = false;
      if (followed.current && (chatDirtyWhileHiddenRef.current || !followingRef.current)) {
        chatDirtyWhileHiddenRef.current = false;
        requestAnimationFrame(() => { if (followed.current && !virtual.isAtEnd()) virtual.scrollToEnd(); });
      }
    };
    el?.addEventListener('scroll', onScroll, {passive: true});
    window.addEventListener('platform-chat-hidden', hidden);
    window.addEventListener('platform-chat-shown', shown);
    return () => {
      el?.removeEventListener('scroll', onScroll);
      window.removeEventListener('platform-chat-hidden', hidden);
      window.removeEventListener('platform-chat-shown', shown);
    };
  }, [virtual]);
  useLayoutEffect(() => {
    if (initialized.current) virtual.scrollToEnd();
  }, [moment, virtual]);
  useLayoutEffect(() => {
    if (!initialized.current && state.turns.length) {
      initialized.current = true; virtual.scrollToEnd();
    }
  }, [state.turns, virtual]);
  // A line that comes after the first paint leaves the text where it is: the list can hold an older end position that
  // it writes again when it gets more room. New turns still scroll as they do without the line, and so does /recap.
  const newest = state.turns.at(-1)?.message, shown = useRef<string | undefined>(undefined);
  const lined = !!recap, asked = !!recapState.visit?.asked;
  useLayoutEffect(() => {
    if (lined && shown.current && shown.current === newest && scroll.current) {
      if (!asked) scroll.current.scrollTop = virtual.scrollOffset ?? scroll.current.scrollTop;
      else if (followingRef.current) virtual.scrollToEnd();
    }
    shown.current = newest;
  }, [lined, asked, newest, recapRoom, virtual]);
  function openRecapItem(to: RecapItem['to'], opener: HTMLElement) {
    if (to === 'routines') {
      window.dispatchEvent(new CustomEvent('platform:bot-edit', {detail: {section: 'routines', opener}}));
      return;
    }
    const index = rows.findIndex(row => row.kind === 'turn' && row.turn.message === to.message);
    if (index < 0) return;
    const block = to.end ? 'end' : 'start';
    virtual.scrollToIndex(index, {align: block});
    // The list draws only the rows near the reader, so the turn can come a few frames later. The rows around it get
    // their real heights then, and the turn takes its place clear of the header and the line (appearance.css).
    let frames = 30;
    const show = () => {
      const turn = scroll.current?.querySelector<HTMLElement>(`article.chat-turn[data-message="${to.message}"]`);
      if (turn) {
        focusTurn(turn);
        requestAnimationFrame(() => requestAnimationFrame(() => turn.scrollIntoView({block})));
      } else if (--frames) requestAnimationFrame(show);
    };
    show();
  }
  async function older() {
    if (loading) return;
    setLoading(true); setError('');
    try { await options.loadOlder(); }
    catch { setError('Older messages could not be loaded. Try again.'); }
    finally { setLoading(false); }
  }
  useEffect(() => {
    const onFocus = (event: Event) => {
      const target = (event as CustomEvent<string>).detail;
      const index = rows.findIndex(row => row.kind === 'question' && questionKey(row.item.question) === target);
      if (index < 0) return;
      window.dispatchEvent(new CustomEvent('platform:close-drawer'));
      virtual.scrollToIndex(index, {align: 'end'});
      requestAnimationFrame(() => {
        const el = scroll.current?.querySelector<HTMLElement>(`[data-question="${CSS.escape(target)}"]`);
        el?.focus();
      });
    };
    window.addEventListener('platform:focus-question', onFocus);
    return () => window.removeEventListener('platform:focus-question', onFocus);
  }, [rows, virtual]);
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
          : row.kind === 'question' ? options.actions.answerQuestion && <JobQuestionRow conversation={state.conversation} item={row.item} disabled={offline} answer={options.actions.answerQuestion} stop={options.actions.stopJob}/>
          : past.open.has(row.turn.message) ? <PastTurn turn={row.turn as ChatTurn}/>
          : <TurnView turn={row.turn as ChatTurn} conversation={state.conversation} actions={options.actions} offline={offline} approvals={approvals.cards(row.turn.run as string | undefined, !running(row.turn as ChatTurn))} botName={state.botName} botId={state.botId} waitsBehind={!!stoppable && row.turn.state === 'queued' && row.turn.outcome === 'incomplete' && row.turn !== stoppable} isLast={moment === null && row.turn.message === state.turns.at(-1)?.message}/>}
        </div>; })}
      </div>
    </div>
    {recap && <RecapLine key={recapKey} recap={recap} barRef={recapEl} open={openRecapItem} onClose={() => scroll.current?.focus({preventScroll: true})}/>}
    {!following && state.turns.length > 0 && <JumpToLatestButton style={recap ? {bottom: recapRoom + 6} : undefined} onClick={() => virtual.scrollToEnd()}/>}
  </>;
}

function ChatShell({state, options, reveal, onCommitted}: {state: State; options: Options; reveal: Ref<Reveal>; onCommitted?: () => void}) {
  const offline = useServiceUnavailable();
  const approvals = useApprovals(state.conversation, state.botNames, offline, state.botName);
  if (state.loading) return null;
  return <Conversation key={state.conversation} state={state} options={options} approvals={approvals} offline={offline} reveal={reveal} onCommitted={onCommitted}/>;
}

export function mount(container: HTMLElement, options: Options) {
  const root = createRoot(container, CONTENT_FREE_ROOT);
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
  const clearLoading = () => { delete container.dataset.loading; };
  let lastBotNames: Record<string, string> = {};
  let lastConversation = '';
  let isLoading = false;
  const reveal = createRef<Reveal>();
  const draw = (state: State, onCommitted?: () => void) => root.render(<RegionBoundary name="This conversation" resetKey={state.conversation} onStopped={clearLoading}>
    <ChatShell state={state} options={options} reveal={reveal} onCommitted={onCommitted}/></RegionBoundary>);
  return {
    update(conversation: string, turns: Turn[], hasOlder: boolean, botNames: Record<string, string> = {}, botName: string | null = null, fromCache = false, botId: string | null = null) {
      lastBotNames = botNames;
      const switching = !fromCache && (isLoading || lastConversation !== conversation);
      isLoading = false;
      lastConversation = conversation;
      container.dataset.hasTurns = turns.length > 0 ? 'true' : 'false';
      const commit = () => draw({conversation, turns, hasOlder, botNames, botName, botId}, clearLoading);
      if (switching) flushSync(commit); else commit();
      // ADR 0178: the panes beside the chat follow the same turns.
      publishTurns(conversation, turns);
      // ADR 0305: Auto-read follows every admitted turn of the open conversation, skipping stale SWR snapshots and client-only optimistic placeholders.
      if (!fromCache) followTurns(conversation, (turns as ChatTurn[]).filter(turn => !turn.optimistic));
    },
    /** Scrolls to a loaded turn, so that the list draws it. Returns whether the row is in view state. */
    reveal(message: string): boolean { return reveal.current?.(message) ?? false; },
    confirmTurns(conversation: string, turns: Turn[]) {
      followTurns(conversation, (turns as ChatTurn[]).filter(turn => !turn.optimistic));
    },
    loading() {
      isLoading = true;
      lastConversation = '';
      container.dataset.loading = 'true';
      delete container.dataset.hasTurns;
      clearLocalNotices();
      // Keep ChatShell mounted across cold agent switches so useApprovals stays alive
      // without restarting /approvals polling on every switch.
      draw({conversation: '', turns: [], hasOlder: false, botNames: lastBotNames, botName: null, botId: null, loading: true});
      publishTurns('', []);
    },
    clear() { isLoading = false; lastConversation = ''; lastBotNames = {}; delete container.dataset.loading; delete container.dataset.hasTurns; clearLocalNotices(); clearRecap(); root.render(null); publishTurns('', []); },
  };
}
