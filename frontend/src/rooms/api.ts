/* Control-plane actions, chat token authorization, own-bot loading, and SSE thread streaming for rooms. */
import {useCallback, useEffect, useRef, useState} from 'react';
import {clearSharedChatToken, getSharedChatToken, setSharedChatToken, sharedChatAuthorize} from '../chat-token';
import {clientVersion, pageCsrf, post, retry, sleep, type ClientError} from '../client';
import {
  deleteCachedRoomThread,
  deleteRoomPrefetch,
  getCachedRoomThread,
  getRoomPrefetch,
  isRoomCacheFresh,
  setCachedRoomThread,
  setRoomPrefetch,
} from './cache';
import type {OwnBot, RoomsSnapshot, Thread} from './types';

export function useChatToken(csrf: string, wanted: boolean) {
  const [token, setToken] = useState<string | null>(() => (wanted ? getSharedChatToken() || null : null));
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!wanted || token) return;
    const shared = getSharedChatToken();
    if (shared) { setToken(shared); return; }
    let live = true;
    sharedChatAuthorize(() => retry(
      () => post<{csrf: string}>('/chat/authorize', pageCsrf() || csrf, {authorization: true, body: {}}),
      {
        active: () => live,
        delay: (error, attempts) => error.status === 429 && attempts < 10 ? 1000
          : (error.status || 0) >= 500 && attempts < 10 ? 3000 : null,
      },
    ))
      .then(result => {
        if (!live) return;
        setSharedChatToken(result.csrf);
        setToken(result.csrf);
      })
      .catch(err => {
        if ((err as ClientError)?.signedOut) {
          clearSharedChatToken();
          window.dispatchEvent(new Event('platform-signed-out'));
        }
        if (live) setFailed(true);
      });
    return () => { live = false; };
  }, [csrf, wanted, token]);
  return {token, failed, reset: () => { clearSharedChatToken(); setToken(null); }};
}

/** Read-only intent prefetch for a joined room; strictly validates response shape before caching. */
export function prefetchRoom(roomId: string): void {
  const token = getSharedChatToken();
  if (!token || isRoomCacheFresh(roomId) || getRoomPrefetch(roomId)) return;
  const flight = post<unknown>('/chat/api/room_history', token, {body: {room: roomId}})
    .then(value => {
      const candidate = value as Partial<Thread> | null;
      if (candidate && candidate.room?.id === roomId && Array.isArray(candidate.posts) && Array.isArray(candidate.pending)) {
        if (getRoomPrefetch(roomId) !== flight || getSharedChatToken() !== token) return null;
        const valid = candidate as Thread;
        setCachedRoomThread(roomId, valid);
        return valid;
      }
      return null;
    })
    .catch(err => {
      if ((err as ClientError)?.signedOut) {
        clearSharedChatToken();
        window.dispatchEvent(new Event('platform-signed-out'));
      }
      return null;
    })
    .finally(() => {
      if (getRoomPrefetch(roomId) === flight) deleteRoomPrefetch(roomId);
    });
  setRoomPrefetch(roomId, flight);
}

/** A control-plane room action: the form fields, answered with the notice and the fresh snapshot. */
export async function act(url: string, csrf: string, fields: Record<string, string | string[]>): Promise<{notice: string; snapshot: RoomsSnapshot}> {
  const body = new URLSearchParams();
  body.set('csrfmiddlewaretoken', csrf);
  for (const [key, value] of Object.entries(fields))
    for (const item of Array.isArray(value) ? value : [value]) body.append(key, item);
  const response = await fetch(url, {method: 'POST', credentials: 'same-origin', body,
    headers: {'Accept': 'application/json', 'X-CSRFToken': csrf, 'X-Client-Version': clientVersion}});
  if (response.status === 404) throw new Error('That is no longer available to you.');
  if (!response.ok) {
    // Say what the server said.
    const parsed = await response.json().catch(() => null) as {error?: unknown} | null;
    throw new Error(typeof parsed?.error === 'string' && parsed.error ? parsed.error : 'The change was not accepted. Try again.');
  }
  return response.json();
}

/** The member's own bots, not ones shared with them, or null while loading;
 * `failed` when the list could not be read, which is not the same as none. */
export function useOwnBots(token: string | null) {
  const [mine, setMine] = useState<OwnBot[] | null>(null);
  const [failed, setFailed] = useState(false), [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!token) return;
    let live = true;
    setFailed(false);
    post<OwnBot[]>('/chat/api/bots', token)
      .then(list => { if (live) setMine(list.filter(item => !item.shared)); })
      .catch(err => {
        if ((err as ClientError)?.signedOut) {
          clearSharedChatToken();
          window.dispatchEvent(new Event('platform-signed-out'));
        }
        if (live) { setMine(null); setFailed(true); }
      });
    return () => { live = false; };
  }, [token, attempt]);
  return {list: mine, failed, retry: () => setAttempt(n => n + 1)};
}

export function useRoomStream({
  roomId, roomJoined, token, chatFailed, chatEnabled, onResetToken, setStatus,
}: {
  roomId: string;
  roomJoined: boolean;
  token: string;
  chatFailed: boolean;
  chatEnabled: boolean;
  onResetToken: () => void;
  setStatus: (text: string) => void;
}) {
  const [state, setState] = useState<{roomId: string; thread: Thread | null}>(() => ({
    roomId,
    thread: getCachedRoomThread(roomId),
  }));
  const latest = useRef({roomJoined, onResetToken, setStatus});
  latest.current = {roomJoined, onResetToken, setStatus};

  // Derive synchronously when switching rooms so frame 0 paints cached data (or empty) without flashing the prior room.
  const thread = state.roomId === roomId ? state.thread : getCachedRoomThread(roomId);

  const setThread = useCallback((next: Thread | null | ((current: Thread | null) => Thread | null)) => {
    setState(previous => {
      const base = previous.roomId === roomId ? previous.thread : getCachedRoomThread(roomId);
      const resolved = typeof next === 'function' ? next(base) : next;
      if (resolved && resolved.room.id === roomId) setCachedRoomThread(roomId, resolved);
      return {roomId, thread: resolved};
    });
  }, [roomId]);

  useEffect(() => {
    const cached = getCachedRoomThread(roomId);
    setState({roomId, thread: cached});
    let live = true;
    const inFlight = getRoomPrefetch(roomId);
    if (!cached && inFlight) {
      void inFlight.then(prefetched => {
        if (live && prefetched) {
          setState(previous => previous.roomId === roomId && !previous.thread ? {roomId, thread: prefetched} : previous);
        }
      });
    }
    return () => { live = false; };
  }, [roomId]);

  useEffect(() => {
    if (!chatEnabled) { latest.current.setStatus('Chat unavailable'); return; }
    if (!token) { latest.current.setStatus(chatFailed ? 'Chat access is not available for this sign-in.' : 'Opening…'); return; }
    // A room this view already streamed that now answers "not found"
    // removed this member; that is said at once, not after half a minute of "Opening…".
    let stopped = false, failures = 0, missing = 0, streamed = false;
    const controller = {current: null as AbortController | null};
    (async () => {
      while (!stopped) {
        controller.current = new AbortController();
        try {
          const response = await fetch('/chat/api/room_stream', {method: 'POST', credentials: 'same-origin', signal: controller.current.signal,
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': token, 'X-Client-Version': clientVersion}, body: JSON.stringify({room: roomId})});
          if (stopped) return;
          if (response.status === 503) { latest.current.setStatus('Waiting for a free connection…'); await sleep(3000); continue; }
          if (response.status === 401 || response.redirected) {
            clearSharedChatToken();
            window.dispatchEvent(new Event('platform-signed-out'));
            return;
          }
          if (response.status === 403) { latest.current.onResetToken(); return; }
          // A room just created or joined reaches the chat service a moment later.
          if (response.status === 404 && streamed) {
            deleteCachedRoomThread(roomId);
            setState({roomId, thread: null});
            latest.current.setStatus('You are no longer in this room.');
            return;
          }
          if (response.status === 404 && latest.current.roomJoined && ++missing <= 20) { latest.current.setStatus('Opening…'); await sleep(1500); continue; }
          if (!response.ok) {
            if (response.status === 404) {
              deleteCachedRoomThread(roomId);
              setState({roomId, thread: null});
            }
            latest.current.setStatus(response.status === 404 ? 'This room is not available to you.' : 'Unable to open the room.');
            return;
          }
          streamed = true;
          const reader = response.body!.getReader(), decoder = new TextDecoder(); let buffer = '';
          while (!stopped) {
            const {done, value} = await reader.read();
            if (stopped || done) break;
            failures = 0;
            buffer += decoder.decode(value, {stream: true});
            let at;
            while ((at = buffer.indexOf('\n\n')) >= 0) {
              const event = buffer.slice(0, at); buffer = buffer.slice(at + 2);
              if (event.startsWith('data: ')) {
                const parsed = JSON.parse(event.slice(6)) as Thread;
                setCachedRoomThread(roomId, parsed);
                setState({roomId, thread: parsed});
                latest.current.setStatus('Live');
              }
            }
          }
        } catch (exc) {
          if (stopped || (exc as Error).name === 'AbortError') return;
          latest.current.setStatus('Connection interrupted. Reconnecting…');
        }
        failures = Math.min(failures + 1, 8);
        await sleep(Math.min(30_000, 1500 * 2 ** (failures - 1)));
      }
    })();
    return () => { stopped = true; controller.current?.abort(); };
  }, [roomId, token, chatFailed, chatEnabled]);

  return {thread, setThread};
}
