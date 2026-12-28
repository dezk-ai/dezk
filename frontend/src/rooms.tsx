/* Rooms as chats (ADR 0133). A room is listed in the rail under the bots,
 * opens in the main column with the composer, and keeps its members, bots
 * and instructions in the right panel, as Grok Bot's group chats sit beside
 * bot chats. Membership and bot participation are the control plane's: every
 * change posts to it and gets the fresh snapshot back. The thread streams
 * from the chat edge under the chat token; a post is a publication to the
 * room's current members, and a room the viewer is not in answers not found. */
import {useCallback, useEffect, useRef, useState} from 'react';
import {createPortal, flushSync} from 'react-dom';
import {createRoot} from 'react-dom/client';
import {VIEW_OPENED} from './assistant-about';
import {clearSharedChatToken} from './chat-token';
import {accountInterval, onAccountChange} from './feed';
import {poll} from './polling';
import {CONTENT_FREE_ROOT, RegionBoundary} from './region-boundary';
import {formatRoute, parseRoute} from './route';
import {prefetchRoom} from './rooms/api';
import {RoomAvatar} from './rooms/avatar';
import {clearRoomCache, pruneRoomCache} from './rooms/cache';
import {RoomFacts, RoomSettingsModal} from './rooms/panel';
import {Browse, NewRoomModal, Rail} from './rooms/rail';
import {BOT_MAIN, SNAPSHOT_URL, type Done, type Open, type RoomsSnapshot, type Shared, type Targets, type Thread} from './rooms/types';
import {RoomView} from './rooms/view';

export type {PaneIconDrawn} from './rooms/pane';
export {ASKED_PER_POST, roomInitials, type Room, type RoomHeader, type RoomItem, type RoomPlace, type RoomsSnapshot} from './rooms/types';

/* ---------- the shell: portals into the rail, the main column and the panel ---------- */

function RoomShell({initial, csrf, targets}: {initial: RoomsSnapshot; csrf: string; targets: Targets}) {
  const [data, setData] = useState(initial);
  const [names, setNames] = useState<Record<string, string>>({});
  const [shared, setShared] = useState<Shared>({thread: null, token: '', state: null});
  const onThread = useCallback((thread: Thread | null, token: string, state: unknown) => setShared({thread, token, state}), []);
  // A room in the route reopens on reload; the route follows the open room
  // without a history entry (GUI sweep).
  const [open, setOpen] = useState<Open>(() => {
    const linked = parseRoute(location.hash).room;
    return linked && initial.rooms.some(item => item.id === linked && item.joined) ? {kind: 'room', id: linked} : null;
  });
  useEffect(() => {
    const next = formatRoute({...parseRoute(location.hash), room: open?.kind === 'room' ? open.id : null});
    if (next !== location.hash.replace(/^#/, '')) history.replaceState(null, '', next ? '#' + next : location.pathname + location.search);
  }, [open]);
  const [creating, setCreating] = useState(false);
  const createOpenerRef = useRef<Element | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsOpenRef = useRef(false);
  settingsOpenRef.current = settingsOpen;
  const settingsOpenerRef = useRef<Element | null>(null);
  const [notice, setNotice] = useState('');
  // The room's facts sit in the chat header, after its name; on a phone, under it.
  const head = document.querySelector<HTMLElement>('#overview .chat-head-sub');
  const [problem, setProblem] = useState<{text: string} | null>(null);
  const room = open?.kind === 'room' ? data.rooms.find(item => item.id === open.id && item.joined) || null : null;
  const headerAvatar = open?.kind === 'room' && room ? document.getElementById('chat-bot-avatar') : null;
  useEffect(() => {
    pruneRoomCache(new Set(data.rooms.filter(item => item.joined).map(item => item.id)));
  }, [data]);
  useEffect(() => {
    const clear = () => { clearRoomCache(); clearSharedChatToken(); };
    window.addEventListener('platform-signed-out', clear);
    window.addEventListener('pagehide', clear);
    return () => { window.removeEventListener('platform-signed-out', clear); window.removeEventListener('pagehide', clear); };
  }, []);
  const refresh = useCallback(async () => {
    try {
      const response = await fetch(SNAPSHOT_URL, {credentials: 'same-origin', headers: {'Accept': 'application/json'}});
      if (response.ok) setData(await response.json());
    } catch { /* the next poll tries again */ }
  }, []);
  // A minute keeps an idle page cheap; a rooms notice reads at once and the
  // timer becomes a safety net (ADR 0225).
  useEffect(() => {
    const poller = poll(refresh, {intervalMs: accountInterval(60_000), firstMs: 60_000, wakeOnShow: false, wakeOnFocus: false});
    const off = onAccountChange('rooms', () => poller.wake());
    return () => { poller.stop(); off(); };
  }, [refresh]);
  // Opening a room swaps the main column and the panel; a bot click swaps them back.
  const shownFor = useRef('');
  useEffect(() => {
    const showing = open !== null;
    if (!showing) { shownFor.current = ''; return; }
    for (const id of BOT_MAIN) { const element = document.getElementById(id); if (element) element.hidden = true; }
    targets.main.hidden = false;
    const line = document.getElementById('chat-bot-line'), status = document.getElementById('chat-status');
    if (line) { line.textContent = open.kind === 'room' ? (room?.name || 'Room') : 'Rooms'; line.hidden = false; }
    const avatar = document.getElementById('chat-bot-avatar'), link = document.getElementById('conversation-link');
    // The avatar's icon is the bots list's React portal: the room only covers
    // it. Replacing its content and pasting a copy back stranded the portal,
    // so the header kept the room's previous bot (2026-10-11).
    const saved = avatar ? {style: avatar.getAttribute('style')} : null, linkHidden = link?.hidden;
    if (avatar) { avatar.classList.add('room-avatar', 'room-avatar-host'); avatar.setAttribute('style', '--hue:var(--avatar-neutral)'); }
    if (link) link.hidden = true;
    if (status && open.kind !== 'room') status.textContent = '';
    targets.panel.hidden = true;
    shownFor.current = open.kind === 'room' && room ? room.id : '';
    document.body.classList.add('room-open');
    return () => {
      if (avatar && saved) { avatar.classList.remove('room-avatar', 'room-avatar-host'); if (saved.style === null) avatar.removeAttribute('style'); else avatar.setAttribute('style', saved.style); }
      if (link && linkHidden !== undefined) link.hidden = linkHidden;
      for (const id of BOT_MAIN) { const element = document.getElementById(id); if (element) element.hidden = false; }
      targets.main.hidden = true; targets.panel.hidden = true;
      document.body.classList.remove('room-open');
    };
  }, [open, room, targets]);
  const openKey = open?.kind === 'room' ? open.id : open?.kind || '';
  useEffect(() => {
    settingsOpenerRef.current = null;
    setSettingsOpen(false);
  }, [openKey]);
  // Closing the room hands the header back: the chat controller redraws its
  // conversation's bot, which the room's name had replaced (2026-10-11).
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open === null && wasOpen.current) window.dispatchEvent(new CustomEvent('platform-room-closed'));
    wasOpen.current = open !== null;
  }, [open]);
  const openCreateModal = useCallback(() => {
    const active = document.activeElement;
    if (active instanceof HTMLElement && active !== document.body && !document.getElementById('room-create-modal')?.contains(active)) {
      createOpenerRef.current = active;
    } else {
      createOpenerRef.current = null;
    }
    window.dispatchEvent(new CustomEvent('platform:close-drawer'));
    setNotice('');
    setProblem(null);
    setCreating(true);
  }, []);
  const closeCreateModal = useCallback((restoreFocus = false) => {
    const previous = createOpenerRef.current;
    createOpenerRef.current = null;
    setCreating(false);
    if (!restoreFocus) return;
    const restoreTarget = (el: HTMLElement) => {
      el.dataset.quietTooltip = '';
      try { el.focus({preventScroll: true}); }
      finally { delete el.dataset.quietTooltip; }
      return document.activeElement === el;
    };
    if (previous instanceof HTMLElement && previous !== document.body && previous.isConnected
      && !previous.closest('[hidden]') && previous.getClientRects().length > 0) {
      if (restoreTarget(previous)) return;
    }
    for (const selector of ['.rail-rooms-head button[aria-label="New room"]', '#new-room', '#open-navigation']) {
      const el = document.querySelector<HTMLElement>(selector);
      if (!el || el.closest('[hidden]') || el.getClientRects().length === 0) continue;
      if (restoreTarget(el)) return;
    }
  }, []);
  const closeSettings = useCallback((restoreFocus = false) => {
    const previous = settingsOpenerRef.current;
    settingsOpenerRef.current = null;
    setSettingsOpen(false);
    if (!restoreFocus) return;
    const restoreTarget = (el: HTMLElement) => {
      el.dataset.quietTooltip = '';
      try { el.focus({preventScroll: true}); }
      finally { delete el.dataset.quietTooltip; }
      return document.activeElement === el;
    };
    if (previous instanceof HTMLElement && previous !== document.body && previous.isConnected
      && !previous.closest('[hidden]') && previous.getClientRects().length > 0) {
      if (restoreTarget(previous)) return;
    }
    const fallback = document.querySelector<HTMLElement>('#show-panel');
    if (fallback && !fallback.closest('[hidden]') && fallback.getClientRects().length > 0) restoreTarget(fallback);
  }, []);
  useEffect(() => {
    const toggleSettings = (event: Event) => {
      if (open?.kind !== 'room' || !room) return;
      const preferred = (event as CustomEvent<{opener?: Element | null}>).detail?.opener;
      if (settingsOpenRef.current) {
        settingsOpenerRef.current = null;
        setSettingsOpen(false);
        return;
      }
      const candidate = preferred instanceof HTMLElement ? preferred : document.activeElement;
      settingsOpenerRef.current = candidate instanceof HTMLElement && candidate !== document.body ? candidate : null;
      window.dispatchEvent(new CustomEvent('platform:close-drawer'));
      setCreating(false);
      setSettingsOpen(true);
    };
    window.addEventListener('platform:room-settings', toggleSettings);
    return () => window.removeEventListener('platform:room-settings', toggleSettings);
  }, [open, room]);
  useEffect(() => {
    // A bot chosen in the rail, or a new bot, closes the room; the controller then draws its own view.
    // A view of an extension that a click opens closes the room too (VIEW_OPENED).
    const close = (event: Event) => {
      if ((event.target as Element).closest('#bot-list button, #new-bot, #admin-assistant-entry')) {
        createOpenerRef.current = null;
        settingsOpenerRef.current = null;
        setCreating(false);
        setSettingsOpen(false);
        setOpen(null);
      }
    };
    const opened = () => flushSync(() => {
      createOpenerRef.current = null;
      settingsOpenerRef.current = null;
      setCreating(false);
      setSettingsOpen(false);
      setOpen(null);
    });
    const drawerOpened = () => {
      createOpenerRef.current = null;
      settingsOpenerRef.current = null;
      setCreating(false);
      setSettingsOpen(false);
    };
    document.addEventListener('click', close, true);
    window.addEventListener(VIEW_OPENED, opened);
    window.addEventListener('platform:drawer-opened', drawerOpened);
    window.addEventListener('platform-open-beside', drawerOpened);
    return () => {
      document.removeEventListener('click', close, true);
      window.removeEventListener(VIEW_OPENED, opened);
      window.removeEventListener('platform:drawer-opened', drawerOpened);
      window.removeEventListener('platform-open-beside', drawerOpened);
    };
  }, []);
  // A review can name a joined room even when the rail search hides its button.
  useEffect(() => {
    const navigate = (event: Event) => {
      const roomId = (event as CustomEvent<{room?: unknown}>).detail?.room;
      if (typeof roomId !== 'string' || !data.rooms.some(item => item.id === roomId && item.joined)) return;
      setNotice(''); setProblem(null); setOpen({kind: 'room', id: roomId});
    };
    window.addEventListener('platform:open-room', navigate);
    return () => window.removeEventListener('platform:open-room', navigate);
  }, [data.rooms]);
  const setStatus = (text: string) => { const status = document.getElementById('chat-status'); if (status && open?.kind === 'room') status.textContent = text; };
  const done: Done = (snapshot, text, target) => {
    createOpenerRef.current = null;
    setCreating(false);
    setData(snapshot);
    setNotice(text);
    setProblem(null);
    if (target) setOpen({kind: 'room', id: target.id});
  };
  // A refusal stays on screen, outside the scrolled thread, until dismissed or replaced.
  const fail = (text: string) => setProblem({text});
  useEffect(() => { if (!notice) return; const timer = setTimeout(() => setNotice(''), 8000); return () => clearTimeout(timer); }, [notice]);
  return <>
    {createPortal(<Rail data={data} open={open} creating={creating} onOpen={next => { setNotice(''); setProblem(null); setOpen(next); }}
      onCreate={openCreateModal} onPrefetch={data.chat ? prefetchRoom : undefined}/>, targets.rail)}
    {creating && createPortal(<NewRoomModal data={data} csrf={csrf} onDone={done} onClose={closeCreateModal}/>, document.body)}
    {problem && createPortal(<div className="room-problem" role="alert">
      <span>{problem.text}</span>
      <button type="button" className="ghost small" aria-label="Dismiss" onClick={() => setProblem(null)}>×</button>
    </div>, document.body)}
    {createPortal(<>
      {notice && <p className="muted small room-notice-bar" role="status">{notice}</p>}
      {open?.kind === 'browse' && <Browse data={data} csrf={csrf} onDone={done} onError={fail}/>}
      {room && <RegionBoundary name="This room" resetKey={room.id}>
        <RoomView room={room} data={data} csrf={csrf} onDone={done} onError={fail} setStatus={setStatus} onBots={setNames} onThread={onThread}/></RegionBoundary>}
      {open?.kind === 'room' && !room && <p className="muted">This room is no longer available to you.</p>}
    </>, targets.main)}
    {room && head && createPortal(<RoomFacts room={room} thread={shared.thread?.room.id === room.id ? shared.thread : null}/>, head)}
    {room && headerAvatar && createPortal(<RoomAvatar room={room} thread={shared.thread?.room.id === room.id ? shared.thread : null}/>, headerAvatar)}
    {room && settingsOpen && createPortal(<RoomSettingsModal room={room} data={data} csrf={csrf} names={names}
      shared={shared.thread?.room.id === room.id ? shared : {thread: null, token: shared.token, state: null}}
      onDone={done} onError={fail} onLeft={() => { settingsOpenerRef.current = null; setSettingsOpen(false); setOpen(null); }}
      onStatus={setStatus} onClose={closeSettings}/>, document.body)}
  </>;
}

export function mountRoomShell(targets: Targets, snapshot: RoomsSnapshot, csrf: string) {
  const host = document.createElement('div');
  host.hidden = true;
  document.body.appendChild(host);
  const root = createRoot(host, CONTENT_FREE_ROOT);
  root.render(<RegionBoundary name="The room list" into={targets.rail}><RoomShell initial={snapshot} csrf={csrf} targets={targets}/></RegionBoundary>);
  return {clear() { clearRoomCache(); clearSharedChatToken(); root.render(null); host.remove(); }};
}
