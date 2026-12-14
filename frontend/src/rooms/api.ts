/* Control-plane actions, chat token authorization, own-bot loading, and SSE thread streaming for rooms. */
import {useEffect, useRef, useState} from 'react';
import {clientVersion, post, sleep} from '../client';
import type {OwnBot, RoomsSnapshot, Thread} from './types';

export function useChatToken(csrf: string, wanted: boolean) {
  const [token, setToken] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!wanted || token) return;
    let live = true;
    post<{csrf: string}>('/chat/authorize', csrf, {authorization: true, body: {}})
      .then(result => { if (live) setToken(result.csrf); })
      .catch(() => { if (live) setFailed(true); });
    return () => { live = false; };
  }, [csrf, wanted, token]);
  return {token, failed, reset: () => setToken(null)};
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
      .catch(() => { if (live) { setMine(null); setFailed(true); } });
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
  const [thread, setThread] = useState<Thread | null>(null);
  const latest = useRef({roomJoined, onResetToken, setStatus});
  latest.current = {roomJoined, onResetToken, setStatus};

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
          if (response.status === 503) { latest.current.setStatus('Waiting for a free connection…'); await sleep(3000); continue; }
          if (response.status === 403) { latest.current.onResetToken(); return; }
          // A room just created or joined reaches the chat service a moment later.
          if (response.status === 404 && streamed) { setThread(null); latest.current.setStatus('You are no longer in this room.'); return; }
          if (response.status === 404 && latest.current.roomJoined && ++missing <= 20) { latest.current.setStatus('Opening…'); await sleep(1500); continue; }
          if (!response.ok) { latest.current.setStatus(response.status === 404 ? 'This room is not available to you.' : 'Unable to open the room.'); return; }
          streamed = true;
          const reader = response.body!.getReader(), decoder = new TextDecoder(); let buffer = '';
          while (!stopped) {
            const {done, value} = await reader.read();
            if (done) break;
            failures = 0;
            buffer += decoder.decode(value, {stream: true});
            let at;
            while ((at = buffer.indexOf('\n\n')) >= 0) {
              const event = buffer.slice(0, at); buffer = buffer.slice(at + 2);
              if (event.startsWith('data: ')) { setThread(JSON.parse(event.slice(6))); latest.current.setStatus('Live'); }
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
