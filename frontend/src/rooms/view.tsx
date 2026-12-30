/* Active room conversation view: coordinates chat token, SSE stream, post sending, timeline, and composer. */
import {useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type UIEvent} from 'react';
import {post, type ClientError} from '../client';
import {JumpToLatestButton} from '../jump-to-latest';
import {RegionBoundary} from '../region-boundary';
import {reportRoomFolder} from '../room-file-pane';
import {useChatToken, useRoomStream} from './api';
import {deleteFailedRoomDraft, setFailedRoomDraft, takeFailedRoomDraft, updateCachedRoomThread} from './cache';
import {RoomComposer, type RoomComposerHandle} from './composer';
import {RoomTimeline} from './timeline';
import {ASKED_PER_POST, rememberAsks, rememberedAsks, roomHeader, type Done, type OnError, type Post, type Room, type RoomsSnapshot, type Thread, type ThreadBot} from './types';

type ScrollAnchor = {id: string; offset: number};

function captureAnchor(list: HTMLElement): ScrollAnchor | null {
  const listTop = list.getBoundingClientRect().top;
  for (const el of list.querySelectorAll<HTMLElement>('[data-post-id]')) {
    const id = el.dataset.postId;
    if (!id) continue;
    const rect = el.getBoundingClientRect();
    if (rect.bottom > listTop) return {id, offset: rect.top - listTop};
  }
  return null;
}

function findPostElement(list: HTMLElement, id: string): HTMLElement | null {
  for (const el of list.querySelectorAll<HTMLElement>('[data-post-id]')) {
    if (el.dataset.postId === id) return el;
  }
  return null;
}

function postErrorMessage(exc: unknown, targetCount: number): string {
  const err = exc as ClientError;
  if (err.signedOut) return (exc as Error).message;
  if (err.status === 404 && targetCount) {
    return targetCount > 1
      ? 'Those agents cannot be asked right now; one may have reached its limit for today.'
      : 'That agent cannot be asked right now; it may have reached its limit for today.';
  }
  return 'The post was not accepted. Try again.';
}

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
  const listRef = useRef<HTMLElement>(null);
  const anchorRef = useRef<ScrollAnchor | null>(null);
  const composerRef = useRef<RoomComposerHandle>(null);
  const activeRoomRef = useRef(room.id);
  activeRoomRef.current = room.id;
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;

  useEffect(() => {
    const last = rememberedAsks(room.id);
    setAsks(last); setRemembered(last.length > 0);
    setHandoff(null); setMore(null); setBusy(false);
    const failed = takeFailedRoomDraft(room.id);
    if (failed) {
      setQuote(failed.quote); setError(failed.error);
      composerRef.current?.setDraft(failed.text);
    } else {
      setQuote(null); setError('');
    }
  }, [room.id]);

  // As in the chat, the view follows new posts only while the reader is within 64 px of the end.
  const followingRef = useRef(true), [following, setFollowing] = useState(true);
  const jumpToBottom = useCallback(() => { followingRef.current = true; setFollowing(true); anchorRef.current = null; end.current?.scrollIntoView({block: 'end'}); }, []);
  // The list's height that the resize observer below last handled.
  const heightRef = useRef(0);
  const onScroll = useCallback((event: UIEvent<HTMLElement>) => {
    const list = event.currentTarget;
    // A scroll event can arrive after the list became shorter and before the observer moves it back to the end. The new
    // height alone would then read as a reader who scrolled up, and the view would stop following.
    const atEnd = list.scrollHeight - Math.max(list.clientHeight, heightRef.current) - list.scrollTop <= 64;
    followingRef.current = atEnd; setFollowing(atEnd);
    anchorRef.current = atEnd ? null : captureAnchor(list);
  }, []);
  // Keep pinned to the end when the timeline container resizes (e.g. a multi-line draft grows the composer on phone).
  useEffect(() => {
    const list = listRef.current;
    if (!list || typeof ResizeObserver !== 'function') return;
    heightRef.current = list.clientHeight;
    const observer = new ResizeObserver(() => {
      const nextHeight = list.clientHeight;
      if (nextHeight !== heightRef.current) {
        heightRef.current = nextHeight;
        if (followingRef.current) list.scrollTop = list.scrollHeight;
      }
    });
    observer.observe(list);
    return () => observer.disconnect();
  }, [room.id]);
  // The count of posts stays the same in a long room, because one read holds only the newest ones.
  const newest = thread?.posts.at(-1)?.sequence ?? -1;
  useLayoutEffect(() => { followingRef.current = true; setFollowing(true); anchorRef.current = null; }, [room.id]);
  // Restore the visible anchor post when posts shift while scrolled up (e.g. 200-post sliding window).
  useLayoutEffect(() => {
    if (followingRef.current) return;
    const list = listRef.current;
    if (!list) return;
    const anchor = anchorRef.current;
    if (anchor) {
      const el = findPostElement(list, anchor.id);
      if (el) {
        const delta = (el.getBoundingClientRect().top - list.getBoundingClientRect().top) - anchor.offset;
        if (Math.abs(delta) > 0.5) {
          list.scrollTop += delta;
          anchorRef.current = {id: anchor.id, offset: el.getBoundingClientRect().top - list.getBoundingClientRect().top};
        }
        return;
      }
    }
    anchorRef.current = captureAnchor(list);
  }, [thread?.posts]);
  useLayoutEffect(() => {
    if (followingRef.current) end.current?.scrollIntoView({block: 'end'});
  }, [room.id, newest, thread?.posts.length, thread?.pending.length]);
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
    const sentRoomName = room.name;
    const prevQuote = quote;
    const requestId = crypto.randomUUID();
    const optimisticId = `optimistic:${requestId}`;
    const stillHere = () => mountedRef.current && activeRoomRef.current === sentRoomId;
    deleteFailedRoomDraft(sentRoomId);
    setBusy(true); setError('');
    composerRef.current?.setDraft('');
    setQuote(null);
    followingRef.current = true; setFollowing(true); anchorRef.current = null;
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
      const replacePost = (current: Thread): Thread => {
        const withoutOptimistic = current.posts.filter(item => item.id !== optimisticId);
        return withoutOptimistic.some(item => item.id === result.id)
          ? {...current, posts: withoutOptimistic}
          : {...current, posts: [...withoutOptimistic, result]};
      };
      if (!stillHere()) {
        updateCachedRoomThread(sentRoomId, replacePost);
        return true;
      }
      setThread(current => current && current.room.id === sentRoomId ? replacePost(current) : current);
      return true;
    } catch (exc) {
      const removeOptimistic = (current: Thread): Thread => ({
        ...current,
        posts: current.posts.filter(item => item.id !== optimisticId),
      });
      const message = postErrorMessage(exc, targets.length);
      if (!stillHere()) {
        updateCachedRoomThread(sentRoomId, removeOptimistic);
        if (!(exc as ClientError).signedOut) {
          setFailedRoomDraft(sentRoomId, {text: rawText, quote: prevQuote, error: message});
        }
        onErrorRef.current(`In ${sentRoomName}: ${message}`);
        return false;
      }
      setThread(current => current && current.room.id === sentRoomId ? removeOptimistic(current) : current);
      composerRef.current?.restoreDraft?.(rawText);
      setQuote(current => current ?? prevQuote);
      setError(message);
      return false;
    } finally {
      if (stillHere()) setBusy(false);
    }
  }, [busy, token, room.id, room.name, targets, quote, me, data.viewer, viewerName, setThread]);

  return <>
    <RegionBoundary name="This conversation" className="thread" resetKey={room.id}><RoomTimeline room={room} data={data} csrf={csrf} token={token} chatToken={chat.token} thread={thread} state={state}
      bots={bots} invitations={invitations} me={me} more={more} handoff={handoff} endRef={end} listRef={listRef} onScroll={onScroll}
      onSetMore={setMore} onSetHandoff={setHandoff} onAskAgain={askAgain} onHandoff={handleHandoff}
      onSetStatus={setStatus} onDone={onDone} onError={onError}/></RegionBoundary>
    <div className="room-latest">{!following && (thread?.posts.length ?? 0) > 0 && <JumpToLatestButton onClick={jumpToBottom}/>}</div>
    {/* A press on a control keeps the text box's focus, so a phone keeps its keyboard and the bottom tabs stay hidden. */}
    <RoomComposer ref={composerRef} room={room} token={token} state={state} bots={bots} targets={targets} limit={limit}
      busy={busy} error={error} quote={quote} checklist={checklist} remembered={remembered}
      onSetQuote={setQuote} onSetChecklist={setChecklist} onChoose={choose} onToggle={toggle}
      onSend={send}/>
  </>;
}
