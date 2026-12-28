/* Active room conversation view: coordinates chat token, SSE stream, post sending, timeline, and composer. */
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type UIEvent} from 'react';
import {post, type ClientError} from '../client';
import {RegionBoundary} from '../region-boundary';
import {reportRoomFolder} from '../room-file-pane';
import {useChatToken, useRoomStream} from './api';
import {RoomComposer, type RoomComposerHandle} from './composer';
import {RoomTimeline} from './timeline';
import {ASKED_PER_POST, rememberAsks, rememberedAsks, roomHeader, type Done, type OnError, type Post, type Room, type RoomsSnapshot, type Thread, type ThreadBot} from './types';

export function RoomView({room, data, csrf, onDone, onError, setStatus, onBots, onThread}: {room: Room; data: RoomsSnapshot; csrf: string;
    onDone: Done; onError: OnError; setStatus: (text: string) => void; onBots: (names: Record<string, string>) => void;
    onThread: (thread: Thread | null, token: string, state: unknown) => void}) {
  const chat = useChatToken(csrf, data.chat);
  const token = chat.token || '';
  const {thread, setThread} = useRoomStream({
    roomId: room.id, roomJoined: room.joined, token, chatFailed: chat.failed, chatEnabled: data.chat,
    onResetToken: chat.reset, setStatus,
  });
  // An open room file pane follows the live folder.
  useEffect(() => { if (thread?.folder) reportRoomFolder(room.id, thread.folder.files); }, [thread, room.id]);
  const [asks, setAsks] = useState<string[]>([]), [busy, setBusy] = useState(false), [error, setError] = useState('');
  // ADR 0178: "Ask another bot about this" quotes one posted answer to one bot.
  const [quote, setQuote] = useState<Post | null>(null);
  // ADR 0178: a phone shows the chips as an "Ask bots (n)" checklist.
  const [checklist, setChecklist] = useState(false);
  // The answer whose "Ask another bot" menu is open, and whether the chips are the remembered choice.
  const [handoff, setHandoff] = useState<string | null>(null), [remembered, setRemembered] = useState(false);
  // The answer whose facts are open.
  const [more, setMore] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const composerRef = useRef<RoomComposerHandle>(null);
  const activeRoomRef = useRef(room.id);
  activeRoomRef.current = room.id;

  useEffect(() => {
    const last = rememberedAsks(room.id);
    setAsks(last); setRemembered(last.length > 0);
    setQuote(null); setHandoff(null); setMore(null); setBusy(false); setError('');
  }, [room.id]);

  // As in the chat, the view follows new posts only while the reader is within 64 px of the end.
  const following = useRef(true), [unseen, setUnseen] = useState(false);
  const toEnd = useCallback(() => { following.current = true; setUnseen(false); end.current?.scrollIntoView({block: 'end'}); }, []);
  const onScroll = useCallback((event: UIEvent<HTMLElement>) => {
    const {scrollHeight, clientHeight, scrollTop} = event.currentTarget;
    following.current = scrollHeight - clientHeight - scrollTop <= 64;
    if (following.current) setUnseen(false);
  }, []);
  // The count of posts stays the same in a long room, because one read holds only the newest ones.
  const newest = thread?.posts.at(-1)?.sequence ?? -1, lastNewest = useRef(newest);
  useLayoutEffect(() => { following.current = true; setUnseen(false); }, [room.id]);
  useLayoutEffect(() => {
    if (following.current) toEnd();
    // A refused post takes its placeholder away; that is not a new message.
    else if (newest > lastNewest.current) setUnseen(true);
    lastNewest.current = newest;
  }, [room.id, newest]);
  useLayoutEffect(() => { if (following.current) toEnd(); }, [thread?.posts.length, thread?.pending.length]);
  // The extension's state reads again when an answer arrives or a turn ends.
  const settled = thread ? `${thread.posts.filter(item => item.author_kind !== 'member').length}:${thread.pending.length}` : '';
  const header = roomHeader();
  const state = header?.hook ? header.hook({room: room.id, token, active: !!thread, settled}) ?? null : null;
  useEffect(() => { onThread(thread, token, state); }, [thread, token, state]);
  useEffect(() => { onBots(Object.fromEntries((thread?.room.bots || []).filter(bot => bot.name).map(bot => [bot.id, bot.name!]))); },
    [thread?.room.bots.map(bot => bot.id + (bot.name || '')).join('|')]);

  const invitations = useMemo(
    () => room.bots.filter(bot => bot.mine && bot.state === 'invited' && !bot.invited_by_me),
    [room.bots],
  );
  const bots = useMemo(() => thread?.room.bots || [], [thread?.room.bots]);
  // A remembered bot that has left the room is not asked; the post goes to the room.
  const limit = quote ? 1 : ASKED_PER_POST;
  const targets = useMemo(() => asks.filter(id => bots.some(bot => bot.id === id)).slice(0, limit), [asks, bots, limit]);
  const setChosen = useCallback((next: string[]) => { setAsks(next); setRemembered(false); rememberAsks(room.id, next); }, [room.id]);
  const choose = useCallback((value: string) => setChosen(value ? [value] : []), [setChosen]);
  const toggle = useCallback((value: string) => setChosen(targets.includes(value) ? targets.filter(id => id !== value)
    : quote ? [value] : targets.length < ASKED_PER_POST ? [...targets, value] : targets), [setChosen, targets, quote]);
  // The thread names members by subject and the snapshot by handle; their shared name says which is the
  // viewer, and only when no other member has it. It labels the viewer's own posts "you"; it grants nothing.
  const viewerName = useMemo(() => room.members.find(person => person.handle === data.viewer)?.name, [room.members, data.viewer]);
  const me = useMemo(() => {
    const named = (thread?.room.members || []).filter(person => person.name === viewerName);
    return named.length === 1 ? named[0].subject : null;
  }, [thread?.room.members, viewerName]);
  const focusText = () => document.getElementById('room-text')?.focus();
  // Ask again puts the question back in the composer for that bot alone; the member still sends it.
  const askAgain = useCallback((bot: ThreadBot, question: Post) => {
    setQuote(null); setChosen([bot.id]); composerRef.current?.setDraft(question.text); setHandoff(null); focusText();
  }, [setChosen]);
  const handleHandoff = useCallback((item: Post, targetId?: string) => {
    setQuote(item);
    setChosen(targetId ? [targetId] : []);
    if (targetId) setHandoff(null);
    focusText();
  }, [setChosen]);

  const send = useCallback(async (rawText: string): Promise<boolean> => {
    const body = rawText.trim();
    if (!body || busy || !token) return false;
    const sentRoomId = room.id;
    const prevQuote = quote;
    const requestId = crypto.randomUUID();
    const optimisticId = `optimistic:${requestId}`;
    setBusy(true); setError('');
    composerRef.current?.setDraft('');
    setQuote(null);
    following.current = true;
    setThread(current => {
      if (!current) return current;
      const nextSeq = current.posts.reduce((m, p) => Math.max(m, p.sequence || 0), 0) + 1;
      const optimisticPost: Post = {
        id: optimisticId,
        sequence: nextSeq,
        author: me || data.viewer || 'me',
        author_name: viewerName || 'You',
        author_kind: 'member',
        text: body,
        created: Date.now() / 1000,
        ...(targets.length ? {asks: targets} : {}),
        ...(prevQuote && targets.length ? {quoted: prevQuote.id} : {}),
      };
      return {...current, posts: [...current.posts, optimisticPost]};
    });
    try {
      const result = await post<Post>('/chat/api/room_post', token, {body: {room: sentRoomId, request: requestId, text: body,
        ...(targets.length ? {asks: targets} : {}), ...(prevQuote && targets.length ? {quote: prevQuote.id} : {})}});
      if (activeRoomRef.current !== sentRoomId) return true;
      setThread(current => {
        if (!current || current.room.id !== sentRoomId) return current;
        const withoutOptimistic = current.posts.filter(item => item.id !== optimisticId);
        return withoutOptimistic.some(item => item.id === result.id)
          ? {...current, posts: withoutOptimistic}
          : {...current, posts: [...withoutOptimistic, result]};
      });
      return true;
    } catch (exc) {
      if (activeRoomRef.current !== sentRoomId) return false;
      setThread(current => current && current.room.id === sentRoomId
        ? {...current, posts: current.posts.filter(item => item.id !== optimisticId)} : current);
      composerRef.current?.restoreDraft?.(rawText);
      setQuote(current => current ?? prevQuote);
      setError((exc as ClientError).signedOut ? (exc as Error).message : (exc as ClientError).status === 404 && targets.length
        ? (targets.length > 1 ? 'Those agents cannot be asked right now; one may have reached its limit for today.'
          : 'That agent cannot be asked right now; it may have reached its limit for today.') : 'The post was not accepted. Try again.');
      return false;
    } finally {
      if (activeRoomRef.current === sentRoomId) setBusy(false);
    }
  }, [busy, token, room.id, targets, quote, me, data.viewer, viewerName, setThread]);

  return <>
    <RegionBoundary name="This conversation" className="thread" resetKey={room.id}><RoomTimeline room={room} data={data} csrf={csrf} token={token} chatToken={chat.token} thread={thread} state={state}
      bots={bots} invitations={invitations} me={me} more={more} handoff={handoff} endRef={end} onScroll={onScroll}
      onSetMore={setMore} onSetHandoff={setHandoff} onAskAgain={askAgain} onHandoff={handleHandoff}
      onSetStatus={setStatus} onDone={onDone} onError={onError}/></RegionBoundary>
    <div className="room-latest" aria-live="polite">{unseen && <button className="secondary small-button" type="button" onClick={toEnd}>New messages</button>}</div>
    {/* A press on a control keeps the text box's focus, so a phone keeps its keyboard and the bottom tabs stay hidden. */}
    <RoomComposer ref={composerRef} room={room} token={token} state={state} bots={bots} targets={targets} limit={limit}
      busy={busy} error={error} quote={quote} checklist={checklist} remembered={remembered}
      onSetQuote={setQuote} onSetChecklist={setChecklist} onChoose={choose} onToggle={toggle}
      onSend={send}/>
  </>;
}
